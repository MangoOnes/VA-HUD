"""无畏契约 HUD v2 可视化主程序（tkinter，Windows 可运行）。

点击选择方案：
  方案A「顶部比分条识别」——截顶部比分区域自动读比分；
  方案B「TAB 记分板全量识别」——闲置电脑观战按住 TAB（人工/物理按住，
  程序只读画面、不自动按键），识别 10 名选手 ID/英雄/资金/KDA/大招/存活。
界面含开始/暂停、状态指示、识别结果预览表、手动修正、打开编辑器/控制页。

GUI 与核心逻辑分离：HudController 不依赖 tkinter，无显示器环境可导入与测试；
只有 main() 里才创建窗口。
"""
import os
import sys
import threading
import webbrowser

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from main import (ScoreState, capture_loop, capture_loop_scoreboard,  # noqa: E402
                  load_config, phase_tick_loop, start_server)
from recognizer import ScoreRecognizer  # noqa: E402


class HudController:
    """核心逻辑：管理状态、HTTP 服务与识别线程（无 GUI 依赖，可离线测试）。"""

    def __init__(self, config=None, demo=False):
        self.config = config or load_config()
        self.demo = demo
        self.state = ScoreState(self.config)
        self.port = int(self.config.get("http_port", 8765))
        self.server = None
        self.stop_event = threading.Event()
        self.capture_thread = None
        self.running = False

    @property
    def scheme(self):
        return self.state.scheme

    def set_scheme(self, scheme):
        scheme = str(scheme).upper()
        if scheme not in ("A", "B"):
            raise ValueError(f"未知方案 {scheme}")
        was_running = self.running
        if was_running:
            self.stop_capture()
        self.state.scheme = scheme
        self.config["scheme"] = scheme
        if was_running:
            self.start_capture()
        return scheme

    def start_server(self):
        if self.server is None:
            self.server = start_server(self.state, self.port)
            threading.Thread(target=phase_tick_loop,
                             args=(self.state, self.stop_event), daemon=True).start()
        return self.server

    def start_capture(self):
        if self.running:
            return
        self.start_server()
        if self.demo:
            self.running = True
            return
        self.stop_event.clear()
        if self.scheme == "B":
            target, args = capture_loop_scoreboard, (self.state, self.config, self.stop_event)
        else:
            recognizer = ScoreRecognizer(self.config)
            target, args = capture_loop, (self.state, self.config, recognizer, self.stop_event)
        self.capture_thread = threading.Thread(target=target, args=args, daemon=True)
        self.capture_thread.start()
        self.running = True

    def stop_capture(self):
        self.stop_event.set()
        self.running = False

    def toggle_pause(self):
        return self.state.manual("toggle_pause")

    def snapshot(self):
        snap = self.state.snapshot()
        snap["running"] = self.running
        snap["demo"] = self.demo
        return snap

    def urls(self):
        base = f"http://127.0.0.1:{self.port}"
        return {"hud": base + "/", "control": base + "/control", "editor": base + "/editor"}


def main():
    import tkinter as tk
    from tkinter import messagebox, ttk

    demo = "--demo" in sys.argv
    controller = HudController(demo=demo)
    controller.start_server()

    root = tk.Tk()
    root.title("无畏契约直播 HUD v2" + ("（演示模式）" if demo else ""))
    root.geometry("860x620")
    root.configure(bg="#0f1923")

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    def label(text, **kw):
        return tk.Label(root, text=text, bg="#0f1923", fg="#ece8e1",
                        font=("Microsoft YaHei", 12), **kw)

    label("选择识别方案（只读画面，不读内存、不自动按键）",
          font=("Microsoft YaHei", 14, "bold")).pack(anchor="w", padx=16, pady=(14, 6))

    scheme_var = tk.StringVar(value=controller.scheme)
    scheme_frame = tk.Frame(root, bg="#0f1923")
    scheme_frame.pack(anchor="w", padx=16)
    for value, text in (
            ("A", "方案A「顶部比分条识别」— 自己打/观战画面顶部比分自动读"),
            ("B", "方案B「TAB 记分板全量识别」— 闲置电脑观战按住 TAB，读 10 人 ID/英雄/资金/KDA/大招")):
        tk.Radiobutton(scheme_frame, text=text, value=value, variable=scheme_var,
                       bg="#0f1923", fg="#ece8e1", selectcolor="#1f2d3a",
                       activebackground="#0f1923", activeforeground="#ece8e1",
                       font=("Microsoft YaHei", 12),
                       command=lambda: controller.set_scheme(scheme_var.get())
                       ).pack(anchor="w", pady=2)

    btn_frame = tk.Frame(root, bg="#0f1923")
    btn_frame.pack(anchor="w", padx=16, pady=12)
    status_var = tk.StringVar(value="状态：服务已启动，未开始识别")

    def on_start():
        controller.start_capture()
        status_var.set(f"状态：方案{controller.scheme} 识别运行中"
                       + ("（演示模式不截屏）" if demo else ""))

    def on_stop():
        controller.stop_capture()
        status_var.set("状态：已停止识别（HUD 服务仍在）")

    def on_pause():
        snap = controller.toggle_pause()
        status_var.set("状态：自动识别已暂停（手动模式）" if snap["auto_paused"]
                       else "状态：自动识别已恢复")

    for text, cmd in (("▶ 开始识别", on_start), ("⏸ 暂停/恢复自动", on_pause),
                      ("⏹ 停止识别", on_stop),
                      ("打开 HUD 编辑器", lambda: webbrowser.open(controller.urls()["editor"])),
                      ("打开控制页", lambda: webbrowser.open(controller.urls()["control"])),
                      ("打开 HUD 预览", lambda: webbrowser.open(controller.urls()["hud"]))):
        tk.Button(btn_frame, text=text, command=cmd, bg="#1f2d3a", fg="#ece8e1",
                  activebackground="#2a3d4f", font=("Microsoft YaHei", 12),
                  padx=12, pady=6).pack(side="left", padx=4)

    label("", textvariable=status_var).pack(anchor="w", padx=16)
    score_var = tk.StringVar(value="")
    label("", textvariable=score_var, font=("Microsoft YaHei", 16, "bold")
          ).pack(anchor="w", padx=16, pady=6)

    columns = ("team", "display", "agent", "credits", "kda", "ult", "alive", "conf")
    tree = ttk.Treeview(root, columns=columns, show="headings", height=10)
    for col, title, width in (("team", "队", 60), ("display", "选手", 150),
                              ("agent", "英雄", 90), ("credits", "资金", 80),
                              ("kda", "K/D/A", 110), ("ult", "大招", 80),
                              ("alive", "存活", 60), ("conf", "置信度", 80)):
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="center")
    tree.pack(fill="x", padx=16, pady=8)

    # 手动修正区
    fix = tk.Frame(root, bg="#0f1923")
    fix.pack(anchor="w", padx=16, pady=6)
    tk.Label(fix, text="手动修正选中选手：英雄", bg="#0f1923", fg="#ece8e1").pack(side="left")
    agent_entry = tk.Entry(fix, width=10)
    agent_entry.pack(side="left", padx=4)
    tk.Label(fix, text="资金", bg="#0f1923", fg="#ece8e1").pack(side="left")
    credits_entry = tk.Entry(fix, width=8)
    credits_entry.pack(side="left", padx=4)
    alive_var = tk.BooleanVar(value=True)
    tk.Checkbutton(fix, text="存活", variable=alive_var, bg="#0f1923", fg="#ece8e1",
                   selectcolor="#1f2d3a").pack(side="left", padx=4)

    def on_correct():
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("提示", "先在表格里选中一名选手")
            return
        idx = int(sel[0])
        fields = {"alive": alive_var.get()}
        if agent_entry.get().strip():
            fields["agent"] = agent_entry.get().strip()
        if credits_entry.get().strip():
            try:
                fields["credits"] = int(credits_entry.get().strip())
            except ValueError:
                messagebox.showerror("错误", "资金必须是数字")
                return
        controller.state.correct_player("left" if idx < 5 else "right", idx % 5, fields)
        status_var.set("状态：已手动修正选手数据")

    tk.Button(fix, text="保存修正", command=on_correct, bg="#ff4655", fg="#fff",
              font=("Microsoft YaHei", 11), padx=10).pack(side="left", padx=6)

    phase_frame = tk.Frame(root, bg="#0f1923")
    phase_frame.pack(anchor="w", padx=16, pady=6)
    tk.Label(phase_frame, text="阶段：", bg="#0f1923", fg="#ece8e1").pack(side="left")
    for phase, text in (("buy", "购买"), ("live", "回合进行"),
                        ("round_end", "回合结束"), ("timeout", "暂停")):
        tk.Button(phase_frame, text=text,
                  command=lambda p=phase: controller.state.set_phase(p),
                  bg="#1f2d3a", fg="#ece8e1", padx=10).pack(side="left", padx=3)

    label(f"OBS 浏览器源：{controller.urls()['hud']}（1920x1080，放在游戏捕获上方）",
          fg="#8b978f").pack(anchor="w", padx=16, pady=(10, 0))

    def refresh():
        snap = controller.snapshot()
        score_var.set(f"{snap['team_left']}  {snap['left']} : {snap['right']}  "
                      f"{snap['team_right']}   第{snap['round']}回合 · {snap['phase']}")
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
    root.mainloop()
    controller.stop_capture()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
