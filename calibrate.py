"""校准工具：截全屏并画出 TAB 记分板 10 行框，存 calibration.png。

用法（Windows，闲置电脑观战按住 TAB 显示记分板时运行）：
  python calibrate.py
打开 calibration.png 看黄框是否正好框住 10 行选手，不对就改 config.json
的 scoreboard.region（x/y/width/row_height/row_gap/team_gap）与
scoreboard.columns 列比例，再重跑确认。桌面程序里也有同样的校准截图按钮。
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)


def main():
    from app import HudController

    controller = HudController(demo=True)
    path = controller.save_calibration_image()
    print(f"已生成 {path}，打开检查黄框是否框住记分板 10 行。")
    print("不对就改 config.json 的 scoreboard.region 与 columns，再重跑本工具。")
    controller.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
