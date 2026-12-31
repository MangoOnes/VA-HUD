"""v2 离线测试：合成 TAB 记分板识别 + 预设/阶段/HTTP 接口。

合成图按 config.json 的记分板区域与列比例绘制（深色行、白字），
用模板字符/数字匹配识别（本环境无 Tesseract，OCR 路径未测，见 README）。
运行：python test_v2.py
"""
import json
import os
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

# 测试用临时 presets.json，避免污染用户预设
import main as hud_main  # noqa: E402

hud_main.PRESETS_PATH = os.path.join(BASE_DIR, "presets_test.json")

from main import ScoreState, load_config, start_server  # noqa: E402
from recognizer import _find_font  # noqa: E402
from scoreboard import ScoreboardRecognizer, ScoreboardTracker, fuzzy_match_id  # noqa: E402

PLAYERS = [
    # id, credits, kills, deaths, assists, ult
    ("ALPHA1", 2900, 12, 8, 5, 6), ("BRAVO2", 800, 7, 9, 11, 3),
    ("CHARLIE3", 4500, 9, 7, 14, 7), ("DELTA4", 1600, 15, 10, 2, 4),
    ("ECHO5", 3900, 6, 6, 9, 5), ("FOXTROT6", 2400, 11, 9, 4, 6),
    ("GOLF7", 900, 5, 11, 12, 2), ("HOTEL8", 5200, 10, 8, 7, 7),
    ("INDIA9", 1300, 13, 12, 3, 5), ("JULIET10", 3100, 8, 10, 8, 4),
]


def make_scoreboard_image(config, path):
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1920, 1080), (18, 26, 36))
    draw = ImageDraw.Draw(img)
    font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
    if not os.path.isfile(font_path):
        font_path = _find_font("")
    font = ImageFont.truetype(font_path, 30)
    sb = config["scoreboard"]
    region, cols = sb["region"], sb["columns"]
    y = region["y"]
    for i, (pid, credits, k, d, a, ult) in enumerate(PLAYERS):
        if i == 5:
            y += region["team_gap"]
        row_color = (24, 38, 52) if i < 5 else (52, 30, 34)
        draw.rectangle([region["x"], y, region["x"] + region["width"],
                        y + region["row_height"]], fill=row_color)
        values = {"id": pid, "credits": str(credits), "kills": str(k),
                  "deaths": str(d), "assists": str(a), "ult": str(ult)}
        for col, text in values.items():
            start, _ = cols[col]
            draw.text((region["x"] + start * region["width"] + 6,
                       y + region["row_height"] // 2), text,
                      fill=(240, 240, 240), font=font, anchor="lm")
        y += region["row_height"] + region["row_gap"]
    arr = np.array(img)[:, :, ::-1]  # RGB -> BGR
    import cv2
    cv2.imwrite(path, arr)
    return arr


def test_scoreboard_recognition(config):
    img_path = os.path.join(BASE_DIR, "test_scoreboard.png")
    frame = make_scoreboard_image(config, img_path)
    rec = ScoreboardRecognizer(config)
    tracker = ScoreboardTracker(config)
    records = tracker.feed(rec.recognize_frame(frame))
    records = tracker.feed(rec.recognize_frame(frame))  # 满足连续帧确认
    ok = 0
    for record, expected in zip(records, PLAYERS):
        pid, credits, k, d, a, ult = expected
        checks = {
            "id": record["id"] == pid, "credits": record["credits"] == credits,
            "kda": (record["kills"], record["deaths"], record["assists"]) == (k, d, a),
            "ult": record["ult_points"] == ult,
        }
        passed = all(checks.values())
        ok += passed
        print(f"{'PASS' if passed else 'FAIL'} {pid}: 识别 id={record['id']} "
              f"credits={record['credits']} KDA={record['kills']}/{record['deaths']}/"
              f"{record['assists']} ult={record['ult_points']} "
              f"alive={record['alive']} conf={record['confidence']}"
              + ("" if passed else f"  未通过项={[n for n, v in checks.items() if not v]}"))
    print(f"合成记分板识别：{ok}/10 行全对")
    return ok


def test_fuzzy_and_tracker(config):
    matched, ratio = fuzzy_match_id("ALPHAI", ["ALPHA1", "BRAVO2"], 0.55)
    assert matched == "ALPHA1", (matched, ratio)
    matched, _ = fuzzy_match_id("ZZZZZZ", ["ALPHA1"], 0.55)
    assert matched is None
    tracker = ScoreboardTracker(config)
    frame_rec = [dict(team="left" if i < 5 else "right", slot=i % 5, id=None,
                      agent=None, credits=1000, kills=5, deaths=3, assists=2,
                      ult_points=3, alive=True, confidence=0.9) for i in range(10)]
    out = tracker.feed(frame_rec)
    assert out[0]["credits"] is None, "单帧不应确认"
    out = tracker.feed(frame_rec)
    assert out[0]["credits"] == 1000, "连续2帧应确认"
    # KDA 下降不接受；识别失败保留上次
    bad = [dict(r, kills=1, credits=None) for r in frame_rec]
    tracker.feed(bad)
    out = tracker.feed(bad)
    assert out[0]["kills"] == 5 and out[0]["credits"] == 1000
    print("模糊匹配/连续帧确认/防下降/失败保留：PASS")


def test_state_phase_preset(config):
    state = ScoreState(config)
    assert len(state.players) == 10
    state.manual("left_plus")
    snap = state.snapshot()
    assert snap["round_history"] == ["L"] and snap["phase"] == "round_end", snap
    state.set_phase("buy")
    state.phase_since -= state.buy_seconds + 1
    state.tick_phase()
    assert state.phase == "live"
    state.correct_player("right", 2, {"agent": "海神", "credits": 3000, "alive": False})
    snap = state.snapshot()
    assert snap["players"][7]["agent"] == "海神" and snap["economy"]["right"] == 3000
    preset = {"colors": {"attack": "#111111"}, "font_scale": 1.1, "opacity": 0.9,
              "components": {"matchbar": {"x": 1, "y": 2, "visible": True}}}
    state.save_preset("测试预设", preset)
    state2 = ScoreState(config)  # 从 presets 文件重新加载
    assert state2.active_preset == "测试预设"
    assert state2.presets["测试预设"]["components"]["matchbar"]["x"] == 1
    print("状态/阶段机/手动修正/预设保存加载：PASS")


def test_http_api(config):
    config = dict(config, http_port=18765)
    state = ScoreState(config)
    server = start_server(state, 18765)
    try:
        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:18765{path}", timeout=5) as r:
                return r.read().decode("utf-8")

        def post(path, payload):
            req = urllib.request.Request(
                f"http://127.0.0.1:18765{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))

        assert "matchbar" in get("/")
        assert "HUD 编辑器" in get("/editor")
        assert "控制页" in get("/control")
        snap = json.loads(get("/api/state"))
        assert len(snap["players"]) == 10 and "preset" in snap
        snap = post("/api/phase", {"phase": "timeout"})
        assert snap["phase"] == "timeout"
        snap = post("/api/player", {"team": "left", "slot": 0,
                                    "fields": {"agent": "捷风", "credits": 2900}})
        assert snap["players"][0]["credits"] == 2900
        snap = post("/api/preset", {"name": "接口测试", "preset": {"components": {}}})
        assert snap["active_preset"] == "接口测试"
        snap = post("/api/preset", {"apply": "大师赛紧凑"})
        assert snap["active_preset"] == "大师赛紧凑"
        print("HTTP 接口（HUD/编辑器/控制页/state/phase/player/preset）：PASS")
    finally:
        server.shutdown()


def test_app_controller(config):
    from app import HudController
    controller = HudController(config=dict(config, http_port=18766), demo=True)
    controller.start_server()
    try:
        assert controller.set_scheme("B") == "B"
        controller.start_capture()  # demo 不截屏
        snap = controller.snapshot()
        assert snap["scheme"] == "B" and snap["running"] and len(snap["players"]) == 10
        controller.stop_capture()
        print("app 核心逻辑（无 GUI 导入/方案切换/演示运行）：PASS")
    finally:
        if controller.server:
            controller.server.shutdown()


def main():
    config = load_config()
    ok = test_scoreboard_recognition(config)
    test_fuzzy_and_tracker(config)
    test_state_phase_preset(config)
    test_http_api(config)
    test_app_controller(config)
    for path in (hud_main.PRESETS_PATH,):
        if os.path.isfile(path):
            os.remove(path)
    print(f"\nv2 离线测试完成：记分板 {ok}/10 行全对，其余逻辑/接口全部 PASS")
    return 0 if ok >= 8 else 1


if __name__ == "__main__":
    raise SystemExit(main())
