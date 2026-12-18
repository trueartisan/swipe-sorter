import json
import os
import socket
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

APP_DIR = Path(sys.executable).resolve().parent
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

_is_folder_dialog_mode = len(sys.argv) > 1 and sys.argv[1] == "--pick-folder-dialog"

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SwipeSorter"
LOG_DIR.mkdir(parents=True, exist_ok=True)
if not _is_folder_dialog_mode:
    _log = open(LOG_DIR / "swipesort.log", "a", buffering=1, encoding="utf-8")
    sys.stdout = sys.stderr = _log

PREFERRED_PORT = 5000


def is_ours(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == "swipesort"
    except Exception:
        return False


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port():
    if port_free(PREFERRED_PORT):
        return PREFERRED_PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_browser():
    candidates = []
    try:
        import winreg
        for exe in ("chrome.exe", "msedge.exe"):
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    key = winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}")
                    candidates.append(winreg.QueryValue(key, None))
                except OSError:
                    pass
    except ImportError:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                 os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), local):
        candidates.append(os.path.join(base, r"Google\Chrome\Application\chrome.exe"))
    for base in (os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                 os.environ.get("PROGRAMFILES", r"C:\Program Files")):
        candidates.append(os.path.join(base, r"Microsoft\Edge\Application\msedge.exe"))
    for c in candidates:
        if c and os.path.isfile(c.strip('"')):
            return c.strip('"')
    return None


def open_window(port):
    url = f"http://127.0.0.1:{port}/"
    browser = find_browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}", "--start-maximized"])
    else:
        webbrowser.open(url)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--pick-folder-dialog":
        import app
        app.run_folder_dialog_subprocess()
        return

    if is_ours(PREFERRED_PORT):
        open_window(PREFERRED_PORT)
        return
    port = pick_port()
    threading.Timer(1.2, open_window, args=(port,)).start()
    import app
    app.serve(port=port, watchdog=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        raise
