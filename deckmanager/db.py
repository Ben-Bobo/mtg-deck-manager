"""SQLite storage for the collection, decks, and cached Scryfall card data."""

import json
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from deckmanager import paths

DB_NAME = "collection.db"
_local = threading.local()

# Every live connection, so moving the data folder can close them all.
# check_same_thread=False is only there to allow that cross-thread close --
# each connection is still used solely by the thread that opened it.
_conns = []
_conns_lock = threading.Lock()

SCHEMA = """
PRAGMA journal_mode=WAL;

-- Cached Scryfall card data. One row per unique printing.
CREATE TABLE IF NOT EXISTS cards (
    scryfall_id     TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    set_code        TEXT,
    set_name        TEXT,
    collector_number TEXT,
    rarity          TEXT,
    mana_cost       TEXT,
    cmc             REAL,
    type_line       TEXT,
    oracle_text     TEXT,
    power           TEXT,
    toughness       TEXT,
    colors          TEXT,          -- JSON array
    color_identity  TEXT,          -- JSON array
    keywords        TEXT,          -- JSON array
    legalities      TEXT,          -- JSON object
    image_small     TEXT,
    image_normal    TEXT,
    price_usd       TEXT,
    scryfall_uri    TEXT,
    layout          TEXT,
    card_faces      TEXT,          -- JSON array for double-faced cards
    enriched        INTEGER DEFAULT 0,
    enrich_error    TEXT
);

CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name);
CREATE INDEX IF NOT EXISTS idx_cards_enriched ON cards(enriched);

-- Physical copies owned. Keyed by printing + finish + condition + language.
CREATE TABLE IF NOT EXISTS collection_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    scryfall_id     TEXT NOT NULL,
    name            TEXT NOT NULL,
    set_code        TEXT,
    collector_number TEXT,
    foil            TEXT DEFAULT 'normal',
    condition       TEXT,
    language        TEXT DEFAULT 'en',
    quantity        INTEGER NOT NULL DEFAULT 1,
    purchase_price  REAL,
    binder_name     TEXT,
    added           TEXT,
    UNIQUE(scryfall_id, foil, condition, language, binder_name)
);

CREATE INDEX IF NOT EXISTS idx_ci_scryfall ON collection_items(scryfall_id);
CREATE INDEX IF NOT EXISTS idx_ci_name ON collection_items(name);

-- Decklists. `source` distinguishes CSV-derived decks from ones built in the app.
CREATE TABLE IF NOT EXISTS decks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    format      TEXT DEFAULT 'commander',
    source      TEXT DEFAULT 'app',        -- 'manabox' | 'app'
    notes       TEXT DEFAULT '',
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS deck_cards (
    deck_id      INTEGER NOT NULL,
    scryfall_id  TEXT NOT NULL,
    name         TEXT NOT NULL,
    quantity     INTEGER NOT NULL DEFAULT 1,
    is_commander INTEGER DEFAULT 0,
    category     TEXT DEFAULT '',
    PRIMARY KEY (deck_id, scryfall_id),
    FOREIGN KEY (deck_id) REFERENCES decks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_dc_scryfall ON deck_cards(scryfall_id);

-- Snapshots of a decklist, taken before anything rewrites it in bulk. The
-- cards go in as one JSON blob on purpose: this is an undo stack, not a
-- queryable history, so a second join table would buy nothing.
CREATE TABLE IF NOT EXISTS deck_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id     INTEGER NOT NULL,
    label       TEXT,
    card_count  INTEGER NOT NULL DEFAULT 0,
    cards       TEXT NOT NULL,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (deck_id) REFERENCES decks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_dv_deck ON deck_versions(deck_id, id DESC);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Saved Deck Lab conversations.
CREATE TABLE IF NOT EXISTS lab_notes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id    INTEGER,
    title      TEXT,
    prompt     TEXT,
    response   TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    filename   TEXT,
    rows       INTEGER,
    new_cards  INTEGER,
    decks_found INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- Counts changed by hand, so a re-import can put them back. See importer.py.
CREATE TABLE IF NOT EXISTS collection_edits (
    scryfall_id     TEXT NOT NULL,
    foil            TEXT NOT NULL,
    condition       TEXT NOT NULL,
    language        TEXT NOT NULL,
    binder_name     TEXT NOT NULL,
    name            TEXT,
    set_code        TEXT,
    collector_number TEXT,
    purchase_price  REAL,
    added           TEXT,
    base_qty        INTEGER NOT NULL,   -- what the last imported file said
    qty             INTEGER NOT NULL,   -- what the player says
    PRIMARY KEY (scryfall_id, foil, condition, language, binder_name)
);

-- The player's own answer for what a card does. JSON array; see roles.py.
CREATE TABLE IF NOT EXISTS card_roles (
    name  TEXT PRIMARY KEY,
    roles TEXT NOT NULL
);

-- Wanted cards that aren't in any deck. What decks are short of is computed.
CREATE TABLE IF NOT EXISTS wishlist (
    name        TEXT PRIMARY KEY COLLATE NOCASE,
    scryfall_id TEXT,
    quantity    INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

-- One row per printing per day its price moved, not one per refresh.
CREATE TABLE IF NOT EXISTS price_history (
    scryfall_id TEXT NOT NULL,
    day         TEXT NOT NULL,
    usd         TEXT,
    usd_foil    TEXT,
    usd_etched  TEXT,
    PRIMARY KEY (scryfall_id, day)
);

CREATE TABLE IF NOT EXISTS value_history (
    day    TEXT PRIMARY KEY,
    value  REAL NOT NULL,
    copies INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS games (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id    INTEGER NOT NULL,
    played_on  TEXT NOT NULL,
    result     TEXT NOT NULL,          -- 'win' | 'loss' | 'draw'
    opponents  TEXT DEFAULT '',
    notes      TEXT DEFAULT '',
    FOREIGN KEY (deck_id) REFERENCES decks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_games_deck ON games(deck_id, played_on DESC);

-- What friends last shared. `data` is a payload share.clean() has checked.
CREATE TABLE IF NOT EXISTS friends (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    share_id  TEXT NOT NULL UNIQUE,
    name      TEXT NOT NULL,
    data      TEXT NOT NULL,
    shared_at TEXT
);

CREATE TABLE IF NOT EXISTS loans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    friend      TEXT NOT NULL,
    direction   TEXT NOT NULL,         -- 'lent' | 'borrowed'
    name        TEXT NOT NULL,
    scryfall_id TEXT,
    quantity    INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    returned_at TEXT
);

-- Changes a friend suggested for a deck. Each one in `changes` has a status.
CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    uid        TEXT NOT NULL UNIQUE,
    deck_id    INTEGER NOT NULL,
    friend     TEXT NOT NULL,
    note       TEXT DEFAULT '',
    changes    TEXT NOT NULL,
    done       INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (deck_id) REFERENCES decks(id) ON DELETE CASCADE
);

-- A whole table's game. Your own decks in it also get a row in `games`.
CREATE TABLE IF NOT EXISTS matches (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    uid       TEXT NOT NULL UNIQUE,
    played_on TEXT NOT NULL,
    turns     INTEGER,
    minutes   INTEGER,
    notes     TEXT DEFAULT '',
    players   TEXT NOT NULL
);

-- The game being tracked now, if any. Kept here so a refresh can't lose it.
CREATE TABLE IF NOT EXISTS live_game (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS card_tokens (
    scryfall_id TEXT PRIMARY KEY,
    tokens      TEXT NOT NULL
);
"""

# Price of one owned copy (tables ci and c), by its finish. A finish Scryfall
# has no price for borrows the nearest one: foil-only printings have no regular
# price at all, and counting them as free is further off than either guess.
COPY_PRICE = """CAST(CASE LOWER(COALESCE(ci.foil, 'normal'))
    WHEN 'foil' THEN COALESCE(c.price_usd_foil, c.price_usd_etched, c.price_usd)
    WHEN 'etched' THEN COALESCE(c.price_usd_etched, c.price_usd_foil, c.price_usd)
    ELSE COALESCE(c.price_usd, c.price_usd_foil, c.price_usd_etched) END AS REAL)"""

# Price of a printing (table c) when no particular copy is meant.
CARD_PRICE = "CAST(COALESCE(c.price_usd, c.price_usd_foil, c.price_usd_etched) AS REAL)"

# A card in a deck: the cheapest finish you own of it, else the printing's price.
DECK_PRICE = f"""COALESCE((SELECT MIN({COPY_PRICE}) FROM collection_items ci
    WHERE ci.scryfall_id = c.scryfall_id), {CARD_PRICE})"""


def db_path() -> Path:
    """Looked up each time rather than cached, so a folder move takes effect
    without restarting the app."""
    return paths.data_dir() / DB_NAME


def get_conn():
    """One connection per thread, with dict-like rows. A connection opened
    against a previous data folder is dropped and replaced."""
    path = db_path()
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    with _conns_lock:
        _conns.append(conn)
    _local.conn, _local.path = conn, path
    return conn


def close_all():
    """Drop every open connection so the database file can be moved. Threads
    still holding one notice the path changed and reconnect on their next use."""
    with _conns_lock:
        for conn in _conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _conns.clear()
    _local.__dict__.pop("conn", None)
    _local.__dict__.pop("path", None)


def relocate(new_dir):
    """Move the database to another folder and keep serving from there.

    Everything is copied before anything is deleted, so a failure part-way
    leaves the original untouched. A database already sitting in the target is
    adopted rather than overwritten -- that's the "point a second machine at
    the same synced folder" case, and clobbering it would lose real decks.
    """
    target = Path(str(new_dir).strip()).expanduser()
    if not str(target).strip() or str(target) == ".":
        raise ValueError("Give me a folder to move the data to.")
    if not target.is_absolute():
        raise ValueError("Use a full path, starting with a drive letter.")

    source = db_path()
    if target.resolve() == source.parent.resolve():
        return {"path": str(source.parent), "moved": False, "adopted": False}
    if not paths.usable(target):
        raise ValueError(f"Can't write to {target}.")

    close_all()
    dest = target / DB_NAME
    adopted = dest.exists()
    moved = False

    if source.exists() and not adopted:
        copied = []
        try:
            # The -wal and -shm files are normally gone after a clean close;
            # copying them when present keeps an unclean shutdown recoverable.
            for suffix in ("", "-wal", "-shm"):
                src = source.with_name(DB_NAME + suffix)
                if src.exists():
                    shutil.copy2(src, target / (DB_NAME + suffix))
                    copied.append(src)
        except OSError as exc:
            for src in copied:
                (target / src.name).unlink(missing_ok=True)
            init_db()  # carry on where we were
            raise ValueError(f"Couldn't copy the database there: {exc}")

        for src in copied:
            try:
                src.unlink()
            except OSError:
                pass  # a leftover copy is untidy, not broken

        moved = True

    paths.set_data_dir(target)
    init_db()
    return {"path": str(target), "moved": moved, "adopted": adopted}


# Columns added after a release shipped. CREATE TABLE IF NOT EXISTS leaves an
# existing table alone, so a new column has to be added by hand -- and SQLite
# has no ADD COLUMN IF NOT EXISTS, so each one is checked against the table
# first. Adding a column is the only migration shape this app needs: it never
# drops or retypes one, which is what would require rebuilding a table.
NEW_COLUMNS = {
    "cards": [("fetched_at", "TEXT"), ("price_usd_foil", "TEXT"),
              ("price_usd_etched", "TEXT")],
    "decks": [("bracket", "INTEGER")],   # the player's own answer; see brackets.py
    "games": [("match_id", "INTEGER")],  # set when it came from a playgroup game
}

# Stamped into the file so a backup from a newer app can be told apart. Raise it
# when a change would make an older version misread the data.
SCHEMA_VERSION = 1


def _migrate(conn):
    for table, columns in NEW_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db():
    conn = get_conn()
    conn.executescript(SCHEMA)
    _migrate(conn)
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


# Settings holding a credential. They stay on the machine they were typed into.
SECRET_SETTINGS = ("claude_api_key", "gemini_api_key", "local_api_key")

SAFETY_COPIES = 3


def _tables(conn, schema="main"):
    return {r[0] for r in conn.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'")}


def snapshot(target):
    """Write a consistent copy of the live database to `target`."""
    dest = sqlite3.connect(target)
    try:
        get_conn().backup(dest)
    finally:
        dest.close()


def snapshot_without_keys(target):
    """A snapshot that is safe to hand around: the API keys are taken out."""
    snapshot(target)
    dest = sqlite3.connect(target)
    try:
        dest.execute("PRAGMA journal_mode=DELETE")
        dest.executemany("DELETE FROM settings WHERE key = ?",
                         [(k,) for k in SECRET_SETTINGS])
        dest.commit()
        # Deleting only marks the space free; this rewrites the file without it.
        dest.execute("VACUUM")
    finally:
        dest.close()


def inspect_backup(path):
    """Check a file is a backup this version can read, and say what's in it."""
    with open(path, "rb") as f:
        if f.read(16) != b"SQLite format 3\0":
            raise ValueError("That isn't a Deck Manager backup.")
    conn = sqlite3.connect(path)
    try:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("That backup is damaged and can't be read.")
        if not {"cards", "collection_items", "decks", "deck_cards"} <= _tables(conn):
            raise ValueError("That's a database, but not one from Deck Manager.")
        if conn.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION:
            raise ValueError("That backup is from a newer version of Deck Manager. "
                             "Update this one first.")
        return {
            "decks": conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0],
            "copies": conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM collection_items").fetchone()[0],
        }
    except sqlite3.DatabaseError:
        raise ValueError("That backup is damaged and can't be read.") from None
    finally:
        conn.close()


def restore(path):
    """Replace everything here with a backup's contents. Returns the safety copy.

    Rows are copied into the existing tables, in one transaction, rather than
    swapping the file: other threads have it open, and it means a backup from
    before a column existed needs no migrating.
    """
    inspect_backup(path)
    folder = db_path().parent
    safety = folder / f"before-restore-{time.strftime('%Y%m%d-%H%M%S')}.db"
    snapshot(safety)
    for old in sorted(folder.glob("before-restore-*.db"))[:-SAFETY_COPIES]:
        old.unlink(missing_ok=True)

    marks = ",".join("?" * len(SECRET_SETTINGS))
    conn = get_conn()
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("ATTACH DATABASE ? AS src", (str(path),))
    try:
        conn.execute("BEGIN IMMEDIATE")
        theirs = _tables(conn, "src")
        for table in sorted(_tables(conn)):
            # Keys saved here win over any in the file, which older backups had.
            conn.execute(f"DELETE FROM main.{table}" + (
                f" WHERE NOT (key IN ({marks}) AND COALESCE(value, '') != '')"
                if table == "settings" else ""),
                SECRET_SETTINGS if table == "settings" else ())
            if table not in theirs:
                continue
            have = {r["name"] for r in conn.execute(f"PRAGMA src.table_info({table})")}
            columns = ", ".join(r["name"] for r in conn.execute(
                f"PRAGMA main.table_info({table})") if r["name"] in have)
            conn.execute(f"INSERT OR IGNORE INTO main.{table} ({columns}) "
                         f"SELECT {columns} FROM src.{table}")
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        raise ValueError(f"Couldn't restore that backup, so nothing was changed: {exc}") from exc
    finally:
        conn.execute("DETACH DATABASE src")
        conn.execute("PRAGMA foreign_keys=ON")
    return safety


def query(sql, params=()):
    return [dict(r) for r in get_conn().execute(sql, params).fetchall()]


def query_one(sql, params=()):
    row = get_conn().execute(sql, params).fetchone()
    return dict(row) if row else None


def execute(sql, params=()):
    conn = get_conn()
    cur = conn.execute(sql, params)
    conn.commit()
    return cur


def collection_value():
    row = query_one(
        f"""SELECT SUM({COPY_PRICE} * ci.quantity) AS value, SUM(ci.quantity) AS copies
            FROM collection_items ci LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id"""
    )
    return round(row["value"] or 0, 2), row["copies"] or 0


def record_value():
    """Note what the collection is worth today. The day's last call wins."""
    value, copies = collection_value()
    if copies:
        execute(
            """INSERT INTO value_history (day, value, copies)
               VALUES (date('now', 'localtime'), ?, ?)
               ON CONFLICT(day) DO UPDATE SET value = excluded.value,
                                              copies = excluded.copies""",
            (value, copies),
        )


def get_setting(key, default=None):
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def set_setting(key, value):
    execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def jload(raw, fallback):
    """Scryfall JSON columns are stored as text; decode defensively."""
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return fallback
