"""Settings, the data folder, backup and restore."""

import shutil
import tempfile
import time
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from deckmanager import db, paths
from deckmanager.cards import scryfall

router = APIRouter()


@router.get("/api/backup")
def backup_db():
    """Download a consistent copy of the whole database.

    Copying the file directly is not safe while the app is running: with WAL
    journalling the newest committed pages can still be in collection.db-wal,
    so a plain copy can arrive missing the last changes. SQLite's own backup
    API takes a proper snapshot of a live database, so that is what gets sent.
    API keys are left out: a backup is a file people email and sync.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(tempfile.gettempdir()) / f"DeckManager-{stamp}.db"

    db.snapshot_without_keys(target)
    return FileResponse(
        target,
        filename=f"DeckManager-{stamp}.db",
        media_type="application/octet-stream",
        # The temp copy exists only to be sent; drop it once it has been.
        background=BackgroundTask(lambda: target.unlink(missing_ok=True)),
    )


@router.post("/api/backup/restore")
def restore_db(file: UploadFile = File(...), confirm: bool = False):
    """Load a downloaded backup. Without `confirm` it is only described, so the
    page can show what is about to replace what."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "backup.db"
        with path.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        try:
            found = db.inspect_backup(path)
            if not confirm:
                return {"backup": found, "current": {
                    "decks": db.query_one("SELECT COUNT(*) AS n FROM decks")["n"],
                    "copies": db.collection_value()[1]}}
            if scryfall.progress["running"]:
                raise HTTPException(409, "Card details are still being looked up. "
                                         "Try again when that finishes.")
            safety = db.restore(path)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    scryfall.backfill_foil_prices()
    return {**found, "safety_copy": str(safety)}


def storage_info():
    db_file = db.db_path()
    current = paths.data_dir()
    return {
        "path": str(current),
        "default_path": str(paths.default_data_dir()),
        "is_default": current == paths.default_data_dir(),
        "db_bytes": db_file.stat().st_size if db_file.exists() else 0,
        "locked": paths.env_override() is not None,
        "note": paths.note(),
        "version": paths.VERSION,
    }


@router.get("/api/storage")
def get_storage():
    return storage_info()


@router.post("/api/storage")
def set_storage(payload: dict):
    """Move the data folder. DECKMANAGER_DATA, if set, is the last word."""
    if paths.env_override() is not None:
        raise HTTPException(400, "DECKMANAGER_DATA is set, so the folder is fixed.")
    try:
        result = db.relocate(payload.get("path", ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {**storage_info(), **result}


@router.post("/api/storage/open")
def open_storage():
    if not paths.reveal(paths.data_dir()):
        raise HTTPException(400, "Couldn't open a file manager from here.")
    return {"ok": True}


# For db.SECRET_SETTINGS the value is never sent back to the page: the
# form reports whether one is stored and replaces it only when something new is
# typed in, so a reload can't quietly echo the key into the DOM.

@router.get("/api/settings")
def get_settings():
    values = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM settings")}
    for key in db.SECRET_SETTINGS:
        values[f"{key}_set"] = bool(values.pop(key, None))
    return values


@router.post("/api/settings")
def save_settings(payload: dict):
    for key, value in payload.items():
        db.set_setting(key, value)
    return {"ok": True}


@router.post("/api/reset")
def reset_all():
    """Empty every table but keep the file and schema in place."""
    for table in ("games", "deck_versions", "deck_cards", "decks", "collection_items",
                  "collection_edits", "wishlist", "card_roles", "price_history",
                  "value_history", "cards", "lab_notes", "import_log", "friends", "loans",
                  "feedback", "matches", "live_game", "card_tokens"):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM sqlite_sequence")
    return {"ok": True}
