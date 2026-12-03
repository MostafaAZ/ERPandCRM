@echo off
rem Shared by "ERP System.bat" and "CRM System.bat". Do not run directly.
rem Arguments: %1 app name, %2 port, %3 start page. The caller sets the
rem PRODUCT_NAME, NAV_* and cookie variables before calling this file.
setlocal
set "APPNAME=%~1"
set "PORT=%~2"
set "STARTPAGE=%~3"
cd /d "%~dp0.."
title %APPNAME% launcher

rem Already running? Then just open it.
netstat -ano | findstr /r /c:":%PORT% .*LISTENING" >nul 2>nul && (
    echo %APPNAME% is already running.
    start "" "http://localhost:%PORT%%STARTPAGE%"
    exit /b 0
)

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto :nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || goto :oldpython

rem One setup at a time if both launchers are opened together.
set /a WAITS=0
:waitlock
if exist ".setup.lock" (
    if %WAITS% GEQ 200 (
        rem A launcher closed during setup left its lock behind; take over.
        del ".setup.lock" >nul 2>nul
    ) else (
        echo Waiting for the other launcher to finish setting up...
        set /a WAITS+=1
        timeout /t 3 /nobreak >nul
        goto :waitlock
    )
)
echo %APPNAME%> ".setup.lock"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || (
        echo Removing a virtual environment made with an older Python...
        rmdir /s /q .venv
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo Creating the virtual environment...
    %PY% -m venv .venv || goto :fail
)
set "VPY=.venv\Scripts\python.exe"

echo Installing requirements (the first run takes a few minutes)...
"%VPY%" -m pip install -q -r requirements.txt || goto :fail

set "NEWDB="
if not exist "db.sqlite3" set "NEWDB=1"
echo Preparing the database...
"%VPY%" manage.py migrate -v 0 || goto :fail
if defined NEWDB (
    echo Loading demo data...
    "%VPY%" manage.py seed_demo || goto :fail
)
del ".setup.lock" >nul 2>nul

echo Starting %APPNAME% on http://localhost:%PORT%
start "%APPNAME% (close this window to stop)" /min cmd /k ""%VPY%" manage.py runserver %PORT% --noreload"
timeout /t 4 /nobreak >nul
start "" "http://localhost:%PORT%%STARTPAGE%"
echo.
echo %APPNAME% is running at http://localhost:%PORT%
echo Log in as admin@demo.example (or sales@, finance@, ...) with password Demo2026pass.
echo To stop it, close the minimised window "%APPNAME% (close this window to stop)".
timeout /t 10 >nul
exit /b 0

:oldpython
echo This computer's Python is older than 3.11.
:nopython
echo Python 3.11 or newer is required. Install it from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH" during installation), then run this file again.
pause
exit /b 1

:fail
del ".setup.lock" >nul 2>nul
echo.
echo Setup failed. Scroll up to see the error.
pause
exit /b 1
