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
        "round_history": {"x": 700, "y": 166, "visible": True},
        "banner": {"x": 750, "y": 222, "visible": True},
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

    # ---- 绘制工具 ----
    @staticmethod
    def _shade(hex_color, factor):
        """把 #rrggbb 按 factor 变暗/变亮（factor<1 变暗）。"""
        try:
            r = int(hex_color[1:3], 16); g = int(hex_color[3:5], 16); b = int(hex_color[5:7], 16)
        except (ValueError, IndexError, TypeError):
            return hex_color
        clamp = lambda v: max(0, min(255, int(v * factor)))
        return f"#{clamp(r):02x}{clamp(g):02x}{clamp(b):02x}"

    def _panel(self, x, y, w, h, fill, cut=14, outline=""):
        """无畏契约式切角面板（右上/左下切角）。"""
        c = self.canvas
        pts = [x, y, x + w - cut, y, x + w, y + cut, x + w, y + h,
               x + cut, y + h, x, y + h - cut]
        return c.create_polygon(pts, fill=fill, outline=outline, width=1)

    def _refresh(self):
        if self.visible:
            try:
                self._draw(self.controller.snapshot())
            except Exception:
                pass
        self.win.after(100, self._refresh)

    def _draw(self, snap):
        import time as _time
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
        # 场景切换动画计时
        scene = snap.get("scene", "live")
        if scene != getattr(self, "_last_scene", None):
            self._last_scene = scene
            self._scene_since = _time.time()
        scene_t = min(1.0, (_time.time() - self._scene_since) / 0.45)
        ease = 1 - (1 - scene_t) ** 3
        collapsed = (preset.get("auto_collapse", True) and snap["phase"] == "live"
                     and snap["phase_elapsed"] > snap["live_collapse_delay"])
        # 收缩滑动进度 0=展开 1=收起
        if collapsed:
            slide = min(1.0, (snap["phase_elapsed"] - snap["live_collapse_delay"]) / 0.5)
        else:
            slide = 0.0
        slide = 1 - (1 - slide) ** 3
        if scene != "live":
            self._draw_scene(snap, preset, sx, sy, fs, ease)
            return

        def pos(name):
            comp = comps.get(name, {})
            return comp.get("x", 0) * sx, comp.get("y", 0) * sy

        def visible(name):
            return comps.get(name, {}).get("visible", True)

        def font(size, bold=False):
            return ("Microsoft YaHei", max(9, int(size * fs * sx)),
                    "bold" if bold else "normal")

        panel = colors["panel"]
        panel2 = self._shade(panel, 1.45)
        text = colors["text"]
        muted = "#93a7ba"
        left_color = colors["attack"] if snap["left_side"] == "attack" else colors["defense"]
        right_color = colors["defense"] if snap["left_side"] == "attack" else colors["attack"]
        dy = (1 - ease) * -26 * sy  # 实况场景切入时自上滑入

        # ===== 顶部比分条 =====
        if visible("matchbar"):
            x, y = pos("matchbar")
            y += dy
            bw, bh = 800 * sx, 96 * sy
            cut = 18 * sx
            # 底板 + 两侧队色斜块
            self._panel(x, y, bw, bh, panel, cut)
            c.create_polygon(x, y, x + bw * 0.40, y, x + bw * 0.40 - 22 * sx, y + bh,
                             x + cut, y + bh, x, y + bh - cut,
                             fill=self._shade(left_color, 0.32), outline="")
            c.create_polygon(x + bw * 0.60, y, x + bw - cut, y, x + bw, y + cut,
                             x + bw, y + bh, x + bw * 0.60 + 22 * sx, y + bh,
                             fill=self._shade(right_color, 0.32), outline="")
            # 中央比分块
            cx0, cx1 = x + bw * 0.40, x + bw * 0.60
            c.create_polygon(cx0, y, cx1, y, cx1 + 22 * sx, y + bh, cx0 - 22 * sx, y + bh,
                             fill="#0a141f", outline="")
            c.create_rectangle(x, y + bh - 5 * sy, x + bw / 2, y + bh,
                               fill=left_color, outline="")
            c.create_rectangle(x + bw / 2, y + bh - 5 * sy, x + bw, y + bh,
                               fill=right_color, outline="")
            left_short = snap.get("team_left_short") or snap["team_left"]
            right_short = snap.get("team_right_short") or snap["team_right"]
            c.create_text(x + bw * 0.20, y + bh * 0.40, text=left_short,
                          fill=text, font=font(27, True))
            c.create_text(x + bw * 0.80, y + bh * 0.40, text=right_short,
                          fill=text, font=font(27, True))
            side_l = "进攻 ATTACK" if snap["left_side"] == "attack" else "防守 DEFENSE"
            side_r = "防守 DEFENSE" if snap["left_side"] == "attack" else "进攻 ATTACK"
            c.create_text(x + bw * 0.20, y + bh * 0.74, text=side_l,
                          fill=left_color, font=font(13, True))
            c.create_text(x + bw * 0.80, y + bh * 0.74, text=side_r,
                          fill=right_color, font=font(13, True))
            c.create_text(x + bw * 0.455, y + bh * 0.48, text=str(snap["left"]),
                          fill=left_color, font=font(52, True))
            c.create_text(x + bw * 0.50, y + bh * 0.46, text=":",
                          fill=muted, font=font(36, True))
            c.create_text(x + bw * 0.545, y + bh * 0.48, text=str(snap["right"]),
                          fill=right_color, font=font(52, True))
            # meta 小条
            meta = (f"第 {snap['round']} 回合 · BO{snap['bo']}"
                    + (f" · {snap['map_name']}" if snap["map_name"] else "")
                    + {"buy": " · 购买阶段", "live": " · 回合进行中",
                       "round_end": " · 回合结束", "timeout": " · 战术暂停"}.get(snap["phase"], ""))
            mw = max(300 * sx, len(meta) * 17 * sx)
            mx = x + bw / 2 - mw / 2
            self._panel(mx, y + bh + 8 * sy, mw, 34 * sy, "#0a141f", 10 * sx)
            c.create_text(x + bw / 2, y + bh + 25 * sy, text=meta,
                          fill=muted, font=font(15, True))

        # ===== 两侧选手面板 =====
        for name, team, color, team_name in (
                ("left_panel", "left", left_color,
                 snap.get("team_left_short") or snap["team_left"]),
                ("right_panel", "right", right_color,
                 snap.get("team_right_short") or snap["team_right"])):
            if not visible(name) or slide >= 1.0:
                continue
            x, y = pos(name)
            pw, ph = 348 * sx, 330 * sy
            # 收缩时向屏幕外滑出
            if name == "left_panel":
                x -= slide * (pw + 40 * sx)
            else:
                x += slide * (pw + 40 * sx)
            y += dy
            self._panel(x, y, pw, ph, panel, 16 * sx)
            c.create_rectangle(x, y, x + pw, y + 5 * sy, fill=color, outline="")
            eco = snap["economy"][team]
            c.create_text(x + 16 * sx, y + 26 * sy, anchor="w", text=team_name,
                          fill=color, font=font(19, True))
            c.create_text(x + pw - 16 * sx, y + 26 * sy, anchor="e",
                          text=f"经济 {eco}", fill="#ffd166", font=font(15, True))
            c.create_line(x + 14 * sx, y + 44 * sy, x + pw - 14 * sx, y + 44 * sy,
                          fill=self._shade(panel, 2.0), width=1)
            players = [q for q in snap["players"] if q["team"] == team]
            for i, p in enumerate(players):
                ry = y + (74 + i * 52) * sy
                if i % 2 == 1:
                    c.create_rectangle(x + 6 * sx, ry - 24 * sy, x + pw - 6 * sx,
                                       ry + 24 * sy, fill=panel2, outline="")
                alive = p["alive"]
                fg = text if alive else "#5d6b78"
                # 存活点
                dot = "#3ddc84" if alive else "#46525e"
                r = 5 * sx
                c.create_oval(x + 16 * sx - r, ry - 8 * sy - r,
                              x + 16 * sx + r, ry - 8 * sy + r, fill=dot, outline="")
                c.create_text(x + 32 * sx, ry - 9 * sy, anchor="w", fill=fg,
                              font=font(19, True),
                              text=(p["display"] or p["id"] or f"选手{i + 1}"))
                if not alive:
                    bw2, bh2 = 72 * sx, 26 * sy
                    bx2 = x + pw - 14 * sx - bw2
                    self._panel(bx2, ry - 22 * sy, bw2, bh2, "#2a1218", 7 * sx,
                                outline="#7a2430")
                    c.create_text(bx2 + bw2 / 2, ry - 9 * sy, text="已阵亡",
                                  fill="#ff8a94", font=font(13, True))
                kda = "/".join("-" if p[k] is None else str(p[k])
                               for k in ("kills", "deaths", "assists"))
                credits = "—" if p["credits"] is None else str(p["credits"])
                c.create_text(x + 32 * sx, ry + 15 * sy, anchor="w",
                              fill=muted if alive else fg, font=font(14),
                              text=f"{p['agent'] or '—'}   资金 {credits}")
                c.create_text(x + pw - 16 * sx, ry + 15 * sy, anchor="e",
                              fill=muted if alive else fg, font=font(14, True),
                              text=f"KDA {kda}")
                # 大招点阵（名字行右侧）
                ult_max = max(1, int(p.get("ult_max") or 7))
                ult_pts = p["ult_points"]
                ready = ult_pts is not None and ult_pts >= ult_max
                if not alive:
                    pass  # 阵亡徽标已占右侧，不再画大招点
                elif ready:
                    bw2, bh2 = 86 * sx, 26 * sy
                    bx2 = x + pw - 14 * sx - bw2
                    self._panel(bx2, ry - 22 * sy, bw2, bh2, "#ff4655", 7 * sx)
                    c.create_text(bx2 + bw2 / 2, ry - 9 * sy, text="大招就绪",
                                  fill="#ffffff", font=font(13, True))
                else:
                    pip_r, pip_gap = 4.2 * sx, 13 * sx
                    total_w = pip_gap * (ult_max - 1)
                    px = x + pw - 18 * sx - total_w
                    for j in range(ult_max):
                        filled = ult_pts is not None and j < ult_pts
                        fill = "#ffd166" if filled else "#33465c"
                        cy = ry - 9 * sy
                        c.create_polygon(px + j * pip_gap, cy - pip_r,
                                         px + j * pip_gap + pip_r, cy,
                                         px + j * pip_gap, cy + pip_r,
                                         px + j * pip_gap - pip_r, cy,
                                         fill=fill, outline="")

        # ===== 经济条（比例） =====
        if visible("economy") and slide < 1.0:
            x, y = pos("economy")
            ew, eh = 620 * sx, 56 * sy
            y += slide * 90 * sy
            self._panel(x, y, ew, eh, panel, 12 * sx)
            el, er = snap["economy"]["left"], snap["economy"]["right"]
            total = max(1, el + er)
            bar_x, bar_w = x + 130 * sx, ew - 260 * sx
            lw = bar_w * el / total
            c.create_rectangle(bar_x, y + eh * 0.36, bar_x + lw, y + eh * 0.64,
                               fill=left_color, outline="")
            c.create_rectangle(bar_x + lw, y + eh * 0.36, bar_x + bar_w, y + eh * 0.64,
                               fill=right_color, outline="")
            c.create_text(x + 18 * sx, y + eh / 2, anchor="w", fill="#ffd166",
                          font=font(19, True), text=f"{el}")
            c.create_text(x + ew - 18 * sx, y + eh / 2, anchor="e", fill="#ffd166",
                          font=font(19, True), text=f"{er}")

        # ===== 回合历史菱形 =====
        if visible("round_history"):
            x, y = pos("round_history")
            y += dy
            hist = snap["round_history"][-24:]
            if hist:
                hw = (len(hist) * 26 + 70) * sx
                self._panel(x, y - 8 * sy, hw, 40 * sy, "#0a141f", 10 * sx)
                c.create_text(x + 14 * sx, y + 12 * sy, anchor="w", text="回合",
                              fill=muted, font=font(13, True))
                for i, winner in enumerate(hist):
                    cx = x + (62 + i * 26) * sx
                    cy = y + 12 * sy
                    color = left_color if winner == "L" else right_color
                    # 半场分隔（第12回合后）
                    if i == 12:
                        c.create_line(cx - 13 * sx, y - 2 * sy, cx - 13 * sx, y + 26 * sy,
                                      fill="#46586c", width=2)
                    r = 8 * sx
                    last = i == len(hist) - 1
                    c.create_polygon(cx, cy - r, cx + r, cy, cx, cy + r, cx - r, cy,
                                     fill=color, outline="#ece8e1" if last else "",
                                     width=2 if last else 1)

        # ===== 阶段横幅 =====
        if visible("banner") and slide < 1.0:
            text_b = {"buy": f"购买阶段 {max(0, int(snap['buy_seconds'] - snap['phase_elapsed']))}s",
                      "timeout": "战术暂停", "round_end": "回合结束"}.get(snap["phase"], "")
            if text_b:
                x, y = pos("banner")
                bw, bh = 420 * sx, 62 * sy
                accent = "#ffd166" if snap["phase"] == "buy" else "#ff4655"
                self._panel(x, y, bw, bh, "#0a141f", 14 * sx)
                c.create_rectangle(x, y, x + 6 * sx, y + bh, fill=accent, outline="")
                c.create_rectangle(x + bw - 6 * sx, y, x + bw, y + bh,
                                   fill=accent, outline="")
                c.create_text(x + bw / 2, y + bh / 2, text=text_b,
                              fill=text, font=font(25, True))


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

    def _draw_scene(self, snap, preset, sx, sy, fs, ease=1.0):
        """导播台全屏场景：待机/地图开场/对阵介绍/暂停/赛后结算。"""
        c = self.canvas
        w, h = self.win.winfo_width(), self.win.winfo_height()
        colors = preset["colors"]
        scene = snap.get("scene", "standby")
        panel = colors["panel"]
        text = colors["text"]
        muted = "#93a7ba"
        red, teal, gold = "#ff4655", "#00c4b3", "#ffd166"
        left_color = colors["attack"] if snap["left_side"] == "attack" else colors["defense"]
        right_color = colors["defense"] if snap["left_side"] == "attack" else colors["attack"]
        dy = (1 - ease) * 34 * sy  # 内容淡入上浮（几何近似）

        def font(size, bold=False):
            return ("Microsoft YaHei", max(10, int(size * fs * sx)),
                    "bold" if bold else "normal")

        # 背景：深蓝黑 + 横向色带 + 角落斜纹
        c.create_rectangle(0, 0, w, h, fill=self._shade(panel, 0.72), outline="")
        c.create_rectangle(0, h * 0.30, w, h * 0.72, fill=panel, outline="")
        for i in range(7):
            ox = w - (i * 46 + 30) * sx
            c.create_polygon(ox, 0, ox + 20 * sx, 0, ox - 90 * sx, 190 * sy,
                             ox - 110 * sx, 190 * sy,
                             fill=self._shade(red, 0.55) if i % 2 == 0 else self._shade(panel, 1.8),
                             outline="")
            ox2 = (i * 46 + 30) * sx
            c.create_polygon(ox2, h, ox2 + 20 * sx, h, ox2 + 110 * sx, h - 190 * sy,
                             ox2 + 90 * sx, h - 190 * sy,
                             fill=self._shade(teal, 0.5) if i % 2 == 0 else self._shade(panel, 1.8),
                             outline="")
        c.create_rectangle(0, h * 0.865, w, h * 0.865 + 5 * sy, fill=red, outline="")
        c.create_text(w / 2, h * 0.915, text="V A - H U D · 无畏契约自办赛",
                      fill=muted, font=font(17, True))

        left_name = snap["team_left_short"] or snap["team_left"]
        right_name = snap["team_right_short"] or snap["team_right"]
        countdown = snap.get("countdown_remaining")
        countdown_text = ("" if countdown is None else
                          f"{countdown // 60:02d}:{countdown % 60:02d}")

        def kicker(y, txt, color=red):
            half = (len(txt) * 12 + 26) * sx
            c.create_rectangle(w / 2 - half - 96 * sx, y - 2 * sy, w / 2 - half, y + 2 * sy,
                               fill=color, outline="")
            c.create_rectangle(w / 2 + half, y - 2 * sy, w / 2 + half + 96 * sx, y + 2 * sy,
                               fill=color, outline="")
            c.create_text(w / 2, y, text=txt, fill=color, font=font(19, True))

        def team_block(cx, name, full, logo_path, color, y, name_size=58):
            # 队徽位：切角框 + 图片或首字
            bw, bh = 230 * sx, 230 * sy
            self._panel(cx - bw / 2, y - bh / 2, bw, bh, "#0a141f", 26 * sx,
                        outline=self._shade(color, 0.9))
            c.create_rectangle(cx - bw / 2, y + bh / 2 - 7 * sy, cx + bw / 2, y + bh / 2,
                               fill=color, outline="")
            logo = self._logo(logo_path, 190 * sx, 190 * sy)
            if logo is not None:
                c.create_image(cx, y - 8 * sy, image=logo)
            else:
                c.create_text(cx, y - 8 * sy, text=(name or "?")[:2],
                              fill=color, font=font(64, True))
            c.create_text(cx, y + bh / 2 + 52 * sy, text=name,
                          fill=text, font=font(name_size, True))
            if full and full != name:
                c.create_text(cx, y + bh / 2 + 52 * sy + name_size * 0.95 * sy,
                              text=full, fill=muted, font=font(22))

        def vs_badge(y):
            r = 52 * sx
            c.create_polygon(w / 2, y - r, w / 2 + r, y, w / 2, y + r, w / 2 - r, y,
                             fill=red, outline="")
            c.create_text(w / 2, y, text="VS", fill="#ffffff", font=font(34, True))

        def teams_row(y, name_size=58):
            team_block(w * 0.27, left_name, snap["team_left"],
                       snap["team_left_logo"], left_color, y, name_size)
            team_block(w * 0.73, right_name, snap["team_right"],
                       snap["team_right_logo"], right_color, y, name_size)
            vs_badge(y)

        if scene == "standby":
            kicker(h * 0.14 + dy, "S T A N D B Y")
            c.create_text(w / 2, h * 0.215 + dy, text="比赛即将开始",
                          fill=text, font=font(64, True))
            if countdown_text:
                c.create_text(w / 2, h * 0.33 + dy, text=countdown_text,
                              fill=red, font=font(88, True))
            teams_row(h * 0.60 + dy, 46)
        elif scene == "map_intro":
            kicker(h * 0.16 + dy, "本 场 地 图 · M A P", teal)
            c.create_text(w / 2, h * 0.30 + dy, text=snap["map_name"] or "待定",
                          fill=text, font=font(104, True))
            c.create_text(w / 2, h * 0.415 + dy,
                          text=f"BO{snap['bo']} · 第 {snap['round']} 回合",
                          fill=muted, font=font(26, True))
            teams_row(h * 0.615 + dy, 42)
        elif scene == "matchup":
            kicker(h * 0.10 + dy, f"B O {snap['bo']} · 对 阵 介 绍")
            teams_row(h * 0.30 + dy, 48)
            for team, cx, color in (("left", w * 0.27, left_color),
                                    ("right", w * 0.73, right_color)):
                players = [p for p in snap["players"] if p["team"] == team]
                card_w, row_h = 460 * sx, 56 * sy
                top = h * 0.565 + dy
                self._panel(cx - card_w / 2, top - 10 * sy, card_w,
                            row_h * 5 + 20 * sy, "#0a141f", 16 * sx)
                for i, p in enumerate(players):
                    ry = top + row_h * i + row_h / 2
                    if i % 2 == 1:
                        c.create_rectangle(cx - card_w / 2 + 6 * sx, ry - row_h / 2 + 3 * sy,
                                           cx + card_w / 2 - 6 * sx, ry + row_h / 2 - 3 * sy,
                                           fill=self._shade(panel, 1.5), outline="")
                    c.create_rectangle(cx - card_w / 2 + 14 * sx, ry - 14 * sy,
                                       cx - card_w / 2 + 19 * sx, ry + 14 * sy,
                                       fill=color, outline="")
                    c.create_text(cx - card_w / 2 + 36 * sx, ry, anchor="w",
                                  text=p["display"] or p["id"] or f"选手{i + 1}",
                                  fill=text, font=font(26, True))
                    c.create_text(cx + card_w / 2 - 24 * sx, ry, anchor="e",
                                  text=p["agent"] or "—", fill=color, font=font(24, True))
        elif scene == "pause":
            kicker(h * 0.20 + dy, "P A U S E", gold)
            c.create_text(w / 2, h * 0.32 + dy, text="战术暂停",
                          fill=text, font=font(88, True))
            # 比分牌
            bw, bh = 760 * sx, 150 * sy
            bx, by = w / 2 - bw / 2, h * 0.44 + dy
            self._panel(bx, by, bw, bh, "#0a141f", 20 * sx)
            c.create_rectangle(bx, by + bh - 6 * sy, bx + bw / 2, by + bh,
                               fill=left_color, outline="")
            c.create_rectangle(bx + bw / 2, by + bh - 6 * sy, bx + bw, by + bh,
                               fill=right_color, outline="")
            c.create_text(bx + bw * 0.22, by + bh / 2, text=left_name,
                          fill=text, font=font(40, True))
            c.create_text(bx + bw * 0.78, by + bh / 2, text=right_name,
                          fill=text, font=font(40, True))
            c.create_text(w / 2, by + bh / 2,
                          text=f"{snap['left']} : {snap['right']}",
                          fill=gold, font=font(64, True))
            if countdown_text:
                c.create_text(w / 2, h * 0.68 + dy, text=countdown_text,
                              fill=red, font=font(64, True))
            c.create_text(w / 2, h * 0.775 + dy, text="请稍候，比赛马上继续",
                          fill=muted, font=font(24))
        elif scene == "result":
            winner_left = snap["left"] > snap["right"]
            winner = (snap["team_left"] if winner_left else
                      snap["team_right"] if snap["right"] > snap["left"] else "平局")
            kicker(h * 0.09 + dy, "赛 后 结 算 · R E S U L T", gold)
            c.create_text(w / 2, h * 0.175 + dy,
                          text=f"{left_name}  {snap['left']} : {snap['right']}  {right_name}",
                          fill=text, font=font(66, True))
            c.create_text(w / 2, h * 0.265 + dy, text=f"★ 胜方：{winner} ★",
                          fill=gold, font=font(40, True))
            for team, cx, color in (("left", w * 0.27, left_color),
                                    ("right", w * 0.73, right_color)):
                players = [p for p in snap["players"] if p["team"] == team]
                card_w, row_h = 520 * sx, 58 * sy
                top = h * 0.36 + dy
                is_winner = (team == "left") == winner_left and snap["left"] != snap["right"]
                self._panel(cx - card_w / 2, top - 14 * sy, card_w,
                            row_h * 5 + 28 * sy, "#0a141f", 16 * sx,
                            outline=gold if is_winner else "")
                for i, p in enumerate(players):
                    ry = top + row_h * i + row_h / 2
                    if i % 2 == 1:
                        c.create_rectangle(cx - card_w / 2 + 6 * sx, ry - row_h / 2 + 3 * sy,
                                           cx + card_w / 2 - 6 * sx, ry + row_h / 2 - 3 * sy,
                                           fill=self._shade(panel, 1.5), outline="")
                    kda = "/".join("-" if p[k] is None else str(p[k])
                                   for k in ("kills", "deaths", "assists"))
                    c.create_text(cx - card_w / 2 + 28 * sx, ry, anchor="w",
                                  text=p["display"] or p["id"] or f"选手{i + 1}",
                                  fill=text, font=font(25, True))
                    c.create_text(cx - 6 * sx, ry, anchor="e",
                                  text=p["agent"] or "—", fill=color, font=font(22, True))
                    c.create_text(cx + card_w / 2 - 28 * sx, ry, anchor="e",
                                  text=f"KDA {kda}", fill=muted, font=font(23, True))


# ---------------- 桌面程序界面 ----------------

def main():
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    demo = "--demo" in sys.argv
    controller = HudController(demo=demo)
    state = controller.state
    # 深蓝黑电竞配色：瓦红主色 + 青色点缀 + 金色经济
    ROOT_BG = "#070e16"
    BG, FG, PANEL, ACCENT = "#0c1622", "#ece8e1", "#1a2c40", "#ff4655"
    CARD, BORDER, MUTED, TEAL, GOLD = "#101e2e", "#243a52", "#93a7ba", "#00c4b3", "#ffd166"
    FONT = "Microsoft YaHei"

    root = tk.Tk()
    root.title("VA-HUD 无畏契约自办赛 HUD" + ("（演示模式）" if demo else ""))
    root.geometry("1240x880")
    root.minsize(1080, 760)
    root.configure(bg=ROOT_BG)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=ROOT_BG, borderwidth=0, tabmargins=(10, 6, 10, 0),
                    bordercolor=BORDER, lightcolor=ROOT_BG, darkcolor=ROOT_BG)
    style.configure("Vertical.TScrollbar", background=PANEL, troughcolor="#0a141f",
                    bordercolor=BORDER, arrowcolor=MUTED, relief="flat")
    style.configure("TNotebook.Tab", font=(FONT, 12, "bold"), padding=(22, 9),
                    background="#0a141f", foreground=MUTED, borderwidth=0)
    style.map("TNotebook.Tab",
              background=[("selected", BG), ("active", PANEL)],
              foreground=[("selected", "#ffffff"), ("active", FG)])
    style.configure("TFrame", background=BG)
    style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=FG,
                    rowheight=34, font=(FONT, 12), borderwidth=0)
    style.configure("Treeview.Heading", background="#0a141f", foreground=MUTED,
                    font=(FONT, 11, "bold"), padding=(4, 8), relief="flat")
    style.map("Treeview", background=[("selected", ACCENT)],
              foreground=[("selected", "#ffffff")])
    style.map("Treeview.Heading", background=[("active", PANEL)])
    style.configure("TCombobox", fieldbackground="#0d1826", background=PANEL,
                    foreground=FG, arrowcolor=MUTED, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", "#0d1826")],
              foreground=[("readonly", FG)])

    overlay = HudOverlay(root, controller)

    def label(parent, text, **kw):
        if "bg" not in kw:
            try:
                kw["bg"] = parent.cget("bg")
            except tk.TclError:
                kw["bg"] = BG
        kw.setdefault("fg", FG)
        kw.setdefault("font", (FONT, 12))
        return tk.Label(parent, text=text, **kw)

    BTN_STYLES = {
        "primary": (ACCENT, "#ffffff", "#ff5f6d"),
        "default": (PANEL, FG, "#243a52"),
        "teal": ("#0b3d3a", "#7ef0e2", "#0f524d"),
        "danger": ("#3a1620", "#ff9aa4", "#4d1d2a"),
        "ghost": (CARD, MUTED, PANEL),
    }

    def button(parent, text, cmd, accent=False, kind=None, **kw):
        kind = kind or ("primary" if accent else "default")
        bg, fg, hover = BTN_STYLES[kind]
        kw.setdefault("font", (FONT, 12, "bold") if kind == "primary" else (FONT, 12))
        kw.setdefault("padx", 14)
        kw.setdefault("pady", 7)
        btn = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                        activebackground=hover, activeforeground="#ffffff",
                        relief="flat", borderwidth=0, cursor="hand2",
                        highlightthickness=1, highlightbackground=BORDER,
                        highlightcolor=BORDER, **kw)
        btn._base_bg, btn._hover_bg = bg, hover
        btn.bind("<Enter>", lambda e: btn.configure(bg=btn._hover_bg))
        btn.bind("<Leave>", lambda e: btn.configure(bg=btn._base_bg))
        return btn

    def entry(parent, width=12, value=""):
        e = tk.Entry(parent, width=width, font=(FONT, 12), bg="#0d1826", fg=FG,
                     insertbackground=FG, relief="flat", borderwidth=0,
                     highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=TEAL)
        e.insert(0, str(value))
        return e

    def check(parent, text, var, cmd=None):
        return tk.Checkbutton(parent, text=text, variable=var, command=cmd,
                              bg=CARD, fg=FG, selectcolor=PANEL,
                              activebackground=CARD, activeforeground="#ffffff",
                              font=(FONT, 12), cursor="hand2", borderwidth=0,
                              highlightthickness=0)

    def card(parent, title=None, pady=6):
        """卡片式分区：带边框深色卡 + 红色小标题，返回内层容器。"""
        outer = tk.Frame(parent, bg=CARD, highlightthickness=1,
                         highlightbackground=BORDER)
        outer.pack(fill="x", padx=12, pady=pady)
        if title:
            head = tk.Frame(outer, bg=CARD)
            head.pack(fill="x", padx=14, pady=(10, 2))
            tk.Frame(head, bg=ACCENT, width=4, height=16).pack(side="left", padx=(0, 8))
            tk.Label(head, text=title, bg=CARD, fg="#ffffff",
                     font=(FONT, 13, "bold")).pack(side="left")
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill="x", padx=8, pady=(4, 10))
        return inner

    status_var = tk.StringVar(value="状态：未开始识别。闲置电脑观战按住 TAB 后点「开始识别」。")
    header = tk.Frame(root, bg=ROOT_BG)
    header.pack(fill="x", padx=16, pady=(14, 2))
    tk.Frame(header, bg=ACCENT, width=6, height=44).pack(side="left", padx=(0, 12))
    title_box = tk.Frame(header, bg=ROOT_BG)
    title_box.pack(side="left")
    tk.Label(title_box, text="VA-HUD", bg=ROOT_BG, fg="#ffffff",
             font=(FONT, 24, "bold")).pack(anchor="w")
    tk.Label(title_box, text="无畏契约自办赛导播台 · TAB 记分板识别（只读画面，不读内存、不自动按键）",
             bg=ROOT_BG, fg=MUTED, font=(FONT, 11)).pack(anchor="w")
    tk.Label(header, text="VALORANT\nDIRECTOR", bg=ROOT_BG, fg=BORDER,
             font=(FONT, 13, "bold"), justify="right").pack(side="right")
    status_bar = tk.Frame(root, bg="#0a141f", highlightthickness=1,
                          highlightbackground=BORDER)
    status_bar.pack(fill="x", padx=16, pady=(8, 4))
    tk.Label(status_bar, text="●", bg="#0a141f", fg=TEAL,
             font=(FONT, 12)).pack(side="left", padx=(12, 2), pady=6)
    tk.Label(status_bar, textvariable=status_var, bg="#0a141f", fg="#c8d6e2",
             font=(FONT, 12)).pack(side="left", pady=6)

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=8, pady=6)
    tab_main = ttk.Frame(notebook)
    tab_roster = ttk.Frame(notebook)
    tab_hud = ttk.Frame(notebook)
    notebook.add(tab_main, text="识别与控制")
    notebook.add(tab_roster, text="队名与名单")
    notebook.add(tab_hud, text="HUD 设置")

    def scrollable(tab):
        """把页签内容放进可滚动容器，窗口不够高时滚轮/滚动条查看。"""
        canvas = tk.Canvas(tab, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner.bind("<Configure>",
                   lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure(win_id, width=e.width))

        def on_wheel(event):
            if canvas.winfo_height() >= inner.winfo_reqheight():
                return
            delta = -1 if (event.delta > 0 or event.num == 4) else 1
            canvas.yview_scroll(delta, "units")
        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", on_wheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        canvas.bind("<Button-4>", on_wheel)
        canvas.bind("<Button-5>", on_wheel)
        return inner

    tab_main = scrollable(tab_main)
    tab_roster = scrollable(tab_roster)
    tab_hud = scrollable(tab_hud)

    # ===== 识别与控制 =====
    btn_row = card(tab_main, "识别控制", pady=(10, 6))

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

    for text, cmd, kind in (("▶ 开始识别", on_start, "primary"), ("⏸ 暂停/恢复", on_pause, "default"),
                            ("⏹ 停止", on_stop, "danger"), ("🖥 显示/隐藏 HUD 窗口", on_overlay, "teal")):
        button(btn_row, text, cmd, kind=kind, font=(FONT, 13, "bold"),
               padx=20, pady=10).pack(side="left", padx=5)

    # 导播台场景卡片：点选预览，Enter 播出，Esc 回待机（数字键 1-6 选场景）
    SCENE_LABELS = (("standby", "1 待机"), ("map_intro", "2 地图开场"),
                    ("matchup", "3 对阵介绍"), ("live", "4 游戏实况"),
                    ("pause", "5 暂停"), ("result", "6 赛后结算"))
    scene_row = card(tab_main, "导播台场景（数字键选预览 · Enter 播出 · Esc 回待机）")
    scene_buttons = {}

    def refresh_scene_buttons():
        snap = controller.snapshot()
        for scene, btn in scene_buttons.items():
            if scene == snap["scene"]:
                bg, fg, border = ACCENT, "#ffffff", "#ff8a94"
            elif scene == snap["preview_scene"]:
                bg, fg, border = "#0b3d3a", "#7ef0e2", TEAL
            else:
                bg, fg, border = PANEL, FG, BORDER
            btn.configure(bg=bg, fg=fg, highlightbackground=border,
                          highlightcolor=border, highlightthickness=2)
            btn._base_bg = bg
            btn._hover_bg = bg if scene in (snap["scene"], snap["preview_scene"]) else "#243a52"

    def on_preview(scene):
        state.set_preview_scene(scene)
        refresh_scene_buttons()
        status_var.set(f"状态：预览场景「{dict(SCENE_LABELS)[scene]}」，Enter 播出")

    def on_go_live():
        snap = state.go_live()
        refresh_scene_buttons()
        status_var.set(f"状态：已播出场景「{dict(SCENE_LABELS)[snap['scene']]}」")

    scene_icons = {"standby": "◷", "map_intro": "🗺", "matchup": "⚔",
                   "live": "▶", "pause": "⏸", "result": "🏆"}
    for scene, text in SCENE_LABELS:
        num, name = text.split(" ", 1)
        btn = button(scene_row, f"{scene_icons[scene]} {name}\n按键 {num}",
                     lambda sc=scene: on_preview(sc), width=13, height=2,
                     font=(FONT, 13, "bold"), pady=8)
        btn.pack(side="left", padx=5, expand=True, fill="x")
        scene_buttons[scene] = btn
    button(scene_row, "▶ 播出\nEnter", on_go_live, kind="primary", width=13, height=2,
           font=(FONT, 14, "bold"), pady=8).pack(side="left", padx=5, expand=True, fill="x")
    label(tab_main, "红色 = 正在播出　·　青色 = 预览选中（按 Enter 播出）",
          fg=MUTED, font=(FONT, 11)).pack(anchor="w", padx=26, pady=(0, 2))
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
    link_row = card(tab_main, "分机模式（发送端 / 导播机）")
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

    check(link_row, "导播机接收端", receiver_var, on_receiver_toggle).pack(side="left", padx=4)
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

    button(link_row, "启动发送端", on_sender_start, kind="teal").pack(side="left", padx=3)
    button(link_row, "停止发送", on_sender_stop, kind="danger").pack(side="left", padx=3)

    score_card = card(tab_main, "比分与阶段")
    score_var = tk.StringVar(value="")
    label(score_card, "", textvariable=score_var, fg="#ffffff",
          font=(FONT, 19, "bold")).pack(anchor="w", padx=8, pady=(2, 6))

    score_row = tk.Frame(score_card, bg=CARD)
    score_row.pack(anchor="w", padx=4, pady=2)
    label(score_row, "比分（手动）：").pack(side="left")
    for text, action, kind in (("左队 +1", "left_plus", "primary"), ("左队 -1", "left_minus", "default"),
                               ("右队 +1", "right_plus", "teal"), ("右队 -1", "right_minus", "default"),
                               ("重置", "reset", "danger"), ("攻防互换", "swap_side", "default"),
                               ("撤销回合", "history_undo", "ghost")):
        button(score_row, text, lambda a=action: state.manual(a), kind=kind).pack(side="left", padx=3)
    label(score_row, " BO").pack(side="left")
    bo_var = tk.StringVar(value=str(state.bo))
    ttk.Combobox(score_row, textvariable=bo_var, values=["1", "3", "5"], width=4,
                 state="readonly").pack(side="left", padx=3)
    button(score_row, "确定", lambda: (state.manual("set_bo", {"bo": int(bo_var.get())}),
                                      controller.persist_config())).pack(side="left", padx=3)

    phase_row = tk.Frame(score_card, bg=CARD)
    phase_row.pack(anchor="w", padx=4, pady=(6, 2))
    label(phase_row, "阶段：").pack(side="left")
    for phase, text in (("buy", "购买"), ("live", "回合进行"),
                        ("round_end", "回合结束"), ("timeout", "暂停")):
        button(phase_row, text, lambda p=phase: state.set_phase(p)).pack(side="left", padx=3)
    phase_auto_var = tk.BooleanVar(value=state.phase_auto)
    check(phase_row, "阶段自动切换", phase_auto_var,
          lambda: state.set_phase(state.phase, phase_auto_var.get())).pack(side="left", padx=8)

    table_card = card(tab_main, "10 人识别预览（点选一行可在下方修正）")
    columns = ("team", "display", "agent", "credits", "kda", "ult", "alive", "conf")
    tree = ttk.Treeview(table_card, columns=columns, show="headings", height=10)
    tree.tag_configure("left_even", background="#132435")
    tree.tag_configure("left_odd", background="#0f1e2e")
    tree.tag_configure("right_even", background="#122b2a")
    tree.tag_configure("right_odd", background="#0e2226")
    tree.tag_configure("dead", foreground="#66788a")
    for col, title, width in (("team", "队", 50), ("display", "选手", 160),
                              ("agent", "英雄", 90), ("credits", "资金", 80),
                              ("kda", "K/D/A", 110), ("ult", "大招", 80),
                              ("alive", "存活", 60), ("conf", "置信度", 80)):
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="center")
    tree.pack(fill="x", padx=8, pady=4)

    fix = tk.Frame(table_card, bg=CARD)
    fix.pack(anchor="w", padx=4, pady=(6, 2))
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
    check(fix, "存活", fix_alive).pack(side="left", padx=4)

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

    calib = card(tab_main, "记分板区域校准")
    label(calib, "1920×1080 基准坐标：", fg=MUTED).pack(side="left", padx=(6, 2))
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
          fg=MUTED).pack(anchor="w", padx=16, pady=(12, 2))
    match_card = card(tab_roster, "对阵信息", pady=(8, 6))
    name_row = tk.Frame(match_card, bg=CARD)
    name_row.pack(anchor="w", padx=4, pady=3)
    label(name_row, "左队队名").pack(side="left")
    team_left_entry = entry(name_row, 16, state.team_left); team_left_entry.pack(side="left", padx=4)
    label(name_row, "右队队名").pack(side="left", padx=(12, 0))
    team_right_entry = entry(name_row, 16, state.team_right); team_right_entry.pack(side="left", padx=4)

    info_row = tk.Frame(match_card, bg=CARD)
    info_row.pack(anchor="w", padx=4, pady=3)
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
        row = tk.Frame(match_card, bg=CARD)
        row.pack(anchor="w", padx=4, pady=3)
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
    roster_cards = {}
    for team, title in (("left", "左队选手"), ("right", "右队选手")):
        roster_cards[team] = card(tab_roster, title)
        head = tk.Frame(roster_cards[team], bg=CARD)
        head.pack(anchor="w", padx=8)
        for text, width in (("游戏ID", 22), ("展示名", 22), ("默认英雄", 14)):
            label(head, text, fg=MUTED, font=(FONT, 11, "bold")).pack(side="left", padx=2)
            tk.Frame(head, bg=CARD, width=width * 4).pack(side="left")
        entries = roster_cfg.get(team) or []
        for slot in range(5):
            row = tk.Frame(roster_cards[team], bg=CARD)
            row.pack(anchor="w", padx=8, pady=2)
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

    button(tab_roster, "💾 保存队名与名单", on_save_roster, kind="primary",
           font=(FONT, 13, "bold"), padx=22, pady=10).pack(anchor="w", padx=16, pady=12)

    # ===== HUD 设置 =====
    preset = merged_preset(state.presets.get(state.active_preset, {}))
    hud_card = card(tab_hud, "预设与组件", pady=(10, 6))
    preset_row = tk.Frame(hud_card, bg=CARD)
    preset_row.pack(anchor="w", padx=4, pady=3)
    label(preset_row, "预设：").pack(side="left")
    preset_var = tk.StringVar(value=state.active_preset)
    preset_box = ttk.Combobox(preset_row, textvariable=preset_var, width=18,
                              values=sorted(state.presets.keys()), state="readonly")
    preset_box.pack(side="left", padx=4)
    preset_name_entry = entry(preset_row, 16, state.active_preset)
    preset_name_entry.pack(side="left", padx=4)

    comp_vars = {}
    comp_row = tk.Frame(hud_card, bg=CARD)
    comp_row.pack(anchor="w", padx=4, pady=3)
    label(comp_row, "组件：").pack(side="left")
    for name, (title, _w, _h) in COMPONENTS.items():
        var = tk.BooleanVar(value=preset["components"][name].get("visible", True))
        comp_vars[name] = var
        check(comp_row, title, var).pack(side="left", padx=3)

    color_row = tk.Frame(hud_card, bg=CARD)
    color_row.pack(anchor="w", padx=4, pady=3)
    label(color_row, "颜色：").pack(side="left")
    color_buttons = {}
    for key, title in (("attack", "进攻"), ("defense", "防守"),
                       ("panel", "面板"), ("text", "文字")):
        def pick(k=key):
            chosen = colorchooser.askcolor(preset["colors"][k], title="选择颜色")[1]
            if chosen:
                preset["colors"][k] = chosen
                color_buttons[k].configure(bg=chosen)
        btn = tk.Button(color_row, text=title, command=pick, width=9, cursor="hand2",
                        bg=preset["colors"][key],
                        fg="#0f1923" if key == "text" else "#ffffff",
                        relief="flat", borderwidth=0,
                        highlightthickness=1, highlightbackground=BORDER, pady=5,
                        font=(FONT, 11, "bold"))
        btn.pack(side="left", padx=3)
        color_buttons[key] = btn

    scale_row = tk.Frame(hud_card, bg=CARD)
    scale_row.pack(anchor="w", padx=4, pady=3)
    label(scale_row, "字号倍率").pack(side="left")
    font_scale_var = tk.DoubleVar(value=float(preset.get("font_scale", 1.0)))
    tk.Spinbox(scale_row, from_=0.6, to=1.8, increment=0.1, width=6,
               textvariable=font_scale_var, bg="#0d1826", fg=FG, relief="flat",
               borderwidth=0, highlightthickness=1, highlightbackground=BORDER,
               buttonbackground=PANEL, font=(FONT, 12)).pack(side="left", padx=4)
    label(scale_row, "透明度").pack(side="left", padx=(12, 0))
    opacity_var = tk.DoubleVar(value=float(preset.get("opacity", 0.95)))
    tk.Scale(scale_row, from_=0.3, to=1.0, resolution=0.05, orient="horizontal",
             variable=opacity_var, bg=CARD, fg=MUTED, length=220, sliderlength=26, troughcolor="#0d1826",
             activebackground=ACCENT, highlightthickness=0).pack(side="left", padx=4)
    collapse_var = tk.BooleanVar(value=bool(preset.get("auto_collapse", True)))
    check(scale_row, "回合中自动收缩", collapse_var).pack(side="left", padx=8)

    output_row = tk.Frame(hud_card, bg=CARD)
    output_row.pack(anchor="w", padx=4, pady=3)
    click_var = tk.BooleanVar(value=False)
    check(output_row, "HUD 窗口点击穿透（Windows）", click_var,
          lambda: overlay.set_click_through(click_var.get())).pack(side="left", padx=4)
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

    check(output_row, "开启 HTTP 浏览器源（可选）", http_var,
          on_http_toggle).pack(side="left", padx=8)
    label(output_row, "", textvariable=http_status, fg=MUTED).pack(side="left", padx=4)
    if controller.http_enabled:
        http_status.set(f"OBS 浏览器源：{controller.http_url()}")

    layout_card = card(tab_hud, "布局预览（拖拽组件方块调整位置 · 1920×1080 缩放一半）")
    layout = tk.Canvas(layout_card, width=960, height=540, bg="#0a141f",
                       highlightthickness=1, highlightbackground=BORDER)
    layout.pack(padx=8, pady=4)
    LAYOUT_SCALE = 0.5
    layout_items = {}

    def draw_layout():
        layout.delete("all")
        for gx in range(0, 961, 120):  # 网格
            layout.create_line(gx, 0, gx, 540, fill="#132435")
        for gy in range(0, 541, 108):
            layout.create_line(0, gy, 960, gy, fill="#132435")
        layout.create_text(480, 270, text="1920 × 1080", fill="#1d3249",
                           font=(FONT, 30, "bold"))
        comp_colors = {"matchbar": ACCENT, "left_panel": "#ff8a94",
                       "right_panel": TEAL, "economy": GOLD,
                       "round_history": "#7ef0e2", "banner": "#ffb3ba"}
        for name, (title, w, h) in COMPONENTS.items():
            comp = preset["components"][name]
            x, y = comp["x"] * LAYOUT_SCALE, comp["y"] * LAYOUT_SCALE
            bw, bh = w * LAYOUT_SCALE, h * LAYOUT_SCALE
            on = comp_vars[name].get()
            cut = 10
            rect = layout.create_polygon(
                x, y, x + bw - cut, y, x + bw, y + cut, x + bw, y + bh,
                x + cut, y + bh, x, y + bh - cut,
                fill="#1d3249" if on else "#101c29",
                outline=comp_colors.get(name, BORDER) if on else BORDER,
                width=2 if on else 1)
            bar = layout.create_rectangle(x, y, x + bw, y + 4,
                                          fill=comp_colors.get(name, BORDER) if on else BORDER,
                                          outline="")
            text = layout.create_text(x + 10, y + 18, anchor="w", text=title,
                                      fill="#ffffff" if on else MUTED,
                                      font=(FONT, 12, "bold"))
            for item in (rect, bar, text):
                layout_items[item] = name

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
    button(preset_row, "删除", on_delete_preset, kind="danger").pack(side="left", padx=3)
    for var in comp_vars.values():
        var.trace_add("write", lambda *_: draw_layout())

    label(root, "OBS：添加「窗口捕获」选 VA-HUD 窗口，放在游戏画面上方；比分手动加减，识别不准可在表格里修正。",
          bg=ROOT_BG, fg=MUTED, font=(FONT, 11)).pack(anchor="w", padx=18, pady=(2, 10))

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
            tag = f"{p['team']}_{'even' if i % 2 == 0 else 'odd'}"
            tags = (tag, "dead") if not p["alive"] else (tag,)
            tree.insert("", "end", iid=str(i), tags=tags, values=(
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
