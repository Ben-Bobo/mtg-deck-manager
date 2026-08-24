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
from app import app, presence

PREFERRED_PORTS = [8000, 8001, 8080, 8765, 8899]

# Seconds with no page open before the server stops. Long enough to ride out a
# reload or a click through to another page, short enough that closing the tab
# feels like closing the app.
IDLE_GRACE = 12

# If a browser never turns up at all -- no default browser, or the person
# closed the tab before it finished loading -- give up rather than linger.
STARTUP_GRACE = 180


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


def watch_for_empty(server):
    """Stop the server once every browser page holding it open has gone.

    Closing the browser can't reach the exe on its own -- it is a separate
    process that happens to be serving one -- so each open page keeps an
    /api/alive stream open and this thread watches the count.
    """
    started = time.monotonic()
    last_tick = started

    while not server.should_exit:
        time.sleep(1)
        now = time.monotonic()

        # A machine coming back from sleep jumps the clock forward while the
        # page had no chance to reconnect. Treat the gap as a fresh start.
        if now - last_tick > 20:
            presence["empty_since"] = now
            started = now
        last_tick = now

        if presence["clients"] > 0:
            continue

        idle = now - max(presence["empty_since"], started)
        if idle > (IDLE_GRACE if presence["seen"] else STARTUP_GRACE):
            server.should_exit = True
            # A half-open connection can stall uvicorn's graceful shutdown.
            # Everything is committed to SQLite already, so leaving hard beats
            # leaving an invisible process behind.
            time.sleep(8)
            os._exit(0)


def main():
    ensure_std_streams()
    port = free_port()
    url = f"http://127.0.0.1:{port}"

    # flush=True matters: the frozen console window otherwise stays blank
    # until the buffer fills, which looks like a hang.
    print(f"\n  Deck Manager {paths.VERSION}", flush=True)
    print(f"  Open {url} in your browser if it doesn't appear on its own.", flush=True)
    print(f"  Your data is saved in {paths.data_dir()}", flush=True)
    print("  Closing the browser tab stops it.\n", flush=True)

    threading.Thread(target=open_when_ready, args=(url, port), daemon=True).start()

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    threading.Thread(target=watch_for_empty, args=(server,), daemon=True).start()

    try:
        server.run()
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
