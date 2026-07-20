"""SQLite storage for the collection, decks, and cached Scryfall card data."""

import json
import sqlite3
import threading

import paths

DB_PATH = paths.data_dir() / "collection.db"
_local = threading.local()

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
"""


def get_conn():
    """One connection per thread, with dict-like rows."""
    if not hasattr(_local, "conn"):
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return _local.conn


def init_db():
    conn = get_conn()
    conn.executescript(SCHEMA)
    conn.commit()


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
