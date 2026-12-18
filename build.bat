@echo off
setlocal
cd /d "%~dp0"

echo ===== 1/3: Installing/upgrading build tools =====
if not exist ".venv\Scripts\python.exe" (
    echo Creating Python 3.12 environment...
    py -3.12 -m venv .venv
    if errorlevel 1 (
        echo Python 3.12 not found. Install it, then re-run this script.
        goto :error
    )
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip uninstall -y pillow-heif
".venv\Scripts\python.exe" -m pip install --upgrade pyinstaller -r requirements.txt
if errorlevel 1 goto :error

echo.
echo ===== 2/3: Building SwipeSorter.exe with PyInstaller =====
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --windowed --name SwipeSorter --icon "static\icon.ico" --add-data "templates;templates" --add-data "static;static" --collect-all pi_heif --collect-all onnxruntime swipesort_launcher.py
if errorlevel 1 goto :error
echo Built: dist\SwipeSorter.exe

echo.
echo ===== 3/3: Compiling installer with Inno Setup =====
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
    echo Inno Setup not found at the usual install path.
    echo Install it from https://jrsoftware.org/isdl.php, then re-run this script.
    goto :done
)
"%ISCC%" swipesorter.iss
if errorlevel 1 goto :error
echo Built: dist_installer\SwipeSorter-Setup.exe

:done
echo.
echo ===== BUILD FINISHED =====
exit /b 0

:error
echo.
echo ===== BUILD FAILED - see the message above =====
exit /b 1
