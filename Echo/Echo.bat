@echo off
title Echo
cd /d "%~dp0"
set PYTHONUTF8=1
echo Echo start log > echo-start.log
echo %date% %time% >> echo-start.log

if exist "main.py" goto files_ok
echo [Echo] Program files are missing. Please extract the zip first.
pause
exit /b 1
:files_ok
echo files ok >> echo-start.log

rem ---- Look for Python, one place at a time ----
py -3 -c "import tkinter" 2>nul
if errorlevel 1 goto check_313
set "PYCMD=py -3"
goto have_python

:check_313
if not exist "%LocalAppData%\Programs\Python\Python313\python.exe" goto check_312
set PYCMD="%LocalAppData%\Programs\Python\Python313\python.exe"
goto have_python

:check_312
if not exist "%LocalAppData%\Programs\Python\Python312\python.exe" goto check_311
set PYCMD="%LocalAppData%\Programs\Python\Python312\python.exe"
goto have_python

:check_311
if not exist "%LocalAppData%\Programs\Python\Python311\python.exe" goto check_310
set PYCMD="%LocalAppData%\Programs\Python\Python311\python.exe"
goto have_python

:check_310
if not exist "%LocalAppData%\Programs\Python\Python310\python.exe" goto install_python
set PYCMD="%LocalAppData%\Programs\Python\Python310\python.exe"
goto have_python

:install_python
echo no python found, installing >> echo-start.log
echo.
echo [Echo] Python is not installed yet.
echo [Echo] Installing Python 3.12 now. This needs internet and may take a few minutes.
echo [Echo] Please wait, do not close this window.
echo.
if not exist "%LocalAppData%\Microsoft\WindowsApps\winget.exe" goto download_python
"%LocalAppData%\Microsoft\WindowsApps\winget.exe" install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
echo winget finished, errorlevel %errorlevel% >> echo-start.log
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" goto check_312_again
py -3 -c "import tkinter" 2>nul
if not errorlevel 1 goto py_now_ok
goto download_python
:py_now_ok
set "PYCMD=py -3"
goto have_python

:download_python
echo downloading python installer >> echo-start.log
echo [Echo] Downloading the Python installer directly, please wait...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '%TEMP%\python-3.12.8-amd64.exe'"
echo download errorlevel %errorlevel% >> echo-start.log
if exist "%TEMP%\python-3.12.8-amd64.exe" goto run_installer
echo [Echo] First download source failed. Trying a mirror...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://mirrors.ustc.edu.cn/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '%TEMP%\python-3.12.8-amd64.exe'"
echo mirror download errorlevel %errorlevel% >> echo-start.log
if not exist "%TEMP%\python-3.12.8-amd64.exe" goto python_manual
:run_installer
echo [Echo] Installing Python, please wait...
"%TEMP%\python-3.12.8-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1
echo installer errorlevel %errorlevel% >> echo-start.log

py -3 -c "import tkinter" 2>nul
if errorlevel 1 goto check_312_again
set "PYCMD=py -3"
goto have_python

:check_312_again
if not exist "%LocalAppData%\Programs\Python\Python312\python.exe" goto python_manual
set PYCMD="%LocalAppData%\Programs\Python\Python312\python.exe"
goto have_python

:have_python
echo using %PYCMD% >> echo-start.log
if exist ".venv\Scripts\python.exe" goto venv_ready
echo [Echo] First start: creating local environment, please wait...
%PYCMD% -m venv .venv
if errorlevel 1 goto venv_fail
:venv_ready
echo venv ready >> echo-start.log

".venv\Scripts\python.exe" -c "import PIL, comtypes, tkinter" >nul 2>nul
if not errorlevel 1 goto launch
echo [Echo] Installing components. This needs internet, please wait...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --timeout 60 -r requirements.txt
if not errorlevel 1 goto launch
echo [Echo] First install failed. Retrying once...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --timeout 60 -r requirements.txt
if errorlevel 1 goto deps_fail

:launch
echo launching >> echo-start.log
echo [Echo] Starting. The window will appear in a moment...
if exist ".venv\Scripts\pythonw.exe" goto launch_w
start "" ".venv\Scripts\python.exe" main.py
exit /b 0
:launch_w
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:python_manual
echo python install failed >> echo-start.log
echo.
echo [Echo] Python could not be installed automatically.
echo Please open https://www.python.org/downloads/ and install Python 3.12.
echo During install, tick "Add python.exe to PATH".
echo After install, double-click Echo.bat again.
pause
exit /b 1

:venv_fail
echo venv failed >> echo-start.log
echo [Echo] Creating the local environment failed.
echo Please check disk space, then double-click Echo.bat again.
pause
exit /b 1

:deps_fail
echo deps failed >> echo-start.log
echo [Echo] Installing components failed.
echo Please check your internet connection, then double-click Echo.bat again.
pause
exit /b 1
