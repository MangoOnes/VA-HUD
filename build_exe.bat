@echo off
chcp 65001 >nul
rem VA-HUD 本地打包（Windows）：生成 dist\VA-HUD.exe
cd /d %~dp0
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --clean --noconfirm VA-HUD.spec
echo.
echo 打包完成：dist\VA-HUD.exe
pause
