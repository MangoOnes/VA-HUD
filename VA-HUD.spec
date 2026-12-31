# PyInstaller 打包配置：单文件 exe（Windows）
# 本地打包：pip install pyinstaller 后运行 build_exe.bat，或直接 pyinstaller VA-HUD.spec
# 资源（hud.html / 默认 config.json / templates）打进 exe；
# 运行时 config.json / presets.json 读写在 exe 同目录（见 paths.py）。

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("hud.html", "."),
        ("config.json", "."),
        ("templates", "templates"),
    ],
    hiddenimports=["mss", "cv2", "numpy", "PIL"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="VA-HUD",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
