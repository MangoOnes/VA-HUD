"""校准工具：截全屏并在图上画出 config.json 里的两个比分区域框。

用法（Windows，游戏开着、比分条可见时运行）：
  python calibrate.py
生成 calibration.png（全屏+红/青框）和 calibration_zoom.png（顶部区域放大图）。
打开图片看框是否正好框住左右比分数字，不对就改 config.json 里的
left_score_region / right_score_region 的 x、y、width、height，再重跑本工具确认。

还可以采集真实数字模板（识别更准）：
  python calibrate.py --save-templates 9 7
意思是当前画面左比分是 9、右比分是 7，把两个区域截图存进 templates/ 供模板匹配。
不同比分时多采几次，0-9 每个数字都采到最好。
"""
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)


def main():
    import cv2
    import mss
    import numpy as np

    with open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8") as f:
        config = json.load(f)

    with mss.mss() as sct:
        monitor = sct.monitors[1]
        shot = np.array(sct.grab(monitor))[:, :, :3].copy()
    print(f"屏幕分辨率：{shot.shape[1]}x{shot.shape[0]}"
          f"（config 基准 {config.get('screen_width')}x{config.get('screen_height')}）")
    if shot.shape[1] != config.get("screen_width") or shot.shape[0] != config.get("screen_height"):
        print("提示：分辨率和 config 基准不同，区域坐标需按比例换算，见 README 校准章节。")

    regions = [("left_score_region", (70, 70, 255)), ("right_score_region", (180, 196, 0))]
    for key, color in regions:  # BGR：左红右青
        r = config[key]
        cv2.rectangle(shot, (r["x"], r["y"]),
                      (r["x"] + r["width"], r["y"] + r["height"]), color, 2)
        cv2.putText(shot, key, (r["x"] - 10, r["y"] + r["height"] + 22),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
    # 方案B：画 TAB 记分板 10 行选手行框（黄色），按住 TAB 时运行本工具对照校准
    sb = config.get("scoreboard", {}).get("region")
    if sb:
        y = sb["y"]
        for i in range(10):
            if i == 5:
                y += sb.get("team_gap", 0)
            cv2.rectangle(shot, (sb["x"], y),
                          (sb["x"] + sb["width"], y + sb["row_height"]),
                          (0, 220, 220), 2)
            cv2.putText(shot, str(i + 1), (sb["x"] - 28, y + sb["row_height"] - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 220), 2)
            y += sb["row_height"] + sb.get("row_gap", 0)
        print("已画方案B记分板行框：不对就改 config.json 的 scoreboard.region"
              "（x/y/width/row_height/row_gap/team_gap）与 columns 列比例。")
    cv2.imwrite(os.path.join(BASE_DIR, "calibration.png"), shot)

    zoom = shot[0:160, 640:1280]
    zoom = cv2.resize(zoom, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    cv2.imwrite(os.path.join(BASE_DIR, "calibration_zoom.png"), zoom)
    print("已生成 calibration.png 和 calibration_zoom.png，打开检查框是否框住比分数字。")

    if len(sys.argv) == 4 and sys.argv[1] == "--save-templates":
        os.makedirs(os.path.join(BASE_DIR, "templates"), exist_ok=True)
        clean = np.array(__import__("mss").mss().grab(monitor))[:, :, :3]
        for key, label in (("left_score_region", sys.argv[2]),
                           ("right_score_region", sys.argv[3])):
            r = config[key]
            crop = clean[r["y"]:r["y"] + r["height"], r["x"]:r["x"] + r["width"]]
            # 两位数比分只存整块图时模板匹配按单数字切分，文件名用第一位数字仅作参考，
            # 建议在个位数比分时采集。两位数的样本仍可被切分使用，但命名只标首位。
            path = os.path.join(BASE_DIR, "templates", f"{label[0]}_sample.png")
            n = 1
            while os.path.exists(path):
                n += 1
                path = os.path.join(BASE_DIR, "templates", f"{label[0]}_sample{n}.png")
            cv2.imwrite(path, crop)
            print(f"已保存模板样本 {path}（标注比分 {label}）")
        print("提示：个位数比分时采集的样本最准；每个数字 0-9 都采一次效果最好。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
