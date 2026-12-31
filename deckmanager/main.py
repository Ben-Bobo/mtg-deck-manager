"""Entry point for the installed app, started by the Start menu shortcut.

It differs from run.py in that it finds a free port instead of failing when
one is taken, and stops by itself once the last page is closed.
"""

import io
import os
import socket
import sys
import threading
import time

import uvicorn

from deckmanager import paths, window
from deckmanager.app import app
from deckmanager.routes.system import presence

# On port 80 the address needs no number.
PREFERRED_PORTS = [80, 8000, 8001, 8080, 8765, 8899]

# Seconds with no page open before the server stops. Long enough to ride out a
# reload or a click through to another page, short enough that closing the tab
# feels like closing the app.
IDLE_GRACE = 12

# If a browser never turns up at all -- no default browser, or the person
# closed the tab before it finished loading -- give up rather than linger.
STARTUP_GRACE = 180


def ensure_std_streams():
    """pythonw.exe has no console, so it leaves sys.stdin/stdout/stderr set
    to None. Anything that touches them then dies -- uvicorn's log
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


def is_free(port):
    # Browsers may try the IPv6 loopback first, so another program there would
    # get our page's requests.
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex((host, port)) == 0:
                    return False
        except OSError:  # no IPv6 on this machine
            pass
    # Windows can hold a port back with nothing answering on it.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port():
    for port in PREFERRED_PORTS:
        if is_free(port):
            return port
    # Everything preferred was busy, so let the OS pick one.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def watch_for_empty(server):
    """Stop the server once every browser page holding it open has gone.

    Closing the browser can't reach the server on its own -- it is a separate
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
    url = window.address(port)

    # flush=True matters: a console window otherwise stays blank
    # until the buffer fills, which looks like a hang.
    print(f"\n  Deck Manager {paths.VERSION}", flush=True)
    print(f"  Open {url} in your browser if it doesn't appear on its own.", flush=True)
    print(f"  Your data is saved in {paths.data_dir()}", flush=True)
    print("  Closing its window or tab stops it.\n", flush=True)

    threading.Thread(target=window.show_when_ready, args=(url, port), daemon=True).start()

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
        # No console (pythonw.exe) means no one to press Enter, and stdin is
        # the devnull stand-in -- input() would just raise EOFError, so skip it.
        if sys.stdin.isatty():
            input("  Press Enter to close.")
        sys.exit(1)


if __name__ == "__main__":
    main()
