"""Entry point for the bundled app.

PyInstaller freezes this file. It differs from run.py in two ways that matter:
uvicorn gets the app object directly rather than an import string (the string
form relies on re-importing the module, which doesn't exist inside a bundle),
and it finds a free port instead of failing when 8000 is taken.
"""

import io
import os
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

import paths
from app import app

PREFERRED_PORTS = [8000, 8001, 8080, 8765, 8899]


def ensure_std_streams():
    """A windowed (console=False) PyInstaller build leaves sys.stdin/stdout/
    stderr set to None. Anything that touches them then dies -- uvicorn's log
    formatter calls sys.stdout.isatty(), our own print() writes to stdout, and
    the error fallback calls input(). Point the missing streams at os.devnull so
    all of that becomes a harmless no-op instead of a crash."""
    devnull = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = devnull
    if sys.stderr is None:
        sys.stderr = devnull
    if sys.stdin is None:
        sys.stdin = io.StringIO("")


def free_port():
    for port in PREFERRED_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    # Everything preferred was busy, so let the OS pick one.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def open_when_ready(url, port):
    """Wait for the server to accept connections, then open a browser."""
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - headless or no default browser
        pass


def main():
    ensure_std_streams()
    port = free_port()
    url = f"http://127.0.0.1:{port}"

    # flush=True matters: the frozen console window otherwise stays blank
    # until the buffer fills, which looks like a hang.
    print(f"\n  Deck Manager {paths.VERSION}", flush=True)
    print(f"  Open {url} in your browser if it doesn't appear on its own.", flush=True)
    print(f"  Your data is saved in {paths.data_dir()}", flush=True)
    print("  Close this window to stop.\n", flush=True)

    threading.Thread(target=open_when_ready, args=(url, port), daemon=True).start()

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001 - keep the console open to show why
        print(f"\n  The server stopped: {exc}")
        # No console (windowed build) means no one to press Enter, and stdin is
        # the devnull stand-in -- input() would just raise EOFError, so skip it.
        if sys.stdin.isatty():
            input("  Press Enter to close.")
        sys.exit(1)


if __name__ == "__main__":
    main()
