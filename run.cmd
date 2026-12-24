@echo off
rem DeepSeek Skydive launcher (windowed, no console)
rem 必须用 pythonw（无控制台黑窗）。fallback 到 pyw/py -w，绝不用 python.exe（会拖黑窗）。
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "src\main.py"
  exit /b 0
)
where pyw >nul 2>nul
if %errorlevel%==0 (
  start "" pyw "src\main.py"
  exit /b 0
)
where py >nul 2>nul
if %errorlevel%==0 (
  start "" py -w "src\main.py"
  exit /b 0
)
echo [run.cmd] ERROR: no windowless Python launcher found (pythonw/pyw/py). Not starting with a console window. 1>&2
exit /b 1
