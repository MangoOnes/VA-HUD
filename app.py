"""VA-HUD 桌面程序：无畏契约自办赛 HUD（打包为 VA-HUD.exe）。

单窗口完成全部操作：开始/暂停识别、10 人预览、手动修正、比分与阶段、
队名与选手名单、HUD 设置与布局拖拽、预设保存/切换。
HUD 本体是独立透明置顶窗口，供 OBS「窗口捕获」；本地 HTTP 浏览器源为
可选输出（默认关，HUD 设置页可开）。

识别方式只有一种：闲置电脑观战按住 TAB（人工/物理按住），程序只读画面
识别记分板。不读内存、不调用游戏接口、不自动按键。

GUI 与核心逻辑分离：HudController 不依赖 tkinter，可无显示器导入测试。
"""
import copy
import os
import sys
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from main import (ScoreState, capture_loop_scoreboard, load_config,  # noqa: E402
                  phase_tick_loop, save_config, sender_loop, start_server)
from paths import data_path  # noqa: E402

COMPONENTS = {
    "matchbar": ("顶部比分条", 800, 120),
    "left_panel": ("左队面板", 340, 320),
    "right_panel": ("右队面板", 340, 320),
    "economy": ("经济条", 620, 64),
    "round_history": ("回合历史", 420, 44),
    "banner": ("阶段横幅", 420, 76),
}
DEFAULT_PRESET = {
    "colors": {"attack": "#ff4655", "defense": "#00c4b3",
               "panel": "#0f1923", "text": "#ece8e1"},
    "components": {
        "matchbar": {"x": 560, "y": 18, "visible": True},
        "left_panel": {"x": 24, "y": 300, "visible": True},
        "right_panel": {"x": 1556, "y": 300, "visible": True},
        "economy": {"x": 650, "y": 880, "visible": True},
        "round_history": {"x": 750, "y": 150, "visible": True},
        "banner": {"x": 750, "y": 210, "visible": True},
    },
    "font_scale": 1.0, "opacity": 0.95, "auto_collapse": True,
}


def merged_preset(preset):
    """把预设与默认值合并，保证字段齐全（旧预设兼容）。"""
    result = copy.deepcopy(DEFAULT_PRESET)
    if isinstance(preset, dict):
        for key, value in preset.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                for sub_key, sub_value in value.items():
                    if isinstance(sub_value, dict) and isinstance(result[key].get(sub_key), dict):
                        result[key][sub_key].update(sub_value)
                    else:
                        result[key][sub_key] = sub_value
            else:
                result[key] = value
    return result


class HudController:
    """核心逻辑：状态、识别线程、可选 HTTP 服务（无 GUI 依赖）。"""

    def __init__(self, config=None, demo=False):
        self.config = config if config is not None else load_config()
        self.demo = demo
        self.state = ScoreState(self.config)
        self.server = None
        self.receiver_server = None
        self.sender_thread = None
        self.sender_stop = threading.Event()
        self.sender_status = ""
        self.stop_event = threading.Event()
        self.capture_thread = None
        self.running = False
        self._phase_stop = threading.Event()
        threading.Thread(target=phase_tick_loop,
                         args=(self.state, self._phase_stop), daemon=True).start()
        if self.config.get("http_enabled"):
            self.set_http(True)
        if self.config.get("receiver_enabled"):
            self.set_receiver(True)

    # ---- 识别 ----
    def start_capture(self):
        if self.running:
            return
        if not self.demo:
            self.stop_event = threading.Event()
            self.capture_thread = threading.Thread(
                target=capture_loop_scoreboard,
                args=(self.state, self.config, self.stop_event), daemon=True)
            self.capture_thread.start()
        self.running = True

    def stop_capture(self):
        self.stop_event.set()
        self.running = False

    def toggle_pause(self):
        return self.state.manual("toggle_pause")

    # ---- 可选 HTTP 浏览器源 ----
    @property
    def http_enabled(self):
        return self.server is not None

    def set_http(self, enabled):
        if enabled and self.server is None:
            self.server = start_server(self.state, int(self.config.get("http_port", 8765)))
        elif not enabled and self.server is not None:
            self.server.shutdown()
            self.server = None
        self.config["http_enabled"] = bool(enabled)
        return self.http_enabled

    def http_url(self):
        return f"http://127.0.0.1:{int(self.config.get('http_port', 8765))}/"

    # ---- 导播台接收端 / 发送端（局域网） ----
    @property
    def receiver_enabled(self):
        return self.receiver_server is not None

    def set_receiver(self, enabled):
        if enabled and self.receiver_server is None:
            self.receiver_server = start_server(
                self.state, int(self.config.get("receiver_port", 8766)),
                host="0.0.0.0", ingest_token=str(self.config.get("ingest_token", "")))
        elif not enabled and self.receiver_server is not None:
            self.receiver_server.shutdown()
            self.receiver_server = None
        self.config["receiver_enabled"] = bool(enabled)
        return self.receiver_enabled

    @property
    def sender_running(self):
        return self.sender_thread is not None and self.sender_thread.is_alive()

    def start_sender(self, director_url, token=""):
        if self.sender_running:
            return
        self.config["director_url"] = director_url
        self.config["ingest_token"] = token
        self.sender_stop = threading.Event()
        if self.demo:
            self.sender_status = "演示模式不截屏/不发送"
            return
        self.sender_thread = threading.Thread(
            target=sender_loop,
            args=(self.config, director_url, token, self.sender_stop,
                  lambda text: setattr(self, "sender_status", text)),
            daemon=True)
        self.sender_thread.start()
        self.sender_status = "发送端启动中"

    def stop_sender(self):
        self.sender_stop.set()
        self.sender_status = "发送端已停止"

    # ---- 配置保存 ----
    def persist_config(self):
        self.config["team_left_name"] = self.state.team_left
        self.config["team_right_name"] = self.state.team_right
        self.config.setdefault("match", {})["bo"] = self.state.bo
        self.config["match"]["left_side"] = self.state.left_side
        self.config["match"]["map_name"] = self.state.map_name
        self.config["team_left_short"] = self.state.team_left_short
        self.config["team_right_short"] = self.state.team_right_short
        self.config["team_left_logo"] = self.state.team_left_logo
        self.config["team_right_logo"] = self.state.team_right_logo
        save_config(self.config)

    def update_roster(self, team_left, team_right, roster):
        self.state.manual("set_names", {"team_left": team_left, "team_right": team_right})
        self.config["roster"] = roster
        self.state.apply_roster(roster)
        self.persist_config()

    def update_region(self, region):
        self.config.setdefault("scoreboard", {})["region"] = region
        self.persist_config()
        if self.running and not self.demo:  # 重启识别线程使新区域生效
            self.stop_capture()
            self.start_capture()

    def save_calibration_image(self):
        """截全屏并画记分板 10 行框，存 calibration.png 供对照校准。"""
        import cv2
        import mss
        import numpy as np

        with mss.mss() as sct:
            shot = np.array(sct.grab(sct.monitors[1]))[:, :, :3].copy()
        h, w = shot.shape[:2]
        sx = w / float(self.config.get("screen_width", 1920))
        sy = h / float(self.config.get("screen_height", 1080))
        r = self.config.get("scoreboard", {}).get("region", {})
        y = r.get("y", 210)
        for i in range(10):
            if i == 5:
                y += r.get("team_gap", 0)
            x0, y0 = int(r.get("x", 360) * sx), int(y * sy)
            x1 = int((r.get("x", 360) + r.get("width", 1200)) * sx)
            y1 = int((y + r.get("row_height", 52)) * sy)
            cv2.rectangle(shot, (x0, y0), (x1, y1), (0, 220, 220), 2)
            cv2.putText(shot, str(i + 1), (x0 - 28, y1 - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 220), 2)
            y += r.get("row_height", 52) + r.get("row_gap", 0)
        path = data_path("calibration.png")
        cv2.imwrite(path, shot)
        return path

    def snapshot(self):
        snap = self.state.snapshot()
        snap["running"] = self.running
        snap["demo"] = self.demo
        snap["http_enabled"] = self.http_enabled
        snap["receiver_enabled"] = self.receiver_enabled
        snap["sender_running"] = self.sender_running
        snap["sender_status"] = self.sender_status
        snap["preset"] = merged_preset(snap["preset"])
        return snap

    def shutdown(self):
        self.stop_capture()
        self.stop_sender()
        if self.receiver_server is not None:
            self.receiver_server.shutdown()
            self.receiver_server = None
        self._phase_stop.set()
        if self.server is not None:
            self.server.shutdown()
            self.server = None


# ---------------- HUD 透明窗口 ----------------

class HudOverlay:
    """独立透明置顶 HUD 窗口（无边框），供 OBS 窗口捕获。

    Windows 用 transparentcolor 做真透明，OBS 窗口捕获需勾选
    「允许透明度」或用窗口捕获的 Alpha 选项；点击穿透可选（Windows）。
    """

    TRANSPARENT = "#010203"

    def __init__(self, root, controller):
        import tkinter as tk

        self.tk = tk
        self.controller = controller
        self.click_through = False
        win = tk.Toplevel(root)
        win.title("VA-HUD")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        w, h = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{w}x{h}+0+0")
        try:
            win.attributes("-transparentcolor", self.TRANSPARENT)
        except tk.TclError:
            pass  # 非 Windows 无此属性，退化为深色底窗口
        self.win = win
        self.canvas = tk.Canvas(win, width=w, height=h,
                                bg=self.TRANSPARENT, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.visible = False
        self._logo_cache = {}
        win.withdraw()
        self._refresh()

    def show(self):
        self.visible = True
        self.win.deiconify()
        self.win.attributes("-topmost", True)
        if self.click_through:
            self._apply_click_through()

    def hide(self):
        self.visible = False
        self.win.withdraw()

    def set_click_through(self, enabled):
        self.click_through = bool(enabled)
        if self.visible:
            self._apply_click_through()

    def _apply_click_through(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            if self.click_through:
                style |= 0x80000 | 0x20  # WS_EX_LAYERED | WS_EX_TRANSPARENT
            else:
                style &= ~0x20
            ctypes.windll.user32.SetWindowLongW(hwnd, -20, style)
        except Exception:
            pass

    def _refresh(self):
        if self.visible:
            try:
                self._draw(self.controller.snapshot())
            except Exception:
                pass
        self.win.after(500, self._refresh)

    def _draw(self, snap):
        c = self.canvas
        c.delete("all")
        w, h = self.win.winfo_width(), self.win.winfo_height()
        sx, sy = w / 1920.0, h / 1080.0
        preset = snap["preset"]
        colors = preset["colors"]
        comps = preset["components"]
        fs = float(preset.get("font_scale", 1.0))
        try:
            self.win.attributes("-alpha", float(preset.get("opacity", 0.95)))
        except self.tk.TclError:
            pass
        collapsed = (preset.get("auto_collapse", True) and snap["phase"] == "live"
                     and snap["phase_elapsed"] > snap["live_collapse_delay"])
        if snap.get("scene", "live") != "live":
            self._draw_scene(snap, preset, sx, sy, fs)
            if snap["scene"] != "pause":
                return
            # pause 场景：全屏暂停页已画，不再叠实况 HUD
            return

        def pos(name):
            comp = comps.get(name, {})
            return comp.get("x", 0) * sx, comp.get("y", 0) * sy

        def visible(name):
            if not comps.get(name, {}).get("visible", True):
                return False
            if collapsed and name in ("left_panel", "right_panel", "economy", "banner"):
                return False
            return True

        def font(size, bold=False):
            return ("Microsoft YaHei", max(9, int(size * fs * sx)),
                    "bold" if bold else "normal")

        left_color = colors["attack"] if snap["left_side"] == "attack" else colors["defense"]
        right_color = colors["defense"] if snap["left_side"] == "attack" else colors["attack"]

        if visible("matchbar"):
            x, y = pos("matchbar")
            bw, bh = 800 * sx, 92 * sy
            c.create_rectangle(x, y, x + bw, y + bh, fill=colors["panel"], outline="")
            c.create_rectangle(x, y + bh - 6 * sy, x + bw / 2, y + bh, fill=left_color, outline="")
            c.create_rectangle(x + bw / 2, y + bh - 6 * sy, x + bw, y + bh, fill=right_color, outline="")
            c.create_text(x + bw * 0.25, y + bh * 0.42, text=snap["team_left"],
                          fill=colors["text"], font=font(26, True))
            c.create_text(x + bw * 0.75, y + bh * 0.42, text=snap["team_right"],
                          fill=colors["text"], font=font(26, True))
            c.create_text(x + bw / 2, y + bh * 0.42,
                          text=f"{snap['left']} : {snap['right']}",
                          fill=colors["text"], font=font(44, True))
            c.create_text(x + bw / 2, y + bh + 16 * sy,
                          text=f"BO{snap['bo']} · 第{snap['round']}回合"
                               + (f" · {snap['map_name']}" if snap["map_name"] else ""),
                          fill=colors["text"], font=font(15))

        for name, team, color in (("left_panel", "left", left_color),
                                  ("right_panel", "right", right_color)):
            if not visible(name):
                continue
            x, y = pos(name)
            pw, ph = 340 * sx, 320 * sy
            c.create_rectangle(x, y, x + pw, y + ph, fill=colors["panel"], outline="")
            c.create_rectangle(x, y, x + pw, y + 5 * sy, fill=color, outline="")
            for i, p in enumerate([q for q in snap["players"] if q["team"] == team]):
                ry = y + (18 + i * 60) * sy
                fg = colors["text"] if p["alive"] else "#6b7680"
                kda = "/".join("-" if p[k] is None else str(p[k])
                               for k in ("kills", "deaths", "assists"))
                ult = "-" if p["ult_points"] is None else f"{p['ult_points']}/{p['ult_max']}"
                ult_fg = "#ffd166" if (p["ult_points"] or 0) >= p["ult_max"] else fg
                c.create_text(x + 14 * sx, ry, anchor="w", fill=fg, font=font(19, True),
                              text=p["display"] or p["id"] or f"选手{i + 1}")
                c.create_text(x + 14 * sx, ry + 26 * sy, anchor="w", fill=fg, font=font(14),
                              text=f"{p['agent'] or '—'}  资金 {'—' if p['credits'] is None else p['credits']}"
                                   f"  KDA {kda}")
                c.create_text(x + pw - 14 * sx, ry + 13 * sy, anchor="e", fill=ult_fg,
                              font=font(16, True), text=f"大招 {ult}")

        if visible("economy"):
            x, y = pos("economy")
            ew, eh = 620 * sx, 52 * sy
            c.create_rectangle(x, y, x + ew, y + eh, fill=colors["panel"], outline="")
            c.create_text(x + ew / 2, y + eh / 2, fill=colors["text"], font=font(19, True),
                          text=f"经济  {snap['economy']['left']}  :  {snap['economy']['right']}")

        if visible("round_history"):
            x, y = pos("round_history")
            for i, winner in enumerate(snap["round_history"][-24:]):
                cx = x + (14 + i * 26) * sx
                color = left_color if winner == "L" else right_color
                r = 8 * sx
                c.create_polygon(cx, y, cx + r, y + r, cx, y + 2 * r, cx - r, y + r,
                                 fill=color, outline="")

        if visible("banner"):
            text = {"buy": f"购买阶段 {max(0, int(snap['buy_seconds'] - snap['phase_elapsed']))}s",
                    "timeout": "战术暂停", "round_end": "回合结束"}.get(snap["phase"], "")
            if text:
                x, y = pos("banner")
                bw, bh = 420 * sx, 60 * sy
                c.create_rectangle(x, y, x + bw, y + bh, fill=colors["panel"], outline="")
                c.create_text(x + bw / 2, y + bh / 2, text=text,
                              fill=colors["text"], font=font(24, True))


    def _logo(self, path, max_w, max_h):
        """加载队徽图片（tk PhotoImage，PNG/GIF），按目标尺寸缩放并缓存。"""
        if not path or not os.path.isfile(path):
            return None
        key = (path, int(max_w), int(max_h))
        if key in self._logo_cache:
            return self._logo_cache[key]
        try:
            img = self.tk.PhotoImage(file=path)
            factor = max(1, int(max(img.width() / max_w, img.height() / max_h)) + 1)
            if factor > 1:
                img = img.subsample(factor, factor)
        except Exception:
            img = None
        self._logo_cache[key] = img
        return img

    def _draw_scene(self, snap, preset, sx, sy, fs):
        """导播台全屏场景：待机/地图开场/对阵介绍/暂停/赛后结算。"""
        c = self.canvas
        w, h = self.win.winfo_width(), self.win.winfo_height()
        colors = preset["colors"]
        scene = snap.get("scene", "standby")

        def font(size, bold=False):
            return ("Microsoft YaHei", max(10, int(size * fs * sx)),
                    "bold" if bold else "normal")

        c.create_rectangle(0, 0, w, h, fill=colors["panel"], outline="")
        c.create_rectangle(0, h * 0.86, w, h * 0.86 + 6 * sy, fill="#ff4655", outline="")
        left_name = snap["team_left_short"] or snap["team_left"]
        right_name = snap["team_right_short"] or snap["team_right"]
        countdown = snap.get("countdown_remaining")
        countdown_text = ("" if countdown is None else
                          f"{countdown // 60:02d}:{countdown % 60:02d}")

        def teams_row(y, name_size=54):
            for cx, name, logo_path in ((w * 0.28, left_name, snap["team_left_logo"]),
                                        (w * 0.72, right_name, snap["team_right_logo"])):
                logo = self._logo(logo_path, 220 * sx, 220 * sy)
                if logo is not None:
                    c.create_image(cx, y - 150 * sy, image=logo)
                c.create_text(cx, y, text=name, fill=colors["text"],
                              font=font(name_size, True))
            c.create_text(w / 2, y, text="VS", fill="#ff4655", font=font(44, True))

        if scene == "standby":
            c.create_text(w / 2, h * 0.30, text="VA-HUD", fill=colors["text"],
                          font=font(72, True))
            c.create_text(w / 2, h * 0.42, text="比赛即将开始", fill=colors["text"],
                          font=font(36))
            if countdown_text:
                c.create_text(w / 2, h * 0.56, text=countdown_text,
                              fill="#ff4655", font=font(64, True))
            teams_row(h * 0.76, 40)
        elif scene == "map_intro":
            c.create_text(w / 2, h * 0.28, text="本场地图", fill=colors["text"],
                          font=font(34))
            c.create_text(w / 2, h * 0.42, text=snap["map_name"] or "待定",
                          fill=colors["text"], font=font(80, True))
            teams_row(h * 0.72, 44)
        elif scene == "matchup":
            c.create_text(w / 2, h * 0.16, text=f"BO{snap['bo']} 对阵介绍",
                          fill=colors["text"], font=font(36, True))
            teams_row(h * 0.40, 56)
            for team, cx in (("left", w * 0.28), ("right", w * 0.72)):
                players = [p for p in snap["players"] if p["team"] == team]
                for i, p in enumerate(players):
                    c.create_text(cx, h * 0.55 + i * 52 * sy, fill=colors["text"],
                                  font=font(26),
                                  text=f"{p['display'] or p['id']} · {p['agent'] or '—'}")
        elif scene == "pause":
            c.create_text(w / 2, h * 0.38, text="战术暂停", fill=colors["text"],
                          font=font(72, True))
            c.create_text(w / 2, h * 0.54,
                          text=f"{left_name}  {snap['left']} : {snap['right']}  {right_name}",
                          fill=colors["text"], font=font(40, True))
            if countdown_text:
                c.create_text(w / 2, h * 0.66, text=countdown_text,
                              fill="#ff4655", font=font(48, True))
        elif scene == "result":
            winner = (snap["team_left"] if snap["left"] > snap["right"] else
                      snap["team_right"] if snap["right"] > snap["left"] else "平局")
            c.create_text(w / 2, h * 0.18, text="赛后结算", fill=colors["text"],
                          font=font(40, True))
            c.create_text(w / 2, h * 0.32,
                          text=f"{left_name}  {snap['left']} : {snap['right']}  {right_name}",
                          fill=colors["text"], font=font(56, True))
            c.create_text(w / 2, h * 0.44, text=f"胜方：{winner}",
                          fill="#ff4655", font=font(36, True))
            for team, cx in (("left", w * 0.28), ("right", w * 0.72)):
                players = [p for p in snap["players"] if p["team"] == team]
                for i, p in enumerate(players):
                    kda = "/".join("-" if p[k] is None else str(p[k])
                                   for k in ("kills", "deaths", "assists"))
                    c.create_text(cx, h * 0.58 + i * 48 * sy, fill=colors["text"],
                                  font=font(24),
                                  text=f"{p['display'] or p['id']}  KDA {kda}")


# ---------------- 桌面程序界面 ----------------

def main():
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    demo = "--demo" in sys.argv
    controller = HudController(demo=demo)
    state = controller.state
    BG, FG, PANEL, ACCENT = "#0f1923", "#ece8e1", "#1f2d3a", "#ff4655"

    root = tk.Tk()
    root.title("VA-HUD 无畏契约自办赛 HUD" + ("（演示模式）" if demo else ""))
    root.geometry("920x700")
    root.configure(bg=BG)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", font=("Microsoft YaHei", 12), padding=(14, 6))
    style.configure("TFrame", background=BG)

    overlay = HudOverlay(root, controller)

    def label(parent, text, **kw):
        kw.setdefault("bg", BG)
        kw.setdefault("fg", FG)
        kw.setdefault("font", ("Microsoft YaHei", 12))
        return tk.Label(parent, text=text, **kw)

    def button(parent, text, cmd, accent=False):
        return tk.Button(parent, text=text, command=cmd,
                         bg=ACCENT if accent else PANEL, fg="#fff" if accent else FG,
                         activebackground="#2a3d4f", font=("Microsoft YaHei", 12),
                         padx=12, pady=6)

    def entry(parent, width=12, value=""):
        e = tk.Entry(parent, width=width, font=("Microsoft YaHei", 12))
        e.insert(0, str(value))
        return e

    status_var = tk.StringVar(value="状态：未开始识别。闲置电脑观战按住 TAB 后点「开始识别」。")
    label(root, "VA-HUD · TAB 记分板识别（只读画面，不读内存、不自动按键）",
          font=("Microsoft YaHei", 15, "bold")).pack(anchor="w", padx=16, pady=(12, 4))
    label(root, "", textvariable=status_var, fg="#8b978f").pack(anchor="w", padx=16)

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=12, pady=10)
    tab_main = ttk.Frame(notebook)
    tab_roster = ttk.Frame(notebook)
    tab_hud = ttk.Frame(notebook)
    notebook.add(tab_main, text="识别与控制")
    notebook.add(tab_roster, text="队名与名单")
    notebook.add(tab_hud, text="HUD 设置")

    # ===== 识别与控制 =====
    btn_row = tk.Frame(tab_main, bg=BG)
    btn_row.pack(anchor="w", padx=8, pady=8)

    def on_start():
        controller.start_capture()
        status_var.set("状态：识别运行中" + ("（演示模式不截屏）" if demo else "（请保持 TAB 记分板显示）"))

    def on_stop():
        controller.stop_capture()
        status_var.set("状态：已停止识别")

    def on_pause():
        snap = controller.toggle_pause()
        status_var.set("状态：自动识别已暂停（手动模式）" if snap["auto_paused"]
                       else "状态：自动识别已恢复")

    def on_overlay():
        if overlay.visible:
            overlay.hide()
            status_var.set("状态：HUD 窗口已隐藏")
        else:
            overlay.show()
            status_var.set("状态：HUD 窗口已显示，OBS 用「窗口捕获」选 VA-HUD")

    for text, cmd, accent in (("▶ 开始识别", on_start, True), ("⏸ 暂停/恢复", on_pause, False),
                              ("⏹ 停止", on_stop, False), ("显示/隐藏 HUD 窗口", on_overlay, False)):
        button(btn_row, text, cmd, accent).pack(side="left", padx=4)

    # 导播台场景卡片：点选预览，Enter 播出，Esc 回待机（数字键 1-6 选场景）
    SCENE_LABELS = (("standby", "1 待机"), ("map_intro", "2 地图开场"),
                    ("matchup", "3 对阵介绍"), ("live", "4 游戏实况"),
                    ("pause", "5 暂停"), ("result", "6 赛后结算"))
    scene_row = tk.Frame(tab_main, bg=BG)
    scene_row.pack(anchor="w", padx=8, pady=4)
    label(scene_row, "场景：").pack(side="left")
    scene_buttons = {}

    def refresh_scene_buttons():
        snap = controller.snapshot()
        for scene, btn in scene_buttons.items():
            if scene == snap["scene"]:
                btn.configure(bg=ACCENT, fg="#fff")
            elif scene == snap["preview_scene"]:
                btn.configure(bg="#7a2430", fg="#fff")
            else:
                btn.configure(bg=PANEL, fg=FG)

    def on_preview(scene):
        state.set_preview_scene(scene)
        refresh_scene_buttons()
        status_var.set(f"状态：预览场景「{dict(SCENE_LABELS)[scene]}」，Enter 播出")

    def on_go_live():
        snap = state.go_live()
        refresh_scene_buttons()
        status_var.set(f"状态：已播出场景「{dict(SCENE_LABELS)[snap['scene']]}」")

    for scene, text in SCENE_LABELS:
        btn = button(scene_row, text, lambda sc=scene: on_preview(sc))
        btn.pack(side="left", padx=3)
        scene_buttons[scene] = btn
    button(scene_row, "▶ 播出 (Enter)", on_go_live, accent=True).pack(side="left", padx=6)
    refresh_scene_buttons()

    def on_key(event):
        if isinstance(event.widget, (tk.Entry, tk.Spinbox, ttk.Combobox)):
            return
        scene_by_key = {str(i + 1): scene for i, (scene, _t) in enumerate(SCENE_LABELS)}
        if event.keysym in scene_by_key:
            on_preview(scene_by_key[event.keysym])
        elif event.keysym == "Return":
            on_go_live()
        elif event.keysym == "Escape":
            state.set_scene("standby")
            refresh_scene_buttons()
            status_var.set("状态：已回待机场景")

    root.bind("<KeyPress>", on_key)

    # 发送端 / 接收端（分机模式）
    link_row = tk.Frame(tab_main, bg=BG)
    link_row.pack(anchor="w", padx=8, pady=4)
    receiver_var = tk.BooleanVar(value=controller.receiver_enabled)

    def on_receiver_toggle():
        try:
            enabled = controller.set_receiver(receiver_var.get())
            controller.persist_config()
            status_var.set(f"状态：接收端已开启，发送端填本机局域网IP:"
                           f"{controller.config.get('receiver_port', 8766)}"
                           if enabled else "状态：接收端已关闭")
        except OSError as exc:
            receiver_var.set(False)
            messagebox.showerror("开启失败", f"端口可能被占用：{exc}")

    tk.Checkbutton(link_row, text="导播机接收端", variable=receiver_var, bg=BG, fg=FG,
                   selectcolor=PANEL, command=on_receiver_toggle).pack(side="left", padx=4)
    label(link_row, "导播机地址").pack(side="left", padx=(10, 0))
    director_entry = entry(link_row, 26, controller.config.get("director_url", ""))
    director_entry.pack(side="left", padx=3)
    label(link_row, "令牌").pack(side="left")
    token_entry = entry(link_row, 12, controller.config.get("ingest_token", ""))
    token_entry.pack(side="left", padx=3)

    def on_sender_start():
        controller.start_sender(director_entry.get().strip(), token_entry.get().strip())
        controller.persist_config()
        status_var.set("状态：发送端已启动（读本机 TAB 记分板发往导播机）")

    def on_sender_stop():
        controller.stop_sender()
        status_var.set("状态：发送端已停止")

    button(link_row, "启动发送端", on_sender_start).pack(side="left", padx=3)
    button(link_row, "停止发送", on_sender_stop).pack(side="left", padx=3)

    score_var = tk.StringVar(value="")
    label(tab_main, "", textvariable=score_var,
          font=("Microsoft YaHei", 17, "bold")).pack(anchor="w", padx=12, pady=4)

    score_row = tk.Frame(tab_main, bg=BG)
    score_row.pack(anchor="w", padx=8, pady=2)
    label(score_row, "比分（手动）：").pack(side="left")
    for text, action in (("左队 +1", "left_plus"), ("左队 -1", "left_minus"),
                         ("右队 +1", "right_plus"), ("右队 -1", "right_minus"),
                         ("重置", "reset"), ("攻防互换", "swap_side"),
                         ("撤销回合", "history_undo")):
        button(score_row, text, lambda a=action: state.manual(a)).pack(side="left", padx=3)
    label(score_row, " BO").pack(side="left")
    bo_var = tk.StringVar(value=str(state.bo))
    ttk.Combobox(score_row, textvariable=bo_var, values=["1", "3", "5"], width=4,
                 state="readonly").pack(side="left", padx=3)
    button(score_row, "确定", lambda: (state.manual("set_bo", {"bo": int(bo_var.get())}),
                                      controller.persist_config())).pack(side="left", padx=3)

    phase_row = tk.Frame(tab_main, bg=BG)
    phase_row.pack(anchor="w", padx=8, pady=4)
    label(phase_row, "阶段：").pack(side="left")
    for phase, text in (("buy", "购买"), ("live", "回合进行"),
                        ("round_end", "回合结束"), ("timeout", "暂停")):
        button(phase_row, text, lambda p=phase: state.set_phase(p)).pack(side="left", padx=3)
    phase_auto_var = tk.BooleanVar(value=state.phase_auto)
    tk.Checkbutton(phase_row, text="阶段自动切换", variable=phase_auto_var, bg=BG, fg=FG,
                   selectcolor=PANEL,
                   command=lambda: state.set_phase(state.phase, phase_auto_var.get())
                   ).pack(side="left", padx=8)

    columns = ("team", "display", "agent", "credits", "kda", "ult", "alive", "conf")
    tree = ttk.Treeview(tab_main, columns=columns, show="headings", height=10)
    for col, title, width in (("team", "队", 50), ("display", "选手", 160),
                              ("agent", "英雄", 90), ("credits", "资金", 80),
                              ("kda", "K/D/A", 110), ("ult", "大招", 80),
                              ("alive", "存活", 60), ("conf", "置信度", 80)):
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="center")
    tree.pack(fill="x", padx=12, pady=8)

    fix = tk.Frame(tab_main, bg=BG)
    fix.pack(anchor="w", padx=8, pady=4)
    label(fix, "修正选中选手：展示名").pack(side="left")
    fix_display = entry(fix, 12); fix_display.pack(side="left", padx=3)
    label(fix, "英雄").pack(side="left")
    fix_agent = entry(fix, 9); fix_agent.pack(side="left", padx=3)
    label(fix, "资金").pack(side="left")
    fix_credits = entry(fix, 7); fix_credits.pack(side="left", padx=3)
    label(fix, "K/D/A").pack(side="left")
    fix_kda = entry(fix, 10); fix_kda.pack(side="left", padx=3)
    label(fix, "大招").pack(side="left")
    fix_ult = entry(fix, 5); fix_ult.pack(side="left", padx=3)
    fix_alive = tk.BooleanVar(value=True)
    tk.Checkbutton(fix, text="存活", variable=fix_alive, bg=BG, fg=FG,
                   selectcolor=PANEL).pack(side="left", padx=4)

    def on_correct():
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("提示", "先在表格里选中一名选手")
            return
        idx = int(sel[0])
        fields = {"alive": fix_alive.get()}
        try:
            if fix_display.get().strip():
                fields["display"] = fix_display.get().strip()
            if fix_agent.get().strip():
                fields["agent"] = fix_agent.get().strip()
            if fix_credits.get().strip():
                fields["credits"] = int(fix_credits.get().strip())
            if fix_kda.get().strip():
                k, d, a = (int(v) for v in fix_kda.get().strip().split("/"))
                fields.update(kills=k, deaths=d, assists=a)
            if fix_ult.get().strip():
                fields["ult_points"] = int(fix_ult.get().strip())
        except ValueError:
            messagebox.showerror("错误", "数字格式不对（K/D/A 如 12/8/5）")
            return
        state.correct_player("left" if idx < 5 else "right", idx % 5, fields)
        status_var.set("状态：已手动修正选手数据")

    button(fix, "保存修正", on_correct, accent=True).pack(side="left", padx=6)

    calib = tk.Frame(tab_main, bg=BG)
    calib.pack(anchor="w", padx=8, pady=8)
    label(calib, "记分板区域校准（1920x1080 基准）：").pack(side="left")
    region = controller.config.get("scoreboard", {}).get("region", {})
    region_entries = {}
    for key, text in (("x", "x"), ("y", "y"), ("width", "宽"),
                      ("row_height", "行高"), ("row_gap", "行距"), ("team_gap", "队距")):
        label(calib, text).pack(side="left", padx=(6, 0))
        e = entry(calib, 6, region.get(key, 0))
        e.pack(side="left", padx=2)
        region_entries[key] = e

    def on_save_region():
        try:
            new_region = {k: int(e.get()) for k, e in region_entries.items()}
        except ValueError:
            messagebox.showerror("错误", "区域坐标必须是整数")
            return
        controller.update_region(new_region)
        status_var.set("状态：区域已保存并生效")

    def on_calibration_shot():
        try:
            path = controller.save_calibration_image()
            status_var.set(f"状态：校准截图已存 {path}，打开看黄框是否框住 10 行")
        except Exception as exc:
            messagebox.showerror("截图失败", str(exc))

    button(calib, "保存区域", on_save_region).pack(side="left", padx=6)
    button(calib, "保存校准截图", on_calibration_shot).pack(side="left", padx=3)

    # ===== 队名与名单 =====
    label(tab_roster, "填好队名和 10 名选手（ID 要和游戏内一致，识别靠它匹配），点保存生效。",
          fg="#8b978f").pack(anchor="w", padx=12, pady=8)
    name_row = tk.Frame(tab_roster, bg=BG)
    name_row.pack(anchor="w", padx=8, pady=4)
    label(name_row, "左队队名").pack(side="left")
    team_left_entry = entry(name_row, 16, state.team_left); team_left_entry.pack(side="left", padx=4)
    label(name_row, "右队队名").pack(side="left", padx=(12, 0))
    team_right_entry = entry(name_row, 16, state.team_right); team_right_entry.pack(side="left", padx=4)

    info_row = tk.Frame(tab_roster, bg=BG)
    info_row.pack(anchor="w", padx=8, pady=4)
    label(info_row, "左队简称").pack(side="left")
    short_left_entry = entry(info_row, 10, state.team_left_short); short_left_entry.pack(side="left", padx=3)
    label(info_row, "右队简称").pack(side="left", padx=(8, 0))
    short_right_entry = entry(info_row, 10, state.team_right_short); short_right_entry.pack(side="left", padx=3)
    label(info_row, "本场地图").pack(side="left", padx=(8, 0))
    map_entry = entry(info_row, 14, state.map_name); map_entry.pack(side="left", padx=3)
    label(info_row, "倒计时(分钟)").pack(side="left", padx=(8, 0))
    countdown_entry = entry(info_row, 6, "5"); countdown_entry.pack(side="left", padx=3)

    def on_countdown():
        try:
            minutes = float(countdown_entry.get())
        except ValueError:
            messagebox.showerror("错误", "倒计时填分钟数，如 5")
            return
        state.set_match_info({"countdown_seconds": minutes * 60})
        status_var.set(f"状态：倒计时 {minutes:g} 分钟已开始（待机/暂停场景显示）")

    button(info_row, "开始倒计时", on_countdown).pack(side="left", padx=4)
    button(info_row, "取消", lambda: state.set_match_info({"countdown_seconds": None})
           ).pack(side="left", padx=2)

    logo_entries = {}
    for team, title, current in (("left", "左队队徽", state.team_left_logo),
                                 ("right", "右队队徽", state.team_right_logo)):
        row = tk.Frame(tab_roster, bg=BG)
        row.pack(anchor="w", padx=8, pady=2)
        label(row, title).pack(side="left")
        e = entry(row, 52, current)
        e.pack(side="left", padx=4)
        logo_entries[team] = e

        def pick_logo(entry_widget=e):
            from tkinter import filedialog
            path = filedialog.askopenfilename(
                title="选择队徽图片", filetypes=[("图片", "*.png *.gif"), ("全部", "*.*")])
            if path:
                entry_widget.delete(0, "end")
                entry_widget.insert(0, path)

        button(row, "选择图片", pick_logo).pack(side="left", padx=3)

    roster_entries = {"left": [], "right": []}
    roster_cfg = controller.config.get("roster", {})
    for team, title in (("left", "左队"), ("right", "右队")):
        label(tab_roster, title, font=("Microsoft YaHei", 13, "bold")).pack(
            anchor="w", padx=12, pady=(10, 2))
        head = tk.Frame(tab_roster, bg=BG)
        head.pack(anchor="w", padx=12)
        for text, width in (("游戏ID", 22), ("展示名", 22), ("默认英雄", 14)):
            label(head, text, fg="#8b978f").pack(side="left", padx=2)
            tk.Frame(head, bg=BG, width=width * 4).pack(side="left")
        entries = roster_cfg.get(team) or []
        for slot in range(5):
            row = tk.Frame(tab_roster, bg=BG)
            row.pack(anchor="w", padx=12, pady=2)
            item = entries[slot] if slot < len(entries) else {}
            id_e = entry(row, 22, item.get("id", "")); id_e.pack(side="left", padx=2)
            disp_e = entry(row, 22, item.get("display", "")); disp_e.pack(side="left", padx=2)
            agent_e = entry(row, 14, item.get("agent", "")); agent_e.pack(side="left", padx=2)
            roster_entries[team].append((id_e, disp_e, agent_e))

    def on_save_roster():
        roster = {team: [{"id": id_e.get().strip(),
                          "display": disp_e.get().strip() or id_e.get().strip(),
                          "agent": agent_e.get().strip()}
                         for id_e, disp_e, agent_e in roster_entries[team]]
                  for team in ("left", "right")}
        state.set_match_info({
            "team_left_short": short_left_entry.get().strip(),
            "team_right_short": short_right_entry.get().strip(),
            "team_left_logo": logo_entries["left"].get().strip(),
            "team_right_logo": logo_entries["right"].get().strip(),
            "map_name": map_entry.get().strip()})
        controller.update_roster(team_left_entry.get().strip() or "左队",
                                 team_right_entry.get().strip() or "右队", roster)
        status_var.set("状态：队名与名单已保存")

    button(tab_roster, "保存队名与名单", on_save_roster, accent=True).pack(
        anchor="w", padx=12, pady=14)

    # ===== HUD 设置 =====
    preset = merged_preset(state.presets.get(state.active_preset, {}))
    preset_row = tk.Frame(tab_hud, bg=BG)
    preset_row.pack(anchor="w", padx=8, pady=8)
    label(preset_row, "预设：").pack(side="left")
    preset_var = tk.StringVar(value=state.active_preset)
    preset_box = ttk.Combobox(preset_row, textvariable=preset_var, width=18,
                              values=sorted(state.presets.keys()), state="readonly")
    preset_box.pack(side="left", padx=4)
    preset_name_entry = entry(preset_row, 16, state.active_preset)
    preset_name_entry.pack(side="left", padx=4)

    comp_vars = {}
    comp_row = tk.Frame(tab_hud, bg=BG)
    comp_row.pack(anchor="w", padx=8, pady=2)
    label(comp_row, "组件：").pack(side="left")
    for name, (title, _w, _h) in COMPONENTS.items():
        var = tk.BooleanVar(value=preset["components"][name].get("visible", True))
        comp_vars[name] = var
        tk.Checkbutton(comp_row, text=title, variable=var, bg=BG, fg=FG,
                       selectcolor=PANEL).pack(side="left", padx=3)

    color_row = tk.Frame(tab_hud, bg=BG)
    color_row.pack(anchor="w", padx=8, pady=6)
    label(color_row, "颜色：").pack(side="left")
    color_buttons = {}
    for key, title in (("attack", "进攻"), ("defense", "防守"),
                       ("panel", "面板"), ("text", "文字")):
        def pick(k=key):
            chosen = colorchooser.askcolor(preset["colors"][k], title="选择颜色")[1]
            if chosen:
                preset["colors"][k] = chosen
                color_buttons[k].configure(bg=chosen)
        btn = tk.Button(color_row, text=title, command=pick, width=8,
                        bg=preset["colors"][key], fg="#fff",
                        font=("Microsoft YaHei", 11))
        btn.pack(side="left", padx=3)
        color_buttons[key] = btn

    scale_row = tk.Frame(tab_hud, bg=BG)
    scale_row.pack(anchor="w", padx=8, pady=2)
    label(scale_row, "字号倍率").pack(side="left")
    font_scale_var = tk.DoubleVar(value=float(preset.get("font_scale", 1.0)))
    tk.Spinbox(scale_row, from_=0.6, to=1.8, increment=0.1, width=6,
               textvariable=font_scale_var).pack(side="left", padx=4)
    label(scale_row, "透明度").pack(side="left", padx=(12, 0))
    opacity_var = tk.DoubleVar(value=float(preset.get("opacity", 0.95)))
    tk.Scale(scale_row, from_=0.3, to=1.0, resolution=0.05, orient="horizontal",
             variable=opacity_var, bg=BG, fg=FG, length=140,
             highlightthickness=0).pack(side="left", padx=4)
    collapse_var = tk.BooleanVar(value=bool(preset.get("auto_collapse", True)))
    tk.Checkbutton(scale_row, text="回合中自动收缩", variable=collapse_var,
                   bg=BG, fg=FG, selectcolor=PANEL).pack(side="left", padx=8)

    output_row = tk.Frame(tab_hud, bg=BG)
    output_row.pack(anchor="w", padx=8, pady=4)
    click_var = tk.BooleanVar(value=False)
    tk.Checkbutton(output_row, text="HUD 窗口点击穿透（Windows）", variable=click_var,
                   bg=BG, fg=FG, selectcolor=PANEL,
                   command=lambda: overlay.set_click_through(click_var.get())
                   ).pack(side="left", padx=4)
    http_var = tk.BooleanVar(value=controller.http_enabled)
    http_status = tk.StringVar(value="")

    def on_http_toggle():
        try:
            enabled = controller.set_http(http_var.get())
            controller.persist_config()
            http_status.set(f"OBS 浏览器源：{controller.http_url()}" if enabled else "")
            status_var.set("状态：HTTP 浏览器源已开启" if enabled else "状态：HTTP 浏览器源已关闭")
        except OSError as exc:
            http_var.set(False)
            messagebox.showerror("开启失败", f"端口可能被占用：{exc}")

    tk.Checkbutton(output_row, text="开启 HTTP 浏览器源（可选）", variable=http_var,
                   bg=BG, fg=FG, selectcolor=PANEL,
                   command=on_http_toggle).pack(side="left", padx=8)
    label(output_row, "", textvariable=http_status, fg="#8b978f").pack(side="left", padx=4)
    if controller.http_enabled:
        http_status.set(f"OBS 浏览器源：{controller.http_url()}")

    label(tab_hud, "布局预览（拖拽组件方块调整位置，1920x1080 缩放一半）：",
          fg="#8b978f").pack(anchor="w", padx=12, pady=(8, 2))
    layout = tk.Canvas(tab_hud, width=960, height=420, bg="#16222e",
                       highlightthickness=1, highlightbackground=PANEL)
    layout.pack(padx=12, pady=4)
    LAYOUT_SCALE = 0.5
    layout_items = {}

    def draw_layout():
        layout.delete("all")
        for name, (title, w, h) in COMPONENTS.items():
            comp = preset["components"][name]
            x, y = comp["x"] * LAYOUT_SCALE, comp["y"] * LAYOUT_SCALE
            rect = layout.create_rectangle(
                x, y, x + w * LAYOUT_SCALE, y + h * LAYOUT_SCALE,
                fill="#24384a" if comp_vars[name].get() else "#1a2836",
                outline=ACCENT if name == "matchbar" else "#4a6076", width=2)
            text = layout.create_text(x + 8, y + 12, anchor="w", text=title,
                                      fill=FG, font=("Microsoft YaHei", 11))
            layout_items[rect] = name
            layout_items[text] = name

    drag_state = {"name": None, "dx": 0, "dy": 0}

    def layout_press(event):
        item = layout.find_closest(event.x, event.y)
        if item and item[0] in layout_items:
            name = layout_items[item[0]]
            comp = preset["components"][name]
            drag_state.update(name=name, dx=event.x - comp["x"] * LAYOUT_SCALE,
                              dy=event.y - comp["y"] * LAYOUT_SCALE)

    def layout_drag(event):
        name = drag_state["name"]
        if not name:
            return
        comp = preset["components"][name]
        comp["x"] = max(0, min(1920, int((event.x - drag_state["dx"]) / LAYOUT_SCALE)))
        comp["y"] = max(0, min(1080, int((event.y - drag_state["dy"]) / LAYOUT_SCALE)))
        draw_layout()

    layout.bind("<ButtonPress-1>", layout_press)
    layout.bind("<B1-Motion>", layout_drag)
    draw_layout()

    def collect_preset():
        for name, var in comp_vars.items():
            preset["components"][name]["visible"] = var.get()
        preset["font_scale"] = float(font_scale_var.get())
        preset["opacity"] = float(opacity_var.get())
        preset["auto_collapse"] = bool(collapse_var.get())
        return copy.deepcopy(preset)

    def load_preset_into_ui(name):
        nonlocal preset
        preset = merged_preset(state.presets.get(name, {}))
        preset_var.set(name)
        preset_name_entry.delete(0, "end")
        preset_name_entry.insert(0, name)
        for comp_name, var in comp_vars.items():
            var.set(preset["components"][comp_name].get("visible", True))
        for key, btn in color_buttons.items():
            btn.configure(bg=preset["colors"][key])
        font_scale_var.set(float(preset.get("font_scale", 1.0)))
        opacity_var.set(float(preset.get("opacity", 0.95)))
        collapse_var.set(bool(preset.get("auto_collapse", True)))
        draw_layout()

    def on_apply_preset():
        name = preset_var.get()
        state.apply_preset(name)
        load_preset_into_ui(name)
        status_var.set(f"状态：已切换预设「{name}」")

    def on_save_preset():
        name = preset_name_entry.get().strip()
        if not name:
            messagebox.showinfo("提示", "先填预设名")
            return
        state.save_preset(name, collect_preset())
        preset_box.configure(values=sorted(state.presets.keys()))
        preset_var.set(name)
        draw_layout()
        status_var.set(f"状态：预设「{name}」已保存并应用到 HUD")

    def on_delete_preset():
        name = preset_var.get()
        if len(state.presets) <= 1:
            messagebox.showinfo("提示", "至少保留一个预设")
            return
        state.delete_preset(name)
        preset_box.configure(values=sorted(state.presets.keys()))
        load_preset_into_ui(state.active_preset)
        status_var.set(f"状态：预设「{name}」已删除")

    button(preset_row, "切换", on_apply_preset).pack(side="left", padx=3)
    button(preset_row, "保存预设", on_save_preset, accent=True).pack(side="left", padx=3)
    button(preset_row, "删除", on_delete_preset).pack(side="left", padx=3)
    for var in comp_vars.values():
        var.trace_add("write", lambda *_: draw_layout())

    label(root, "OBS：添加「窗口捕获」选 VA-HUD 窗口，放在游戏画面上方；比分在左侧手动加减。",
          fg="#8b978f").pack(anchor="w", padx=16, pady=(0, 10))

    def refresh():
        snap = controller.snapshot()
        phase_text = {"buy": "购买", "live": "回合进行",
                      "round_end": "回合结束", "timeout": "暂停"}[snap["phase"]]
        score_var.set(f"{snap['team_left']}  {snap['left']} : {snap['right']}  "
                      f"{snap['team_right']}   第{snap['round']}回合 · {phase_text}"
                      + (" · 已暂停" if snap["auto_paused"] else ""))
        selected = tree.selection()
        for item in tree.get_children():
            tree.delete(item)
        for i, p in enumerate(snap["players"]):
            kda = "/".join("-" if p[k] is None else str(p[k])
                           for k in ("kills", "deaths", "assists"))
            tree.insert("", "end", iid=str(i), values=(
                "左" if p["team"] == "left" else "右", p["display"], p["agent"] or "—",
                "—" if p["credits"] is None else p["credits"], kda,
                "—" if p["ult_points"] is None else f"{p['ult_points']}/{p['ult_max']}",
                "是" if p["alive"] else "否", f"{p['confidence']:.2f}"))
        if selected:
            tree.selection_set(selected)
        root.after(1000, refresh)

    refresh()
    root.protocol("WM_DELETE_WINDOW", lambda: (controller.shutdown(), root.destroy()))
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
