@echo off
rem 打包 DeepSeek Skydive：PyInstaller onedir（启动约 2.5s；旧 onefile 每次解包约 8s）
rem         + 小启动器 dist\DeepSeekSkydive.exe（保持用户入口路径不变）
rem 产物：dist\DeepSeekSkydive.exe（启动器）+ dist\DeepSeekSkydive-app\（onedir 应用）
rem       config.json / runs / skills 留在 dist（APP_DIR 由 paths._frozen_app_dir 映射到上级目录）
cd /d "%~dp0"
if exist "dist\DeepSeekSkydive-app" rmdir /S /Q "dist\DeepSeekSkydive-app"
python -m PyInstaller --noconfirm --clean --onedir --noconsole --name DeepSeekSkydive-app ^
  --icon "assets\app_icon.ico" ^
  --collect-submodules comtypes ^
  --add-data "assets;assets" ^
  --add-data "skills;skills" ^
  --distpath dist --workpath build ^
  src\main.py
if not exist "dist\DeepSeekSkydive-app\DeepSeekSkydive-app.exe" (
  echo BUILD FAILED: dist\DeepSeekSkydive-app\DeepSeekSkydive-app.exe missing
  exit /b 1
)
if exist "skills" xcopy /E /I /Y "skills" "dist\skills" >nul
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if exist "%CSC%" (
  "%CSC%" /nologo /target:winexe /optimize+ /out:"dist\DeepSeekSkydive.exe" /win32icon:"assets\app_icon.ico" /r:System.dll "tools\launcher.cs"
  if errorlevel 1 (
    echo BUILD FAILED: launcher csc error
    exit /b 1
  )
) else (
  echo WARN: csc.exe not found; start dist\DeepSeekSkydive-app\DeepSeekSkydive-app.exe directly
)
if not exist "dist\DeepSeekSkydive.exe" (
  echo BUILD FAILED: dist\DeepSeekSkydive.exe missing
  exit /b 1
)
echo Built: dist\DeepSeekSkydive.exe + dist\DeepSeekSkydive-app\
