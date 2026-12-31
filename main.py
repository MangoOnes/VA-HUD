"""无畏契约直播 HUD v2：屏幕识别 + OBS 叠加层 + 可视化编辑器。

方案A「顶部比分条识别」：截顶部左右比分小区域识别数字。
方案B「TAB 记分板全量识别」：闲置电脑观战按住 TAB（人工/物理按住），
程序只读画面识别 10 名选手 ID/英雄/资金/KDA/大招/存活与比分。
只看屏幕画面：不读内存、不调用游戏接口、不自动按键、不碰反作弊。

用法：
  python app.py                 # 可视化程序（推荐）：点选方案、开始/暂停、预览、修正
  python main.py                # 命令行：按 config 的 scheme 运行 + HTTP 服务
  python main.py --scheme B     # 命令行指定方案B
  python main.py --demo         # 不截屏，只起服务手动改分（先验证 OBS 叠加层）
  python main.py --image a.png  # 对一张截图按 config 区域识别比分一次并打印
  python main.py --scoreboard-image a.png  # 对一张 TAB 记分板截图识别一次并打印
  python main.py --capture-once # 截一次比分区域存为 debug_left.png / debug_right.png

OBS 浏览器源：http://127.0.0.1:8765/  控制页：/control  HUD编辑器：/editor
手动兜底：控制页按钮；或本窗口按键（Windows）：1/2 左队加/减分，3/4 右队加/减分，
          r 重置，p 暂停/恢复自动识别，q 退出。
"""
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from recognizer import ScoreRecognizer  # noqa: E402


def load_config():
    path = os.path.join(BASE_DIR, "config.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


PRESETS_PATH = os.path.join(BASE_DIR, "presets.json")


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
    """比分状态 + 容错逻辑。

    容错规则：
    - 候选比分需连续 confirm_frames 帧一致才可能被接受；
    - 正常变化（某一边 +1）确认后立即接受；
    - 跳变（总分一次涨 2 以上，可能是漏检）需 3 倍确认帧数才接受；
    - 比分下降不自动接受（多半是误识别），唯一例外是双双归零（新对局），需长确认；
    - 识别失败（None）保持上次值，不清零。
    """

    def __init__(self, config):
        self.lock = threading.Lock()
        self.left = 0
        self.right = 0
        self.team_left = config.get("team_left_name", "进攻方")
        self.team_right = config.get("team_right_name", "防守方")
        self.confirm_frames = int(config.get("confirm_frames", 3))
        self.max_score = int(config.get("max_score", 15))
        self.auto_paused = False
        self.source = "init"  # auto / manual / init
        self.updated_at = time.time()
        self._candidate = None
        self._candidate_count = 0
        # ---- v2 扩展：方案/选手/阶段/预设/回合历史 ----
        self.config = config
        self.scheme = str(config.get("scheme", "A")).upper()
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
        self.presets = hud_cfg.get("presets", {})
        self.active_preset = hud_cfg.get("active_preset", "")
        # presets.json（编辑器保存）优先于 config 内预设
        saved = load_presets_file()
        if saved:
            self.presets.update(saved.get("presets", {}))
            self.active_preset = saved.get("active_preset", self.active_preset)
        roster = config.get("roster", {})
        self.players = []
        for team in ("left", "right"):
            for slot in range(5):
                entry = (roster.get(team) or [{}] * 5)[slot] if slot < len(roster.get(team) or []) else {}
                self.players.append({
                    "team": team, "slot": slot,
                    "id": entry.get("id", ""), "display": entry.get("display", entry.get("id", "")),
                    "agent": entry.get("agent", ""), "credits": None,
                    "kills": None, "deaths": None, "assists": None,
                    "ult_points": None, "ult_max": 7, "alive": True,
                    "confidence": 0.0, "source": "roster",
                })

    def snapshot(self):
        with self.lock:
            return self.snapshot_unlocked()

    def _apply(self, left, right, source, old=None):
        old_left, old_right = old if old is not None else (self.left, self.right)
        self.left, self.right = left, right
        if (left, right) == (0, 0):
            self.round_history = []
        else:
            self._on_score_change(old_left, old_right)
        self.source = source
        self.updated_at = time.time()
        self._candidate, self._candidate_count = None, 0
        write_score_file(self.snapshot_unlocked())

    def snapshot_unlocked(self):
        return {
            "left": self.left, "right": self.right,
            "team_left": self.team_left, "team_right": self.team_right,
            "round": min(self.left + self.right + 1, 2 * self.max_score),
            "rounds_played": self.left + self.right,
            "auto_paused": self.auto_paused, "source": self.source,
            "updated_at": self.updated_at,
            # v2
            "scheme": self.scheme, "bo": self.bo, "map_name": self.map_name,
            "left_side": self.left_side,
            "round_history": list(self.round_history),
            "phase": self.phase, "phase_auto": self.phase_auto,
            "phase_elapsed": round(time.time() - self.phase_since, 1),
            "buy_seconds": self.buy_seconds,
            "live_collapse_delay": self.live_collapse_delay,
            "players": [dict(p) for p in self.players],
            "economy": {
                team: sum(p["credits"] or 0 for p in self.players if p["team"] == team)
                for team in ("left", "right")},
            "active_preset": self.active_preset,
            "preset": self.presets.get(self.active_preset, {}),
            "preset_names": sorted(self.presets.keys()),
        }

    # ---- v2：阶段状态机 / 选手 / 预设 ----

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
        """自动阶段推进：buy 计时到 -> live；round_end 计时到 -> buy。timeout 不自动走。"""
        if not self.phase_auto:
            return
        elapsed = time.time() - self.phase_since
        if self.phase == "buy" and elapsed >= self.buy_seconds:
            self.set_phase("live")
        elif self.phase == "round_end" and elapsed >= self.round_end_seconds:
            self.set_phase("buy")

    def _on_score_change(self, old_left, old_right):
        """比分变化时记录回合历史并切到 round_end（调用方需持锁）。"""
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
        """把方案B识别结果（ScoreboardTracker 输出）合并进选手表。"""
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
        """手动修正一名选手（控制页/app 入口），字段白名单校验。"""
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

    def feed_recognition(self, left, right):
        """喂入一帧识别结果（任一为 None 表示该边识别失败）。返回是否更新了比分。"""
        if left is None or right is None:
            return False
        with self.lock:
            if self.auto_paused:
                return False
            if (left, right) == (self.left, self.right):
                self._candidate, self._candidate_count = None, 0
                return False
            if (left, right) == self._candidate:
                self._candidate_count += 1
            else:
                self._candidate, self._candidate_count = (left, right), 1

            dl, dr = left - self.left, right - self.right
            if (dl, dr) in ((1, 0), (0, 1)):
                need = self.confirm_frames
            elif dl >= 0 and dr >= 0 and dl + dr >= 2:
                need = self.confirm_frames * 3  # 跳变：更长确认
            elif (left, right) == (0, 0):
                need = self.confirm_frames * 4  # 新对局归零：最长确认
            else:
                return False  # 下降等不合理变化：永不自动接受

            if self._candidate_count >= need:
                self._apply(left, right, "auto")
                print(f"[auto] 比分更新 {left} : {right}")
                return True
            return False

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
            self._apply(self.left, self.right, "manual", old=old_score)
            print(f"[manual] {action} -> {self.left} : {self.right}"
                  f"{'（自动识别已暂停）' if self.auto_paused else ''}")
            return self.snapshot_unlocked()


def write_score_file(data):
    try:
        with open(os.path.join(BASE_DIR, "score.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass


# ---------------- HTTP 服务 ----------------

def make_handler(state):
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

        def _send_file(self, name, content_type):
            path = os.path.join(BASE_DIR, name)
            if not os.path.isfile(path):
                self._send("not found", "text/plain; charset=utf-8", 404)
                return
            with open(path, "rb") as f:
                self._send(f.read(), content_type)

        def do_GET(self):
            route = self.path.split("?")[0]
            if route in ("/", "/hud.html"):
                self._send_file("hud.html", "text/html; charset=utf-8")
            elif route in ("/control", "/control.html"):
                self._send_file("control.html", "text/html; charset=utf-8")
            elif route in ("/editor", "/editor.html"):
                self._send_file("editor.html", "text/html; charset=utf-8")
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
            if route == "/api/manual":
                result = state.manual(payload.get("action", ""), payload)
            elif route == "/api/phase":
                result = state.set_phase(payload.get("phase", ""),
                                         payload.get("auto"))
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


def start_server(state, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"HUD 服务已启动：OBS 浏览器源 http://127.0.0.1:{port}/"
          f"  控制页 http://127.0.0.1:{port}/control"
          f"  编辑器 http://127.0.0.1:{port}/editor")
    return server


# ---------------- 截屏识别 ----------------

def region_box(region):
    return {"left": int(region["x"]), "top": int(region["y"]),
            "width": int(region["width"]), "height": int(region["height"])}


def capture_loop(state, config, recognizer, stop_event):
    import cv2
    import mss
    import numpy as np

    left_box = region_box(config["left_score_region"])
    right_box = region_box(config["right_score_region"])
    interval = float(config.get("poll_interval_seconds", 0.5))
    save_debug = bool(config.get("save_debug_crops", False))
    with mss.mss() as sct:
        while not stop_event.is_set():
            try:
                left_img = np.array(sct.grab(left_box))[:, :, :3]
                right_img = np.array(sct.grab(right_box))[:, :, :3]
                if save_debug:
                    cv2.imwrite(os.path.join(BASE_DIR, "debug_left.png"), left_img)
                    cv2.imwrite(os.path.join(BASE_DIR, "debug_right.png"), right_img)
                state.feed_recognition(recognizer.recognize(left_img),
                                       recognizer.recognize(right_img))
            except Exception as exc:  # 截屏偶发失败不退出，保持上次比分
                print(f"[warn] 截屏/识别失败（保持上次比分）：{exc}")
            stop_event.wait(interval)


def capture_loop_scoreboard(state, config, stop_event):
    """方案B：截全屏 -> TAB 记分板识别 -> 选手表；同时用顶部比分条读比分。

    TAB 由闲置电脑观战席人工/物理按住，本程序只读画面，不自动按键。
    记分板没显示（识别置信度全低）时保留上次选手数据。
    """
    import mss
    import numpy as np

    from scoreboard import ScoreboardRecognizer, ScoreboardTracker

    sb_rec = ScoreboardRecognizer(config)
    tracker = ScoreboardTracker(config)
    score_rec = ScoreRecognizer(config)
    interval = float(config.get("poll_interval_seconds", 0.5))
    save_debug = bool(config.get("save_debug_crops", False))
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        while not stop_event.is_set():
            try:
                frame = np.array(sct.grab(monitor))[:, :, :3]
                if save_debug:
                    import cv2
                    cv2.imwrite(os.path.join(BASE_DIR, "debug_frame.png"), frame)
                records = sb_rec.recognize_frame(frame)
                if any(r["confidence"] > 0 for r in records):
                    state.update_players(tracker.feed(records))
                # 比分仍读顶部比分条（记分板不含大比分数字时兜底）
                h, w = frame.shape[:2]
                sx = w / float(config.get("screen_width", 1920))
                sy = h / float(config.get("screen_height", 1080))

                def crop(region):
                    x, y = int(region["x"] * sx), int(region["y"] * sy)
                    return frame[y:y + int(region["height"] * sy),
                                 x:x + int(region["width"] * sx)]

                state.feed_recognition(
                    score_rec.recognize(crop(config["left_score_region"])),
                    score_rec.recognize(crop(config["right_score_region"])))
            except Exception as exc:
                print(f"[warn] 记分板识别失败（保留上次数据）：{exc}")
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
    records = tracker.feed(rec.recognize_frame(img))  # 第二帧满足连续确认
    for r in records:
        print(f"{r['team']}{r['slot'] + 1} id={r['id']} agent={r['agent']} "
              f"credits={r['credits']} KDA={r['kills']}/{r['deaths']}/{r['assists']} "
              f"ult={r['ult_points']} alive={r['alive']} conf={r['confidence']}")
    return 0


def recognize_image_file(config, recognizer, path):
    import cv2

    img = cv2.imread(path)
    if img is None:
        print(f"读不到图片：{path}")
        return 1
    h, w = img.shape[:2]
    sx = w / float(config.get("screen_width", 1920))
    sy = h / float(config.get("screen_height", 1080))

    def crop(region):
        x = int(region["x"] * sx); y = int(region["y"] * sy)
        cw = int(region["width"] * sx); ch = int(region["height"] * sy)
        return img[y:y + ch, x:x + cw]

    left = recognizer.recognize(crop(config["left_score_region"]))
    right = recognizer.recognize(crop(config["right_score_region"]))
    print(f"识别结果：左 {left} : 右 {right}")
    return 0 if left is not None and right is not None else 2


def capture_once(config):
    import cv2
    import mss
    import numpy as np

    with mss.mss() as sct:
        for name, key in (("debug_left.png", "left_score_region"),
                          ("debug_right.png", "right_score_region")):
            img = np.array(sct.grab(region_box(config[key])))[:, :, :3]
            cv2.imwrite(os.path.join(BASE_DIR, name), img)
            print(f"已保存 {name}（{img.shape[1]}x{img.shape[0]}）")


def keyboard_loop(state, stop_event):
    """Windows 控制台按键兜底；非 Windows 直接跳过（用控制页）。"""
    try:
        import msvcrt
    except ImportError:
        return
    actions = {"1": "left_plus", "2": "left_minus", "3": "right_plus",
               "4": "right_minus", "r": "reset", "p": "toggle_pause"}
    print("按键兜底：1/2 左队加/减分，3/4 右队加/减分，r 重置，p 暂停/恢复自动，q 退出")
    while not stop_event.is_set():
        if msvcrt.kbhit():
            key = msvcrt.getch().decode("utf-8", "ignore").lower()
            if key == "q":
                stop_event.set()
                break
            if key in actions:
                state.manual(actions[key])
        time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description="无畏契约直播 HUD 原型")
    parser.add_argument("--demo", action="store_true", help="不截屏，只起服务手动改分")
    parser.add_argument("--scheme", choices=["A", "B"], help="A=顶部比分条 B=TAB记分板")
    parser.add_argument("--image", help="对一张截图按 config 区域识别比分一次")
    parser.add_argument("--scoreboard-image", help="对一张 TAB 记分板截图识别一次")
    parser.add_argument("--capture-once", action="store_true", help="截一次比分区域存图")
    args = parser.parse_args()

    config = load_config()
    if args.scheme:
        config["scheme"] = args.scheme
    recognizer = ScoreRecognizer(config)
    print(f"模板字体：{recognizer.font_used or '未找到（请在 config 里填 template_font_path）'}")
    if recognizer.user_template_digits:
        print(f"已加载用户校准模板数字：{recognizer.user_template_digits}")

    if args.scoreboard_image:
        return recognize_scoreboard_file(config, args.scoreboard_image)
    if args.image:
        return recognize_image_file(config, recognizer, args.image)
    if args.capture_once:
        capture_once(config)
        return 0

    state = ScoreState(config)
    write_score_file(state.snapshot())
    start_server(state, int(config.get("http_port", 8765)))
    stop_event = threading.Event()
    threading.Thread(target=keyboard_loop, args=(state, stop_event), daemon=True).start()
    threading.Thread(target=phase_tick_loop, args=(state, stop_event), daemon=True).start()
    if args.demo:
        print("演示模式：不截屏。用控制页改分，HUD 会自动更新。Ctrl+C 退出。")
    elif state.scheme == "B":
        threading.Thread(target=capture_loop_scoreboard,
                         args=(state, config, stop_event), daemon=True).start()
        print("方案B运行中：读 TAB 记分板画面（TAB 需人工/物理按住，程序不自动按键）。Ctrl+C 退出。")
    else:
        threading.Thread(target=capture_loop,
                         args=(state, config, recognizer, stop_event), daemon=True).start()
        print("方案A运行中（只截屏幕顶部比分区域）。Ctrl+C 退出。")
    try:
        while not stop_event.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        stop_event.set()
    print("已退出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
