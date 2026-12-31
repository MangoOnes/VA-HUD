"""路径处理：区分打包资源目录与可写数据目录。

- resource_dir()：只读资源（hud.html、默认 config.json、templates），
  PyInstaller onefile 时在 sys._MEIPASS，源码运行时为项目目录。
- app_dir()：可写数据（config.json、presets.json、score.json、校准图），
  打包后为 exe 所在目录，源码运行时为项目目录。
"""
import os
import shutil
import sys


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def resource_dir():
    if is_frozen():
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def app_dir():
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def data_path(name):
    return os.path.join(app_dir(), name)


def resource_path(name):
    return os.path.join(resource_dir(), name)


def ensure_config():
    """exe 同目录没有 config.json 时，从打包资源复制一份默认配置过去。"""
    target = data_path("config.json")
    if not os.path.isfile(target):
        source = resource_path("config.json")
        if os.path.isfile(source) and os.path.abspath(source) != os.path.abspath(target):
            try:
                shutil.copyfile(source, target)
            except OSError:
                return source
    return target
