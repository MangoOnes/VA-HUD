"""VA-HUD 核心：TAB 记分板识别 + 状态 + 可选 HTTP 浏览器源。

闲置电脑以观战席进入对局、由人/物理方式按住 TAB 显示记分板，
程序只读画面识别 10 名选手 ID/英雄/资金/KDA/大招/存活。
不读内存、不调用游戏接口、不自动按键、不碰反作弊。
比分由导播在桌面程序里手动加减（记分板不含大比分）。

桌面程序入口是 app.py（打包为 VA-HUD.exe）。本文件也可命令行运行：
  python main.py --demo                      # 不截屏，只起 HTTP 服务
  python main.py --scoreboard-image a.png    # 对一张 TAB 截图识别一次
"""
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from paths import data_path, ensure_config, resource_path  # noqa: E402

PRESETS_PATH = data_path("presets.json")


def load_config():
    with open(ensure_config(), "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(config):
    with open(data_path("config.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=1)


def load_presets_file():
    try:
        with open(PRESETS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_presets_file(presets, active_preset):
    with open(PRESETS_PATH, "w", encoding="utf-8") as f:
        json.dump({"presets": presets, "active_preset": active_preset},
                  f, ensure_ascii=False, indent=1)


class ScoreState:
    """比赛状态：比分（手动）、选手表（识别+手动修正）、阶段、HUD 预设。"""

    def __init__(self, config):
        self.lock = threading.Lock()
        self.config = config
        self.left = 0
        self.right = 0
        self.team_left = config.get("team_left_name", "进攻方")
        self.team_right = config.get("team_right_name", "防守方")
        self.max_score = int(config.get("max_score", 15))
        self.auto_paused = False
        self.updated_at = time.time()
        match = config.get("match", {})
        self.bo = int(match.get("bo", 3))
        self.map_name = match.get("map_name", "")
        self.left_side = match.get("left_side", "attack")
        self.round_history = list(match.get("round_history", []))
        phase_cfg = config.get("phase", {})
        self.phase = "buy"  # buy / live / round_end / timeout
        self.phase_auto = bool(phase_cfg.get("auto", True))
        self.phase_since = time.time()
        self.buy_seconds = float(phase_cfg.get("buy_seconds", 30))
        self.round_end_seconds = float(phase_cfg.get("round_end_seconds", 7))
        self.live_collapse_delay = float(phase_cfg.get("live_collapse_delay_seconds", 5))
        hud_cfg = config.get("hud", {})
        self.presets = dict(hud_cfg.get("presets", {}))
        self.active_preset = hud_cfg.get("active_preset", "")
        saved = load_presets_file()
        if saved:
            self.presets.update(saved.get("presets", {}))
            self.active_preset = saved.get("active_preset", self.active_preset)
        self.players = []
        self.apply_roster(config.get("roster", {}))
        # ---- 导播台：场景 / 对阵信息 / 倒计时 ----
        self.scene = "standby"        # 当前播出场景
        self.preview_scene = "live"   # 预览场景（Enter 播出）
        self.team_left_short = config.get("team_left_short", "")
        self.team_right_short = config.get("team_right_short", "")
        self.team_left_logo = config.get("team_left_logo", "")
        self.team_right_logo = config.get("team_right_logo", "")
        self.countdown_end = None     # epoch 秒，None 表示未开启

    def apply_roster(self, roster):
        """按名单重建/更新选手表（保留已识别的数值字段）。"""
        old = {(p["team"], p["slot"]): p for p in self.players} if self.players else {}
        players = []
        for team in ("left", "right"):
            entries = roster.get(team) or []
            for slot in range(5):
                entry = entries[slot] if slot < len(entries) else {}
                prev = old.get((team, slot), {})
                players.append({
                    "team": team, "slot": slot,
                    "id": entry.get("id", prev.get("id", "")),
                    "display": entry.get("display", entry.get("id", prev.get("display", ""))),
                    "agent": entry.get("agent", prev.get("agent", "")),
                    "credits": prev.get("credits"), "kills": prev.get("kills"),
                    "deaths": prev.get("deaths"), "assists": prev.get("assists"),
                    "ult_points": prev.get("ult_points"), "ult_max": prev.get("ult_max", 7),
                    "alive": prev.get("alive", True),
                    "confidence": prev.get("confidence", 0.0),
                    "source": prev.get("source", "roster"),
                })
        self.players = players

    def snapshot(self):
        with self.lock:
            return self.snapshot_unlocked()

    def snapshot_unlocked(self):
        return {
            "left": self.left, "right": self.right,
            "team_left": self.team_left, "team_right": self.team_right,
            "round": min(self.left + self.right + 1, 2 * self.max_score),
            "rounds_played": self.left + self.right,
            "auto_paused": self.auto_paused, "updated_at": self.updated_at,
            "bo": self.bo, "map_name": self.map_name, "left_side": self.left_side,
            "round_history": list(self.round_history),
            "phase": self.phase, "phase_auto": self.phase_auto,
            "phase_elapsed": round(time.time() - self.phase_since, 1),
            "buy_seconds": self.buy_seconds,
            "live_collapse_delay": self.live_collapse_delay,
            "players": [dict(p) for p in self.players],
            "economy": {
                team: sum(p["credits"] or 0 for p in self.players if p["team"] == team)
                for team in ("left", "right")},
            "scene": self.scene, "preview_scene": self.preview_scene,
            "team_left_short": self.team_left_short,
            "team_right_short": self.team_right_short,
            "team_left_logo": self.team_left_logo,
            "team_right_logo": self.team_right_logo,
            "countdown_remaining": (None if self.countdown_end is None else
                                    max(0, int(round(self.countdown_end - time.time())))),
            "active_preset": self.active_preset,
            "preset": self.presets.get(self.active_preset, {}),
            "preset_names": sorted(self.presets.keys()),
        }

    def set_phase(self, phase, auto=None):
        if phase not in ("buy", "live", "round_end", "timeout"):
            return self.snapshot()
        with self.lock:
            self.phase = phase
            self.phase_since = time.time()
            if auto is not None:
                self.phase_auto = bool(auto)
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def tick_phase(self):
        """自动阶段推进：buy 计时到 -> live；round_end 计时到 -> buy。"""
        if not self.phase_auto:
            return
        elapsed = time.time() - self.phase_since
        if self.phase == "buy" and elapsed >= self.buy_seconds:
            self.set_phase("live")
        elif self.phase == "round_end" and elapsed >= self.round_end_seconds:
            self.set_phase("buy")

    def _on_score_change(self, old_left, old_right):
        if self.left > old_left:
            self.round_history.append("L")
        elif self.right > old_right:
            self.round_history.append("R")
        else:
            return
        self.round_history = self.round_history[-30:]
        if self.phase_auto and self.phase in ("live", "buy"):
            self.phase = "round_end"
            self.phase_since = time.time()

    def update_players(self, records, source="auto"):
        with self.lock:
            for rec in records[:10]:
                idx = (0 if rec["team"] == "left" else 5) + rec["slot"]
                player = self.players[idx]
                for field in ("credits", "kills", "deaths", "assists",
                              "ult_points", "alive", "confidence"):
                    if rec.get(field) is not None:
                        player[field] = rec[field]
                if rec.get("agent"):
                    player["agent"] = rec["agent"]
                if rec.get("id"):
                    player["id"] = rec["id"]
                player["source"] = source
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def correct_player(self, team, slot, fields):
        allowed = {"display", "agent", "credits", "kills", "deaths",
                   "assists", "ult_points", "ult_max", "alive", "id"}
        with self.lock:
            idx = (0 if team == "left" else 5) + int(slot)
            if not 0 <= idx < 10:
                return self.snapshot_unlocked()
            player = self.players[idx]
            for key, value in (fields or {}).items():
                if key not in allowed:
                    continue
                if key in ("credits", "kills", "deaths", "assists",
                           "ult_points", "ult_max"):
                    value = None if value in (None, "") else max(0, int(value))
                elif key == "alive":
                    value = bool(value)
                else:
                    value = str(value)[:24]
                player[key] = value
            player["source"] = "manual"
            player["confidence"] = 1.0
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def save_preset(self, name, preset, make_active=True):
        name = str(name or "").strip()[:30]
        if not name or not isinstance(preset, dict):
            return self.snapshot()
        with self.lock:
            self.presets[name] = preset
            if make_active:
                self.active_preset = name
            save_presets_file(self.presets, self.active_preset)
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def apply_preset(self, name):
        with self.lock:
            if name in self.presets:
                self.active_preset = name
                save_presets_file(self.presets, self.active_preset)
                self.updated_at = time.time()
            return self.snapshot_unlocked()

    def delete_preset(self, name):
        with self.lock:
            if name in self.presets and len(self.presets) > 1:
                del self.presets[name]
                if self.active_preset == name:
                    self.active_preset = sorted(self.presets)[0]
                save_presets_file(self.presets, self.active_preset)
                self.updated_at = time.time()
            return self.snapshot_unlocked()

    SCENES = ("standby", "map_intro", "matchup", "live", "pause", "result")

    def set_preview_scene(self, scene):
        if scene in self.SCENES:
            with self.lock:
                self.preview_scene = scene
                self.updated_at = time.time()
        return self.snapshot()

    def go_live(self):
        """把预览场景切到播出。"""
        with self.lock:
            self.scene = self.preview_scene
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def set_scene(self, scene):
        if scene in self.SCENES:
            with self.lock:
                self.scene = scene
                self.preview_scene = scene
                self.updated_at = time.time()
        return self.snapshot()

    def set_match_info(self, info):
        with self.lock:
            for key in ("team_left_short", "team_right_short",
                        "team_left_logo", "team_right_logo", "map_name"):
                if key in (info or {}):
                    setattr(self, key, str(info[key])[:200])
            if "countdown_seconds" in (info or {}):
                seconds = info["countdown_seconds"]
                self.countdown_end = (None if seconds in (None, "")
                                      else time.time() + max(0, float(seconds)))
            self.updated_at = time.time()
            return self.snapshot_unlocked()

    def apply_remote(self, payload):
        """接收发送端数据：players 列表必填，score/phase 可选。返回是否接受。"""
        if not isinstance(payload, dict) or not isinstance(payload.get("players"), list):
            return False
        records = []
        for rec in payload["players"][:10]:
            if not isinstance(rec, dict):
                continue
            team = rec.get("team") if rec.get("team") in ("left", "right") else "left"
            try:
                slot = max(0, min(4, int(rec.get("slot", 0))))
            except (TypeError, ValueError):
                continue
            records.append({**rec, "team": team, "slot": slot})
        if not records:
            return False
        if not self.auto_paused:
            self.update_players(records, source="remote")
        score = payload.get("score")
        if isinstance(score, dict) and not self.auto_paused:
            try:
                self.manual("set", {"left": int(score["left"]),
                                    "right": int(score["right"])})
            except (KeyError, TypeError, ValueError):
                pass
        if payload.get("phase") in ("buy", "live", "round_end", "timeout"):
            self.set_phase(payload["phase"])
        return True

    def manual(self, action, value=None):
        with self.lock:
            old_score = (self.left, self.right)
            if action == "left_plus":
                self.left = min(self.left + 1, self.max_score)
            elif action == "left_minus":
                self.left = max(self.left - 1, 0)
            elif action == "right_plus":
                self.right = min(self.right + 1, self.max_score)
            elif action == "right_minus":
                self.right = max(self.right - 1, 0)
            elif action == "reset":
                self.left = self.right = 0
                self.round_history = []
            elif action == "set" and value:
                self.left = max(0, min(int(value.get("left", self.left)), self.max_score))
                self.right = max(0, min(int(value.get("right", self.right)), self.max_score))
            elif action == "toggle_pause":
                self.auto_paused = not self.auto_paused
            elif action == "set_names" and value:
                self.team_left = str(value.get("team_left", self.team_left))[:20]
                self.team_right = str(value.get("team_right", self.team_right))[:20]
            elif action == "set_bo" and value:
                self.bo = max(1, min(int(value.get("bo", self.bo)), 5))
            elif action == "swap_side":
                self.left_side = "defense" if self.left_side == "attack" else "attack"
            elif action == "set_phase" and value:
                phase = value.get("phase")
                if phase in ("buy", "live", "round_end", "timeout"):
                    self.phase = phase
                    self.phase_since = time.time()
            elif action == "toggle_phase_auto":
                self.phase_auto = not self.phase_auto
                self.phase_since = time.time()
            elif action == "history_undo":
                if self.round_history:
                    self.round_history.pop()
            else:
                return self.snapshot_unlocked()
            if (self.left, self.right) != old_score and action != "reset":
                self._on_score_change(*old_score)
            self.updated_at = time.time()
            write_score_file(self.snapshot_unlocked())
            return self.snapshot_unlocked()


def write_score_file(data):
    try:
        with open(data_path("score.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass


# ---------------- 可选 HTTP 浏览器源（默认关，桌面程序设置里开启） ----------------

def make_handler(state, ingest_token=""):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, content_type, status=200):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            route = self.path.split("?")[0]
            if route in ("/", "/hud.html"):
                path = resource_path("hud.html")
                if os.path.isfile(path):
                    with open(path, "rb") as f:
                        self._send(f.read(), "text/html; charset=utf-8")
                else:
                    self._send("not found", "text/plain; charset=utf-8", 404)
            elif route in ("/score.json", "/api/state"):
                self._send(json.dumps(state.snapshot(), ensure_ascii=False),
                           "application/json; charset=utf-8")
            elif route == "/api/presets":
                snap = state.snapshot()
                self._send(json.dumps({
                    "presets": state.presets, "active_preset": snap["active_preset"]},
                    ensure_ascii=False), "application/json; charset=utf-8")
            else:
                self._send("not found", "text/plain; charset=utf-8", 404)

        def do_POST(self):
            route = self.path.split("?")[0]
            length = int(self.headers.get("Content-Length", 0))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, OSError):
                payload = {}
            if route == "/api/ingest":
                if ingest_token and self.headers.get("X-VA-Token", "") != ingest_token:
                    self._send(json.dumps({"ok": False, "error": "bad token"}),
                               "application/json; charset=utf-8", 403)
                    return
                ok = state.apply_remote(payload)
                self._send(json.dumps({"ok": ok}, ensure_ascii=False),
                           "application/json; charset=utf-8", 200 if ok else 400)
                return
            elif route == "/api/manual":
                result = state.manual(payload.get("action", ""), payload)
            elif route == "/api/phase":
                result = state.set_phase(payload.get("phase", ""), payload.get("auto"))
            elif route == "/api/player":
                result = state.correct_player(payload.get("team", "left"),
                                              payload.get("slot", 0),
                                              payload.get("fields", {}))
            elif route == "/api/preset":
                if payload.get("apply"):
                    result = state.apply_preset(payload["apply"])
                else:
                    result = state.save_preset(payload.get("name", ""),
                                               payload.get("preset", {}))
            else:
                self._send("not found", "text/plain; charset=utf-8", 404)
                return
            self._send(json.dumps(result, ensure_ascii=False),
                       "application/json; charset=utf-8")

    return Handler


def start_server(state, port, host="127.0.0.1", ingest_token=""):
    server = ThreadingHTTPServer((host, port), make_handler(state, ingest_token))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"HTTP 服务已启动：http://{host}:{port}/")
    return server


# ---------------- 截屏识别（TAB 记分板） ----------------

def capture_loop_scoreboard(state, config, stop_event):
    """截全屏 -> TAB 记分板识别 -> 选手表。TAB 由人工/物理按住，程序不自动按键。

    记分板没显示（置信度全低）或暂停时保留上次选手数据。
    """
    import mss
    import numpy as np

    from scoreboard import ScoreboardRecognizer, ScoreboardTracker

    sb_rec = ScoreboardRecognizer(config)
    tracker = ScoreboardTracker(config)
    interval = float(config.get("poll_interval_seconds", 0.5))
    save_debug = bool(config.get("save_debug_crops", False))
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        while not stop_event.is_set():
            try:
                if not state.auto_paused:
                    frame = np.array(sct.grab(monitor))[:, :, :3]
                    if save_debug:
                        import cv2
                        cv2.imwrite(data_path("debug_frame.png"), frame)
                    records = sb_rec.recognize_frame(frame)
                    if any(r["confidence"] > 0 for r in records):
                        state.update_players(tracker.feed(records))
            except Exception as exc:
                print(f"[warn] 记分板识别失败（保留上次数据）：{exc}")
            stop_event.wait(interval)


def post_ingest(url, payload, token="", timeout=3):
    """发送端把一帧识别结果 POST 给导播机 /api/ingest。返回 HTTP 状态码。"""
    req = urllib.request.Request(
        url.rstrip("/") + "/api/ingest",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"X-VA-Token": token} if token else {})},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def sender_loop(config, director_url, token, stop_event, status_cb=None):
    """发送端：闲置观战机读 TAB 记分板，经局域网 HTTP 发给导播机。

    TAB 由人工/物理按住，程序只读画面、不自动按键。
    """
    import mss
    import numpy as np

    from scoreboard import ScoreboardRecognizer, ScoreboardTracker

    sb_rec = ScoreboardRecognizer(config)
    tracker = ScoreboardTracker(config)
    interval = float(config.get("poll_interval_seconds", 0.5))
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        while not stop_event.is_set():
            try:
                frame = np.array(sct.grab(monitor))[:, :, :3]
                records = sb_rec.recognize_frame(frame)
                if any(r["confidence"] > 0 for r in records):
                    confirmed = tracker.feed(records)
                    post_ingest(director_url,
                                {"players": confirmed, "sent_at": time.time()}, token)
                    if status_cb:
                        status_cb("发送中")
                elif status_cb:
                    status_cb("未识别到记分板（确认 TAB 已按住）")
            except Exception as exc:
                print(f"[warn] 发送端失败：{exc}")
                if status_cb:
                    status_cb(f"发送失败：{exc}")
            stop_event.wait(interval)


def phase_tick_loop(state, stop_event):
    while not stop_event.is_set():
        state.tick_phase()
        stop_event.wait(0.5)


def recognize_scoreboard_file(config, path):
    import cv2

    from scoreboard import ScoreboardRecognizer, ScoreboardTracker

    img = cv2.imread(path)
    if img is None:
        print(f"读不到图片：{path}")
        return 1
    rec = ScoreboardRecognizer(config)
    tracker = ScoreboardTracker(config)
    records = tracker.feed(rec.recognize_frame(img))
    records = tracker.feed(rec.recognize_frame(img))
    for r in records:
        print(f"{r['team']}{r['slot'] + 1} id={r['id']} agent={r['agent']} "
              f"credits={r['credits']} KDA={r['kills']}/{r['deaths']}/{r['assists']} "
              f"ult={r['ult_points']} alive={r['alive']} conf={r['confidence']}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="VA-HUD 无畏契约自办赛 HUD")
    parser.add_argument("--demo", action="store_true", help="不截屏，只起 HTTP 服务")
    parser.add_argument("--scoreboard-image", help="对一张 TAB 记分板截图识别一次")
    args = parser.parse_args()

    config = load_config()
    if args.scoreboard_image:
        return recognize_scoreboard_file(config, args.scoreboard_image)

    state = ScoreState(config)
    write_score_file(state.snapshot())
    start_server(state, int(config.get("http_port", 8765)))
    stop_event = threading.Event()
    threading.Thread(target=phase_tick_loop, args=(state, stop_event), daemon=True).start()
    if args.demo:
        print("演示模式：不截屏。Ctrl+C 退出。")
    else:
        threading.Thread(target=capture_loop_scoreboard,
                         args=(state, config, stop_event), daemon=True).start()
        print("记分板识别运行中（TAB 需人工/物理按住，程序不自动按键）。Ctrl+C 退出。")
    try:
        while not stop_event.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        stop_event.set()
    print("已退出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
