"""Where things live, whether running from source or from a bundled exe.

PyInstaller unpacks bundled files to a temporary folder that is wiped on exit,
so the database must live somewhere durable and user-writable instead. Keeping
it out of the program folder also means the exe can sit in a synced folder
(OneDrive, Dropbox) and be replaced on update without touching anyone's data.

The data folder can also be moved. config.json records where it went, and that
file always stays in the default location -- it's the one spot we can look
without already knowing the answer.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

VERSION = "1.7.1"

# Set this to a URL serving a JSON file like {"version": "1.3.0", "url": "..."}
# to have the app tell people when a newer build is available. Empty disables it.
UPDATE_MANIFEST_URL = ""

FROZEN = getattr(sys, "frozen", False)

# Resolved once and reused; set_data_dir() clears it. _note carries the reason
# when a configured folder was skipped, so the UI can say why.
_resolved = None
_note = None


def resource_dir() -> Path:
    """Read-only files shipped with the app (the static folder)."""
    if FROZEN:
        # PyInstaller sets _MEIPASS to the temporary unpack location.
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).parent


def default_data_dir() -> Path:
    """Where the database lives unless someone moved it."""
    if FROZEN:
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        return base / "DeckManager"
    return Path(__file__).parent / "data"


def config_file() -> Path:
    return default_data_dir() / "config.json"


def env_override():
    """DECKMANAGER_DATA wins over everything and can't be changed from the UI."""
    raw = os.environ.get("DECKMANAGER_DATA")
    return Path(raw).expanduser() if raw else None


def _configured():
    try:
        raw = json.loads(config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = (raw or {}).get("data_dir")
    return Path(value).expanduser() if value else None


def usable(path: Path) -> bool:
    """Can we actually create and write files there? An external drive that
    went away and a folder owned by someone else both fail here."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """Durable, writable, per-user location for the database."""
    global _resolved, _note
    if _resolved is not None:
        return _resolved

    chosen = env_override() or _configured()
    if chosen and usable(chosen):
        _resolved, _note = chosen, None
    else:
        # Never refuse to start over a missing drive -- fall back to the
        # default folder and let the Settings panel explain what happened.
        if chosen:
            _note = f"{chosen} isn't writable right now, so the default folder is in use."
        _resolved = default_data_dir()
        _resolved.mkdir(parents=True, exist_ok=True)
    return _resolved


def note():
    """Why the data folder isn't the configured one, if it isn't."""
    data_dir()
    return _note


def set_data_dir(path) -> Path:
    """Record a new home for the data and use it from here on. Moving the
    database file itself is db.relocate()'s job."""
    global _resolved, _note
    path = Path(str(path)).expanduser()
    if not usable(path):
        raise ValueError(f"Can't write to {path}.")

    default = default_data_dir()
    default.mkdir(parents=True, exist_ok=True)
    # An empty config means "wherever the default is", which keeps working if
    # the app later moves to another machine or another user account.
    payload = {} if path == default else {"data_dir": str(path)}
    config_file().write_text(json.dumps(payload, indent=2), encoding="utf-8")

    _resolved, _note = path, None
    return path


def static_dir() -> Path:
    return resource_dir() / "static"


def reveal(path) -> bool:
    """Open a folder in the desktop file manager. Best effort."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606 - Explorer, not a shell command
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:  # noqa: BLE001 - no file manager is not an error worth raising
        return False
