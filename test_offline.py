"""离线测试：合成一张仿无畏契约顶部比分条的 1920x1080 图片，验证识别管线。

合成图用 LiberationSans-Bold 渲染数字，识别模板用 DejaVuSans-Bold（不同字体），
避免"自己考自己"。这只能验证预处理/分割/模板匹配管线能跑通，
不能证明在真实游戏画面里准——真实字体、特效、背景都不同，必须实机校准。

用法：python test_offline.py
输出：test_scorebar.png（9:7 合成图）和每组比分的识别结果，全部通过退出码为 0。
"""
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from recognizer import ScoreRecognizer  # noqa: E402

TEST_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def make_scorebar(left, right, config, path=None):
    """画一张带顶部比分条的合成图，数字位置与 config 区域对齐。"""
    img = Image.new("RGB", (1920, 1080), (38, 44, 52))  # 模拟游戏画面底色
    draw = ImageDraw.Draw(img)
    # 顶部比分条背景
    draw.rectangle([760, 0, 1160, 52], fill=(15, 25, 35))
    draw.rectangle([760, 0, 868, 52], fill=(255, 70, 85))    # 左队色条
    draw.rectangle([1052, 0, 1160, 52], fill=(0, 196, 179))  # 右队色条
    font_path = next((p for p in TEST_FONT_CANDIDATES if os.path.isfile(p)), None)
    font = ImageFont.truetype(font_path, 34)
    timer_font = ImageFont.truetype(font_path, 26)
    for key, value in (("left_score_region", left), ("right_score_region", right)):
        r = config[key]
        cx, cy = r["x"] + r["width"] / 2, r["y"] + r["height"] / 2
        draw.text((cx, cy), str(value), fill=(255, 255, 255), font=font, anchor="mm")
    draw.text((960, 25), "1:23", fill=(220, 220, 210), font=timer_font, anchor="mm")
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    # 加一点噪声，模拟真实画面压缩/抗锯齿
    noise = np.random.default_rng(42).normal(0, 4, arr.shape).astype(np.int16)
    arr = np.clip(arr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    if path:
        cv2.imwrite(path, arr)
    return arr


def crop(img, region):
    return img[region["y"]:region["y"] + region["height"],
               region["x"]:region["x"] + region["width"]]


def main():
    with open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8") as f:
        config = json.load(f)
    recognizer = ScoreRecognizer(config)
    print(f"模板字体：{recognizer.font_used}")

    cases = [(0, 0), (1, 0), (5, 3), (9, 7), (12, 11), (13, 5), (15, 13), (8, 8), (10, 10)]
    passed = 0
    for left, right in cases:
        path = os.path.join(BASE_DIR, "test_scorebar.png") if (left, right) == (9, 7) else None
        img = make_scorebar(left, right, config, path)
        got_left = recognizer.recognize(crop(img, config["left_score_region"]))
        got_right = recognizer.recognize(crop(img, config["right_score_region"]))
        ok = (got_left, got_right) == (left, right)
        passed += ok
        print(f"期望 {left}:{right}  识别 {got_left}:{got_right}  {'PASS' if ok else 'FAIL'}")
    print(f"合成图识别：{passed}/{len(cases)} 通过；示例图已存 test_scorebar.png")

    # 容错逻辑测试
    from main import ScoreState
    state = ScoreState(config)
    for _ in range(3):
        state.feed_recognition(1, 0)
    assert (state.left, state.right) == (1, 0), "连续3帧一致应接受 +1"
    for _ in range(5):
        state.feed_recognition(0, 0)
    assert (state.left, state.right) == (1, 0), "短暂归零不应接受（防误识别）"
    for _ in range(3):
        state.feed_recognition(None, None)
    assert (state.left, state.right) == (1, 0), "识别失败应保持上次值"
    for _ in range(9):
        state.feed_recognition(3, 0)
    assert (state.left, state.right) == (3, 0), "跳变需长确认后接受"
    state.manual("right_plus")
    assert (state.left, state.right) == (3, 1), "手动加分应生效"
    print("容错逻辑：PASS（多帧确认/防归零误判/失败保持/跳变长确认/手动兜底）")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
