@echo off
rem Podium: publish approved posts to the site right away + send posting mail.
rem Run every 3 minutes by the PodiumPostPublish scheduled task (via C:\ohai\ops\hidden.vbs).
rem Manual dry run: post_publish.bat dry
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set GIT_TERMINAL_PROMPT=0
set GCM_INTERACTIVE=never
for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)"') do set "PY=%%i"
if not defined PY (
  echo ERROR: python not found
  exit /b 1
)
if /i "%~1"=="dry" (
  "%PY%" -I "%~dp0post_publish.py"
) else (
  "%PY%" -I "%~dp0post_publish.py" --push >> "%~dp0..\data\post_publish.log" 2>&1
)
exit /b %errorlevel%
