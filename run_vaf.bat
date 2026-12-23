@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
set "PROJECT_ROOT=%SCRIPT_DIR%"

if not exist "%PROJECT_ROOT%venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found.
    echo Please run install.bat first.
    pause
    exit /b 1
)

call "%PROJECT_ROOT%venv\Scripts\activate.bat"
rem

:: Default to the desktop app (tray + web UI) when no command is given,
:: so a double-click actually starts VAF instead of doing nothing.
set "VAF_ARGS=%*"
if "%VAF_ARGS%"=="" set "VAF_ARGS=tray"

echo Starting VAF (%VAF_ARGS%)...
"%PROJECT_ROOT%venv\Scripts\python.exe" "%PROJECT_ROOT%vaf" %VAF_ARGS%
set "EXITCODE=%ERRORLEVEL%"

:: cmd.exe reads this file by position while it runs, and `run_vaf.bat update` replaces it
:: under itself: the python line must end at the byte it ended at in the version before (623,
:: checked by tests/test_start_folder_imports.py). The bare `rem` above pads for that.

if not "%EXITCODE%"=="0" (
    echo.
    echo [ERROR] VAF exited with code %EXITCODE%.
    echo See logs\ for details ^(e.g. tray_startup_*.txt^).
    pause
)
endlocal
