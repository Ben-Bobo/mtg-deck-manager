"""Showing the app: its address, and opening it in a window or a browser tab."""

import shutil
import socket
import subprocess
import sys
import time
import webbrowser

from deckmanager import db

# Browsers send every .localhost name to this computer, so this needs no setup.
HOST = "deckmanager.localhost"

BROWSERS = ["msedge", "chrome"]


def address(port):
    return f"http://{HOST}" + ("" if port == 80 else f":{port}")


def app_browser():
    """Edge or Chrome, which can show a page without tabs or an address bar."""
    if sys.platform != "win32":
        return None
    import winreg

    for name in BROWSERS:
        key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}.exe"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                found = shutil.which(winreg.QueryValue(root, key).strip('"'))
            except OSError:
                continue
            if found:
                return found
    return None


def show(url):
    """Open the app the way Settings says, falling back to a browser tab."""
    browser = None if db.get_setting("open_in") == "tab" else app_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}"])
            return
        except OSError:
            pass
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - headless or no default browser
        pass


def show_when_ready(url, port):
    """Wait for the server to accept connections, then open the app. By then the
    database is set up too, so the setting can be read."""
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    show(url)
