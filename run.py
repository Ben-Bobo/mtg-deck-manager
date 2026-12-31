#!/usr/bin/env python3
"""Starts the Deck Manager server.

    python run.py                # http://deckmanager.localhost:8000
    python run.py --port 8001    # if 8000 is taken
"""

import argparse
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def main():
    parser = argparse.ArgumentParser(description="Run the Deck Manager server.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-browser", action="store_true",
                        help="Don't open the app on start.")
    args = parser.parse_args()

    try:
        import uvicorn
    except ImportError:
        print("Missing dependencies. Run:  pip install -r requirements.txt")
        sys.exit(1)

    from deckmanager import window

    local = args.host == "127.0.0.1"
    url = window.address(args.port) if local else f"http://{args.host}:{args.port}"
    print(f"\n  Deck Manager is running at {url}")
    print("  Press Ctrl+C to stop.\n")

    if not args.no_browser:
        threading.Thread(target=window.show_when_ready, args=(url, args.port),
                         daemon=True).start()

    uvicorn.run("deckmanager.app:app", host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
