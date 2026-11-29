@echo off
REM ------------------------------------------------------------
REM  Build AssetGenerator.exe  (run this on Windows)
REM  Put this file next to asset_generator.py, then double-click.
REM  Optional: put an app.ico here to give the .exe its own icon.
REM ------------------------------------------------------------

python -m pip install --upgrade pip
python -m pip install pillow pyinstaller

set ICON_ARG=
if exist app.ico set ICON_ARG=--icon app.ico

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name AssetGenerator %ICON_ARG% asset_generator.py

echo.
echo ============================================================
echo  Done. Your program is at:  dist\AssetGenerator.exe
echo ============================================================
pause