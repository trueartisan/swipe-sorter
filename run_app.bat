@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Creating Python 3.12 environment, one time only...
    py -3.12 -m venv .venv
    if errorlevel 1 (
        echo Python 3.12 not found. Install it first.
        pause
        exit /b 1
    )
)
".venv\Scripts\python.exe" -m pip uninstall -y pillow-heif
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Install failed.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" swipesort_launcher.py
