"""Where things live, whether running from source or from a bundled exe.

PyInstaller unpacks bundled files to a temporary folder that is wiped on exit,
so the database must live somewhere durable and user-writable instead. Keeping
it out of the program folder also means the exe can sit in a synced folder
(OneDrive, Dropbox) and be replaced on update without touching anyone's data.
"""

import os
import sys
from pathlib import Path

VERSION = "1.2.2"

# Set this to a URL serving a JSON file like {"version": "1.3.0", "url": "..."}
# to have the app tell people when a newer build is available. Empty disables it.
UPDATE_MANIFEST_URL = ""

FROZEN = getattr(sys, "frozen", False)


def resource_dir() -> Path:
    """Read-only files shipped with the app (the static folder)."""
    if FROZEN:
        # PyInstaller sets _MEIPASS to the temporary unpack location.
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).parent


def data_dir() -> Path:
    """Durable, writable, per-user location for the database."""
    override = os.environ.get("DECKMANAGER_DATA")
    if override:
        path = Path(override)
    elif FROZEN:
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        path = base / "DeckManager"
    else:
        path = Path(__file__).parent / "data"

    path.mkdir(parents=True, exist_ok=True)
    return path


def static_dir() -> Path:
    return resource_dir() / "static"
