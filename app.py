"""Local web server for the MTG collection and deck manager."""

import asyncio
import csv
import io
import json
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

import brackets
import combos
import db
import importer
import lab
import paths
import play
import report
import roles
import rules
import scryfall
import share
import tokens
import updates

BASE = Path(__file__).parent
app = FastAPI(title="Deck Manager")

# A maybeboard card is a candidate, not part of the deck. It lives in the same
# table so it keeps its printing and quantity, but it is excluded everywhere
# the question is "what is in this deck": size, stats, legality, exports, the
# buy list, and which copies you have committed. One spelling, used by every
# query that has to make that distinction.
MAYBE = "maybe"
NOT_MAYBE = "COALESCE(dc.category, '') != 'maybe'"
NOT_MAYBE_BARE = "COALESCE(category, '') != 'maybe'"


@app.exception_handler(httpx.HTTPError)
def offline(request: Request, exc: httpx.HTTPError):
    """Scryfall being unreachable is a normal day, not a server error."""
    return JSONResponse({"detail": "Couldn't reach Scryfall. Check your connection."}, 502)


@app.on_event("startup")
def startup():
    db.init_db()
    scryfall.backfill_foil_prices()


# ---------------------------------------------------------------- collection

@app.post("/api/import")
async def import_csv(file: UploadFile = File(...), mode: str = ""):
    """Read a card file. `mode` is replace, add, or deck.

    A ManaBox export is known to be the whole collection, so it replaces by
    default. Anything else might be a decklist or one box of cards, so without
    a mode it is only described, and the page asks what it's for.
    """
    raw = await file.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    # Matching names can take a few Scryfall calls; keep those off the event loop.
    return await run_in_threadpool(_import_file, text, file.filename or "upload.csv", mode)


def _free_name(base):
    """A deck name nothing else has, numbering it if need be."""
    name, n = base, 2
    while db.query_one("SELECT 1 FROM decks WHERE name = ?", (name,)):
        name, n = f"{base} ({n})", n + 1
    return name


def _import_file(text, filename, mode):
    kind, rows, error = importer.parse_file(text, filename)
    if error:
        raise HTTPException(400, error)
    if mode not in ("", "replace", "add", "deck"):
        raise HTTPException(400, "Unknown import mode.")

    if not mode:
        if kind != "ManaBox":
            return {"needs_choice": True, "format": kind, "rows": len(rows),
                    "copies": sum(r["quantity"] for r in rows)}
        mode = "replace"

    if mode == "deck":
        name = _free_name(Path(filename).stem or "Imported deck")
        deck_id = create_deck(DeckIn(name=name))["id"]
        return {"deck_id": deck_id, "deck_name": name, "format": kind,
                **_add_entries(deck_id, rows)}

    try:
        unmatched = scryfall.resolve(rows)
    except httpx.HTTPError:
        raise HTTPException(
            502, "Couldn't reach Scryfall to identify those cards. Nothing was changed."
        ) from None
    rows = [r for r in rows if r["scryfall_id"]]
    if not rows:
        raise HTTPException(400, "Scryfall didn't recognise any of those cards.")

    result = importer.import_rows(rows, filename, mode, decks=kind == "ManaBox")
    scryfall.enrich_all()
    return {**result, "format": kind, "mode": mode, "unmatched": unmatched}


class CopiesIn(BaseModel):
    scryfall_id: str
    foil: str = "normal"
    condition: str = ""
    language: str = "en"
    binder_name: str = importer.APP_BINDER
    quantity: int = 1


def _edit_copies(payload: CopiesIn, **change):
    card = scryfall.fetch(payload.scryfall_id) or db.query_one(
        "SELECT * FROM cards WHERE scryfall_id = ?", (payload.scryfall_id,))
    if not card:
        raise HTTPException(404, "Scryfall doesn't know that printing.")
    conn = db.get_conn()
    row = {
        **payload.model_dump(exclude={"quantity"}),
        "name": card["name"], "set_code": card["set_code"],
        "collector_number": card["collector_number"], "purchase_price": None,
        "added": time.strftime("%Y-%m-%d"),
    }
    try:
        left = importer.edit_copies(conn, row, **change)
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return {"ok": True, "name": card["name"], "quantity": left}


@app.post("/api/collection/cards")
def add_copies(payload: CopiesIn):
    """Add copies you own on top of what's there."""
    if payload.quantity < 1:
        raise HTTPException(400, "Add at least one copy.")
    return _edit_copies(payload, add=payload.quantity)


@app.patch("/api/collection/cards")
def set_copies(payload: CopiesIn):
    """Set how many copies of one printing, finish and binder you own."""
    return _edit_copies(payload, quantity=max(0, payload.quantity))


@app.get("/api/cardnames")
def card_names(q: str = ""):
    """Card names for a partial query, from Scryfall or the cache if offline."""
    q = q.strip()
    if len(q) < 2:
        return []
    try:
        names = scryfall.autocomplete(q)
    except httpx.HTTPError:
        names = []
    return names or [r["name"] for r in db.query(
        "SELECT DISTINCT name FROM cards WHERE name LIKE ? ORDER BY name LIMIT 20",
        (f"%{q}%",))]


@app.get("/api/printings")
def card_printings(name: str):
    try:
        return scryfall.printings(name)
    except httpx.HTTPError:
        raise HTTPException(502, "Couldn't reach Scryfall for the printings.") from None


@app.get("/api/collection")
def collection(q: str = "", color: str = "", type_filter: str = "",
               deck: str = "", unassigned: bool = False,
               sort: str = "name", limit: int = 200, offset: int = 0):
    where, params = ["1=1"], []

    if q:
        where.append("(c.name LIKE ? OR c.type_line LIKE ? OR c.oracle_text LIKE ?)")
        params += [f"%{q}%"] * 3
    if type_filter:
        where.append("c.type_line LIKE ?")
        params.append(f"%{type_filter}%")
    if color:
        # Match any of the requested colors within the card's identity.
        clauses = [f"c.color_identity LIKE '%\"{ch}\"%'" for ch in color if ch in "WUBRG"]
        if "C" in color:
            clauses.append("c.color_identity = '[]'")
        if clauses:
            where.append("(" + " OR ".join(clauses) + ")")

    in_deck = f"""SELECT 1 FROM deck_cards dc
                  WHERE dc.scryfall_id = c.scryfall_id AND {NOT_MAYBE}"""
    # In the query rather than after it: filtering a page that has already been
    # cut to size would hide every match past the first page.
    if unassigned:
        where.append(f"NOT EXISTS ({in_deck})")
    if deck.isdigit():
        where.append(f"EXISTS ({in_deck} AND dc.deck_id = ?)")
        params.append(int(deck))

    order = {
        "name": "c.name",
        "cmc": "c.cmc, c.name",
        "quantity": "owned DESC, c.name",
        "price": f"MAX({db.COPY_PRICE}) DESC, c.name",
    }.get(sort, "c.name")

    sql = f"""
        SELECT c.scryfall_id, c.name, c.set_code, c.rarity, c.mana_cost, c.cmc,
               c.type_line, c.oracle_text, c.color_identity, c.image_small,
               c.price_usd, c.enriched,
               SUM(ci.quantity) AS owned
        FROM collection_items ci
        JOIN cards c ON c.scryfall_id = ci.scryfall_id
        WHERE {' AND '.join(where)}
        GROUP BY c.scryfall_id
        ORDER BY {order}
        LIMIT ? OFFSET ?
    """
    rows = db.query(sql, (*params, limit, offset))

    # Attach every deck each printing appears in.
    assignments = db.query(
        f"""SELECT dc.scryfall_id, d.id AS deck_id, d.name AS deck_name, dc.quantity
            FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
            WHERE {NOT_MAYBE}"""
    )
    by_card = {}
    for a in assignments:
        by_card.setdefault(a["scryfall_id"], []).append(a)

    out = []
    for row in rows:
        row["color_identity"] = db.jload(row["color_identity"], [])
        row["decks"] = by_card.get(row["scryfall_id"], [])
        row["assigned"] = sum(d["quantity"] for d in row["decks"])
        row["free"] = max(0, (row["owned"] or 0) - row["assigned"])
        out.append(row)

    totals = db.query_one(
        """SELECT COUNT(DISTINCT scryfall_id) AS printings,
                  SUM(quantity) AS copies FROM collection_items"""
    )
    return {"cards": out, "totals": totals}


@app.get("/api/card/{scryfall_id}")
def card_detail(scryfall_id: str):
    card = db.query_one("SELECT * FROM cards WHERE scryfall_id = ?", (scryfall_id,))
    if not card:
        raise HTTPException(404, "No card with that id.")
    for key in ("colors", "color_identity", "keywords"):
        card[key] = db.jload(card.get(key), [])
    card["legalities"] = db.jload(card.get("legalities"), {})
    card["copies"] = db.query(
        f"""SELECT ci.foil, ci.condition, ci.language, ci.quantity, ci.binder_name,
                   {db.COPY_PRICE} AS price
            FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
            WHERE ci.scryfall_id = ?""",
        (scryfall_id,),
    )
    card["price"] = db.query_one(
        f"SELECT {db.CARD_PRICE} AS p FROM cards c WHERE scryfall_id = ?", (scryfall_id,)
    )["p"]
    card["roles"] = roles.roles_for(card)
    card["roles_saved"] = card["name"] in roles.overrides()
    card["decks"] = db.query(
        """SELECT d.id, d.name, dc.quantity, dc.is_commander,
                  COALESCE(dc.category, '') AS category
           FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
           WHERE dc.scryfall_id = ?""",
        (scryfall_id,),
    )
    return card


# --------------------------------------------------------------------- decks

class DeckIn(BaseModel):
    name: str
    format: str = "commander"
    notes: str = ""


class DeckPatch(BaseModel):
    name: str | None = None
    notes: str | None = None
    format: str | None = None
    # The bracket the player says it is, 1 to 5. 0 clears it.
    bracket: int | None = None


class CardIn(BaseModel):
    scryfall_id: str | None = None
    name: str | None = None
    # None, not 1: update_card tests `is not None` to decide whether to touch
    # the quantity, so a default of 1 would make every PATCH that meant to set
    # something else -- the maybeboard flag, the commander -- silently reset
    # the count to a single copy.
    quantity: int | None = None
    is_commander: bool | None = None
    category: str | None = None


# Scryfall serves every crop of a printing from one path with only the size
# segment swapped: .../normal/front/a/b/id.jpg -> .../art_crop/front/a/b/id.jpg.
# art_crop is the illustration alone, with no frame or text box, which is what
# the deck tiles want behind their titles. Nothing caches that URL, so it is
# derived here; the tiles fall back to the card image and then to no background
# at all, so a change in Scryfall's layout costs a backdrop, not a deck list.
def _art_crop(*urls):
    for url in urls:
        for size in ("/normal/", "/small/", "/large/"):
            if url and size in url:
                return url.replace(size, "/art_crop/", 1)
    return None


@app.get("/api/decks")
def list_decks():
    decks = db.query(
        f"""SELECT d.*,
                   (SELECT COALESCE(SUM(dc.quantity), 0) FROM deck_cards dc
                    WHERE dc.deck_id = d.id AND {NOT_MAYBE}) AS card_count,
                   (SELECT COALESCE(SUM(dc.quantity), 0) FROM deck_cards dc
                    WHERE dc.deck_id = d.id AND NOT ({NOT_MAYBE})) AS maybe_count,
                   (SELECT COUNT(*) FROM games g
                    WHERE g.deck_id = d.id AND g.result = 'win') AS wins,
                   (SELECT COUNT(*) FROM games g
                    WHERE g.deck_id = d.id AND g.result = 'loss') AS losses
            FROM decks d ORDER BY d.name"""
    )
    for deck in decks:
        leaders = rules.commanders(deck["id"])
        first = leaders[0] if leaders else None
        deck["commander"] = " & ".join(c["name"] for c in leaders) or None
        deck["commander_art"] = first["image_small"] if first else None
        deck["commander_art_crop"] = _art_crop(
            first["image_normal"], first["image_small"]
        ) if first else None
        deck["color_identity"] = rules.identity_of(leaders)
    return decks


@app.post("/api/decks")
def create_deck(payload: DeckIn):
    existing = db.query_one("SELECT id FROM decks WHERE name = ?", (payload.name,))
    if existing:
        raise HTTPException(400, f"A deck named \"{payload.name}\" already exists.")
    cur = db.execute(
        "INSERT INTO decks (name, format, notes, source) VALUES (?,?,?,'app')",
        (payload.name, payload.format, payload.notes),
    )
    return {"id": cur.lastrowid}


@app.get("/api/decks/{deck_id}")
def get_deck(deck_id: int):
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")

    cards = db.query(
        f"""SELECT dc.scryfall_id, dc.quantity, dc.is_commander, dc.category,
                  COALESCE(c.name, dc.name) AS name,
                  c.mana_cost, c.cmc, c.type_line, c.oracle_text, c.rarity,
                  c.color_identity, c.image_small, c.image_normal,
                  {db.DECK_PRICE} AS price,
                  c.power, c.toughness, c.enriched,
                  (SELECT COALESCE(SUM(quantity),0) FROM collection_items ci
                   WHERE ci.scryfall_id = dc.scryfall_id) AS owned
           FROM deck_cards dc
           LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ?
           ORDER BY dc.is_commander DESC, c.cmc, name""",
        (deck_id,),
    )

    for card in cards:
        card["color_identity"] = db.jload(card["color_identity"], [])
        # Flag cards this deck shares with another deck.
        card["also_in"] = db.query(
            f"""SELECT d.name, d.id FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
                WHERE dc.scryfall_id = ? AND dc.deck_id != ? AND {NOT_MAYBE}""",
            (card["scryfall_id"], deck_id),
        )

    # The maybeboard travels with the deck but is counted separately -- the
    # stats, the 100-card target and the legality check are all about the deck.
    deck["cards"] = [c for c in cards if (c.get("category") or "") != MAYBE]
    deck["maybeboard"] = [c for c in cards if (c.get("category") or "") == MAYBE]
    deck["stats"] = _stats(deck["cards"])
    deck["roles"] = roles.tally(deck["cards"])
    return deck


def _stats(cards):
    curve, types, colors = {}, {}, {"W": 0, "U": 0, "B": 0, "R": 0, "G": 0, "C": 0}
    total = value = 0
    lands = 0

    for card in cards:
        qty = card["quantity"]
        total += qty
        type_line = card.get("type_line") or ""

        if "Land" in type_line:
            lands += qty
        else:
            slot = int(card.get("cmc") or 0)
            slot = min(slot, 7)
            curve[slot] = curve.get(slot, 0) + qty

        primary = "Other"
        for candidate in ("Creature", "Instant", "Sorcery", "Artifact",
                          "Enchantment", "Planeswalker", "Battle", "Land"):
            if candidate in type_line:
                primary = candidate
                break
        types[primary] = types.get(primary, 0) + qty

        identity = card.get("color_identity") or []
        if not identity:
            colors["C"] += qty
        for ch in identity:
            if ch in colors:
                colors[ch] += qty

        value += (card.get("price") or 0) * qty

    nonland = [c for c in cards if "Land" not in (c.get("type_line") or "")]
    weighted = sum((c.get("cmc") or 0) * c["quantity"] for c in nonland)
    count = sum(c["quantity"] for c in nonland)

    return {
        "total": total,
        "lands": lands,
        "curve": curve,
        "types": types,
        "colors": colors,
        "value": round(value, 2),
        "avg_cmc": round(weighted / count, 2) if count else 0,
    }


@app.patch("/api/decks/{deck_id}")
def update_deck(deck_id: int, payload: DeckPatch):
    fields, params = [], []
    for key in ("name", "notes", "format"):
        val = getattr(payload, key)
        if val is not None:
            fields.append(f"{key} = ?")
            params.append(val)
    if payload.bracket is not None:
        if payload.bracket not in range(6):
            raise HTTPException(400, "Brackets run from 1 to 5.")
        fields.append("bracket = ?")
        params.append(payload.bracket or None)
    if not fields:
        return {"ok": True}
    fields.append("updated_at = CURRENT_TIMESTAMP")
    params.append(deck_id)
    db.execute(f"UPDATE decks SET {', '.join(fields)} WHERE id = ?", params)
    return {"ok": True}


@app.delete("/api/decks/{deck_id}")
def delete_deck(deck_id: int):
    db.execute("DELETE FROM decks WHERE id = ?", (deck_id,))
    return {"ok": True}


@app.post("/api/decks/{deck_id}/copy")
def copy_deck(deck_id: int):
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")

    name = f"{deck['name']} (copy)"
    n = 2
    while db.query_one("SELECT 1 FROM decks WHERE name = ?", (name,)):
        name = f"{deck['name']} (copy {n})"
        n += 1

    cur = db.execute(
        "INSERT INTO decks (name, format, notes, bracket, source) VALUES (?,?,?,?,'app')",
        (name, deck["format"], deck["notes"], deck["bracket"]),
    )
    new_id = cur.lastrowid
    db.execute(
        """INSERT INTO deck_cards (deck_id, scryfall_id, name, quantity,
                                   is_commander, category)
           SELECT ?, scryfall_id, name, quantity, is_commander, category
           FROM deck_cards WHERE deck_id = ?""",
        (new_id, deck_id),
    )
    return {"id": new_id, "name": name}


# How many snapshots to keep per deck. Enough to walk back a bad session,
# few enough that the database doesn't grow a history nobody reads.
KEEP_VERSIONS = 12


def snapshot_deck(deck_id, label):
    """Record the current decklist so a bulk change can be undone.

    Called before anything that rewrites many rows at once -- applying Deck Lab
    suggestions, pasting a list, restoring an older version. Single-card edits
    aren't snapshotted: they're already one click to reverse, and snapshotting
    each one would push the useful versions off the end of the list.
    """
    cards = db.query(
        """SELECT scryfall_id, name, quantity, is_commander,
                  COALESCE(category, '') AS category
           FROM deck_cards WHERE deck_id = ?""",
        (deck_id,),
    )
    if not cards:
        # Nothing to go back to; don't spend a slot recording an empty deck.
        return None

    cur = db.execute(
        "INSERT INTO deck_versions (deck_id, label, card_count, cards) VALUES (?,?,?,?)",
        (deck_id, label, sum(c["quantity"] for c in cards), json.dumps(cards)),
    )
    db.execute(
        """DELETE FROM deck_versions
           WHERE deck_id = ? AND id NOT IN (
             SELECT id FROM deck_versions WHERE deck_id = ? ORDER BY id DESC LIMIT ?
           )""",
        (deck_id, deck_id, KEEP_VERSIONS),
    )
    return cur.lastrowid


@app.get("/api/decks/{deck_id}/versions")
def list_versions(deck_id: int):
    return db.query(
        """SELECT id, label, card_count, created_at FROM deck_versions
           WHERE deck_id = ? ORDER BY id DESC""",
        (deck_id,),
    )


@app.post("/api/decks/{deck_id}/versions")
def save_version(deck_id: int, payload: dict | None = None):
    """Keep a checkpoint of the deck as it stands right now."""
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")
    label = ((payload or {}).get("label") or "").strip() or "manual checkpoint"
    version_id = snapshot_deck(deck_id, label)
    if version_id is None:
        raise HTTPException(400, "This deck is empty, so there's nothing to save.")
    return {"id": version_id}


@app.post("/api/decks/{deck_id}/versions/{version_id}/restore")
def restore_version(deck_id: int, version_id: int):
    row = db.query_one(
        "SELECT * FROM deck_versions WHERE id = ? AND deck_id = ?",
        (version_id, deck_id),
    )
    if not row:
        raise HTTPException(404, "No such version of this deck.")

    # Restoring is itself a bulk rewrite, so snapshot first: picking the wrong
    # version would otherwise be the one change with no way back from it.
    snapshot_deck(deck_id, "before restore")

    cards = db.jload(row["cards"], [])
    db.execute("DELETE FROM deck_cards WHERE deck_id = ?", (deck_id,))
    for card in cards:
        db.execute(
            """INSERT INTO deck_cards (deck_id, scryfall_id, name, quantity,
                                       is_commander, category)
               VALUES (?,?,?,?,?,?)""",
            (deck_id, card["scryfall_id"], card["name"], card["quantity"],
             card.get("is_commander") or 0, card.get("category") or ""),
        )
    db.execute("UPDATE decks SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
               (deck_id,))
    return {"restored": len(cards), "label": row["label"]}


@app.delete("/api/decks/{deck_id}/versions/{version_id}")
def delete_version(deck_id: int, version_id: int):
    db.execute("DELETE FROM deck_versions WHERE id = ? AND deck_id = ?",
               (version_id, deck_id))
    return {"ok": True}


@app.post("/api/decks/{deck_id}/cards")
def add_card(deck_id: int, payload: CardIn):
    scryfall_id = payload.scryfall_id
    name = payload.name

    if not scryfall_id and name:
        # Prefer a printing you own whose copies aren't already committed to
        # another deck, so pasting a list grabs a free copy instead of piling
        # onto an over-assigned one. "free" can go negative if every copy is
        # spoken for; the least-committed printing still wins.
        front = name.split(" // ")[0]
        owned = db.query_one(
            """SELECT c.scryfall_id, c.name,
                      SUM(ci.quantity) AS owned,
                      SUM(ci.quantity) - COALESCE(
                        (SELECT SUM(dc.quantity) FROM deck_cards dc
                         WHERE dc.scryfall_id = c.scryfall_id
                           AND COALESCE(dc.category, '') != 'maybe'), 0) AS free
               FROM cards c
               JOIN collection_items ci ON ci.scryfall_id = c.scryfall_id
               WHERE c.name = ? COLLATE NOCASE
                  OR SUBSTR(c.name, 1, LENGTH(?) + 4) = ? || ' // ' COLLATE NOCASE
               GROUP BY c.scryfall_id
               ORDER BY free DESC, owned DESC LIMIT 1""",
            (name, front, front),
        )
        # Not owned, but we may already have this card cached from a prior
        # lookup — use that before spending a (rate-limited) Scryfall call.
        known = owned or scryfall.cached_printing(name)
        if known:
            scryfall_id, name = known["scryfall_id"], known["name"]
        else:
            card = scryfall.search_by_name(name)
            if not card:
                raise HTTPException(404, f"Scryfall has no card called \"{name}\".")
            scryfall_id, name = card["id"], card["name"]

    if not scryfall_id:
        raise HTTPException(400, "Give either a card name or a Scryfall id.")

    if not name:
        found = db.query_one("SELECT name FROM cards WHERE scryfall_id = ?",
                             (scryfall_id,))
        name = found["name"] if found else "Unknown"

    db.execute(
        """INSERT INTO deck_cards (deck_id, scryfall_id, name, quantity, category)
           VALUES (?,?,?,?,?)
           ON CONFLICT(deck_id, scryfall_id) DO UPDATE SET
             quantity = quantity + excluded.quantity""",
        (deck_id, scryfall_id, name, payload.quantity or 1, payload.category or ""),
    )
    if payload.is_commander:
        rules.set_commander(deck_id, scryfall_id)
    db.execute("UPDATE decks SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
               (deck_id,))
    return {"ok": True, "scryfall_id": scryfall_id, "name": name}


@app.patch("/api/decks/{deck_id}/cards/{scryfall_id}")
def update_card(deck_id: int, scryfall_id: str, payload: CardIn):
    if payload.is_commander is not None:
        rules.set_commander(deck_id, scryfall_id, payload.is_commander)
    if payload.quantity is not None:
        if payload.quantity <= 0:
            db.execute(
                "DELETE FROM deck_cards WHERE deck_id = ? AND scryfall_id = ?",
                (deck_id, scryfall_id),
            )
        else:
            db.execute(
                """UPDATE deck_cards SET quantity = ?
                   WHERE deck_id = ? AND scryfall_id = ?""",
                (payload.quantity, deck_id, scryfall_id),
            )
    if payload.category is not None:
        # '' puts a card in the deck, 'maybe' moves it to the maybeboard.
        db.execute(
            "UPDATE deck_cards SET category = ? WHERE deck_id = ? AND scryfall_id = ?",
            (payload.category, deck_id, scryfall_id),
        )
    db.execute("UPDATE decks SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
               (deck_id,))
    return {"ok": True}


@app.delete("/api/decks/{deck_id}/cards/{scryfall_id}")
def remove_card(deck_id: int, scryfall_id: str):
    db.execute("DELETE FROM deck_cards WHERE deck_id = ? AND scryfall_id = ?",
               (deck_id, scryfall_id))
    return {"ok": True}


class BulkIn(BaseModel):
    text: str
    replace: bool = False


def _add_entries(deck_id, entries):
    """Put parsed list entries into a deck, reporting what didn't make it."""
    # Look unknown names up in batches first; one at a time, a pasted hundred
    # cards means a hundred paced requests. Offline, the loop below still finds
    # whatever is cached and reports the rest.
    found = [dict(e) for e in entries]
    try:
        scryfall.resolve(found)
    except httpx.HTTPError:
        pass

    owned = {r["scryfall_id"] for r in
             db.query("SELECT DISTINCT scryfall_id FROM collection_items")}
    added, skipped, leaders = [], [], []
    cards_added = maybe = 0
    for entry, match in zip(entries, found):
        name, qty = entry["name"], entry["quantity"]
        exact = match.get("scryfall_id") or None
        # The printing the list names, if you own it or it named one; otherwise
        # leave the choice to add_card, which prefers a copy you have free.
        if exact and exact not in owned:
            mine = db.query_one(
                """SELECT 1 FROM collection_items ci JOIN cards c USING (scryfall_id)
                   WHERE c.name = ? COLLATE NOCASE""", (match["name"],))
            if mine:
                exact = None
        elif not entry.get("set_code"):
            exact = None
        aside = entry["section"] == "maybe"
        try:
            result = add_card(deck_id, CardIn(
                name=match["name"], scryfall_id=exact, quantity=qty,
                category="maybe" if aside else ""))
        except HTTPException as exc:
            skipped.append(f"{name}: {exc.detail}")
            continue
        except httpx.HTTPError:
            skipped.append(f"{name}: couldn't reach Scryfall")
            continue
        added.append(f"{qty}x {result['name']}")
        cards_added += qty
        maybe += qty if aside else 0
        if entry["section"] == "commander":
            leaders.append(result["scryfall_id"])

    if leaders:
        db.execute("UPDATE deck_cards SET is_commander = 0 WHERE deck_id = ?", (deck_id,))
        for scryfall_id in leaders[:2]:
            rules.set_commander(deck_id, scryfall_id, force=True)

    # Lines and cards differ whenever a line carries a count ("6 Forest"), so
    # report both -- "88 of 88 lines" reads like a shortfall next to a 100-card
    # deck when nothing was actually missed.
    return {
        "added": added,
        "skipped": skipped,
        "total": len(entries),
        "cards": cards_added,
        "maybe": maybe,
        "total_cards": sum(e["quantity"] for e in entries),
    }


@app.post("/api/decks/{deck_id}/bulk")
def bulk_add(deck_id: int, payload: BulkIn):
    """Add a whole pasted decklist at once."""
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")

    entries = importer.parse_decklist(payload.text)
    if not entries:
        raise HTTPException(400, "Couldn't find any card lines in that text.")

    snapshot_deck(deck_id, "before pasted list" + (" (replace)" if payload.replace else ""))

    if payload.replace:
        db.execute("DELETE FROM deck_cards WHERE deck_id = ?", (deck_id,))

    return _add_entries(deck_id, entries)


@app.get("/api/collection/export")
def export_collection():
    """Every physical copy as CSV, in the column order ManaBox exports.

    Matching that shape means the file can be imported straight back into this
    app. Binder Type isn't stored per item, so it's reconstructed from the
    decks that came from binders -- without it a re-import would land the whole
    collection in one undifferentiated pile.
    """
    deck_binders = {
        r["name"] for r in db.query("SELECT name FROM decks WHERE source = 'manabox'")
    }
    rows = db.query(
        """SELECT ci.binder_name, ci.name, ci.set_code, ci.collector_number,
                  ci.foil, ci.quantity, ci.scryfall_id, ci.purchase_price,
                  ci.condition, ci.language, ci.added, c.rarity
           FROM collection_items ci
           LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id
           ORDER BY ci.binder_name, ci.name"""
    )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([
        "Binder Name", "Binder Type", "Name", "Set code", "Collector number",
        "Foil", "Rarity", "Quantity", "Scryfall ID", "Purchase price",
        "Condition", "Language", "Added",
    ])
    for r in rows:
        binder = r["binder_name"] or "Unsorted"
        writer.writerow([
            binder,
            "deck" if binder in deck_binders else "",
            r["name"],
            r["set_code"] or "",
            r["collector_number"] or "",
            r["foil"] or "normal",
            r["rarity"] or "",
            r["quantity"],
            r["scryfall_id"],
            "" if r["purchase_price"] is None else r["purchase_price"],
            r["condition"] or "",
            r["language"] or "en",
            r["added"] or "",
        ])

    stamp = time.strftime("%Y%m%d")
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="collection-{stamp}.csv"'
        },
    )


@app.get("/api/backup")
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


@app.post("/api/backup/restore")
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


@app.get("/api/collection/stats")
def collection_stats():
    """Everything worth knowing about the collection as a whole."""

    def scalar(sql, params=()):
        row = db.query_one(sql, params)
        return (list(row.values())[0] if row else 0) or 0

    totals = {
        "printings": scalar("SELECT COUNT(DISTINCT scryfall_id) FROM collection_items"),
        "copies": scalar("SELECT SUM(quantity) FROM collection_items"),
        "distinct_names": scalar(
            """SELECT COUNT(DISTINCT c.name) FROM collection_items ci
               JOIN cards c ON c.scryfall_id = ci.scryfall_id"""
        ),
        "value": db.collection_value()[0],
        "decks": scalar("SELECT COUNT(*) FROM decks"),
        "assigned": scalar(
            f"SELECT SUM(quantity) FROM deck_cards WHERE {NOT_MAYBE_BARE}"
        ),
        "unenriched": scalar("SELECT COUNT(*) FROM cards WHERE enriched = 0"),
    }
    totals["unassigned"] = max(0, totals["copies"] - totals["assigned"])
    totals.update(prices_as_of())

    # Colour identity across owned copies. A gold card counts once per colour.
    colors = {c: 0 for c in "WUBRG"}
    colorless = multicolor = 0
    rows = db.query(
        """SELECT c.color_identity, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 GROUP BY c.color_identity"""
    )
    for row in rows:
        identity = db.jload(row["color_identity"], [])
        n = row["n"] or 0
        if not identity:
            colorless += n
        else:
            if len(identity) > 1:
                multicolor += n
            for ch in identity:
                if ch in colors:
                    colors[ch] += n

    def group(expr, label, limit=None, where="c.enriched = 1"):
        sql = f"""SELECT {expr} AS k, SUM(ci.quantity) AS n
                  FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
                  WHERE {where} GROUP BY k ORDER BY n DESC"""
        if limit:
            sql += f" LIMIT {limit}"
        return [{"key": r["k"] or "Unknown", "n": r["n"] or 0} for r in db.query(sql)]

    # Primary card type, in the order the type line reads.
    types = {}
    for row in db.query(
        """SELECT c.type_line, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 GROUP BY c.type_line"""
    ):
        line = row["type_line"] or ""
        primary = next(
            (t for t in ("Land", "Creature", "Instant", "Sorcery", "Artifact",
                         "Enchantment", "Planeswalker", "Battle") if t in line),
            "Other",
        )
        types[primary] = types.get(primary, 0) + (row["n"] or 0)

    curve = {}
    for row in db.query(
        """SELECT CAST(MIN(c.cmc, 8) AS INTEGER) AS slot, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 AND c.type_line NOT LIKE '%Land%'
           GROUP BY slot ORDER BY slot"""
    ):
        curve[str(row["slot"])] = row["n"] or 0

    most_valuable = db.query(
        f"""SELECT c.name, c.set_code, SUM(ci.quantity) AS owned,
                  ROUND(SUM({db.COPY_PRICE} * ci.quantity), 2) AS total
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE {db.CARD_PRICE} IS NOT NULL AND c.type_line NOT LIKE 'Basic Land%'
           GROUP BY c.scryfall_id ORDER BY total DESC LIMIT 15"""
    )

    duplicates = db.query(
        """SELECT c.name, SUM(ci.quantity) AS owned
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.type_line NOT LIKE 'Basic Land%'
           GROUP BY c.name HAVING owned >= 4 ORDER BY owned DESC, c.name LIMIT 30"""
    )

    idle_value = round(scalar(
        f"""SELECT SUM({db.COPY_PRICE} * ci.quantity)
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE ci.scryfall_id NOT IN (
             SELECT scryfall_id FROM deck_cards WHERE COALESCE(category, '') != 'maybe'
           )"""
    ), 2)

    db.record_value()
    return {
        "totals": totals,
        "history": db.query("SELECT day, value, copies FROM value_history ORDER BY day"),
        "movers": _price_movers(),
        "colors": colors,
        "colorless": colorless,
        "multicolor": multicolor,
        "types": types,
        "curve": curve,
        "rarity": group("c.rarity", "rarity"),
        "sets": group("c.set_name", "set", limit=15),
        "finish": group("ci.foil", "finish", where="1=1"),
        "condition": group("ci.condition", "condition", where="1=1"),
        "binders": group("ci.binder_name", "binder", where="1=1"),
        "most_valuable": most_valuable,
        "duplicates": duplicates,
        "idle_value": idle_value,
        "decks": db.query(
            f"""SELECT d.name, COALESCE(SUM(dc.quantity), 0) AS n
                FROM decks d LEFT JOIN deck_cards dc
                  ON dc.deck_id = d.id AND {NOT_MAYBE}
                GROUP BY d.id ORDER BY n DESC"""
        ),
    }


MOVER_DAYS = 90


def _price_movers(limit=10):
    """Owned cards whose price has shifted most over the last few months."""
    field = {"foil": "usd_foil", "etched": "usd_etched"}
    changes = {}
    for r in db.query(
        """SELECT c.scryfall_id, c.name, c.set_code, LOWER(ci.foil) AS foil,
                  SUM(ci.quantity) AS n, h.day, h.usd, h.usd_foil, h.usd_etched,
                  c.price_usd, c.price_usd_foil, c.price_usd_etched
           FROM collection_items ci
           JOIN cards c ON c.scryfall_id = ci.scryfall_id
           JOIN price_history h ON h.scryfall_id = ci.scryfall_id
            AND h.day = (SELECT MIN(day) FROM price_history
                         WHERE scryfall_id = ci.scryfall_id
                           AND day >= date('now', 'localtime', ?)
                           AND CASE LOWER(ci.foil) WHEN 'foil' THEN usd_foil
                                 WHEN 'etched' THEN usd_etched ELSE usd END IS NOT NULL)
           GROUP BY c.scryfall_id, LOWER(ci.foil)""",
        (f"-{MOVER_DAYS} days",),
    ):
        col = field.get(r["foil"], "usd")
        old, new = r[col], r[f"price_{col}"]
        # Same finish on both sides or nothing: a price that merely appeared
        # is not a card that went up.
        if old is None or new is None:
            continue
        entry = changes.setdefault(r["scryfall_id"], {
            "scryfall_id": r["scryfall_id"], "name": r["name"],
            "set_code": r["set_code"], "since": r["day"], "change": 0})
        entry["change"] += (float(new) - float(old)) * r["n"]
    movers = [m for m in changes.values() if abs(m["change"]) >= 0.01]
    movers.sort(key=lambda m: -abs(m["change"]))
    return [{**m, "change": round(m["change"], 2)} for m in movers[:limit]]


@app.get("/api/cardsearch")
def card_search(q: str = "", limit: int = 10, include_scryfall: bool = True,
                deck_id: int | None = None):
    """Name search that returns every printing, so a specific one can be picked.

    When deck_id points at a deck with a commander, results are limited to that
    commander's colour identity (rule 903.4: a card is legal only if its identity
    is a subset of the commander's; colourless cards always qualify).
    """
    q = (q or "").strip()
    if len(q) < 2:
        return {"results": []}

    identity = None
    if deck_id is not None:
        leaders = rules.commanders(deck_id)
        if leaders:
            identity = set(rules.identity_of(leaders))

    rows = db.query(
        """SELECT c.scryfall_id, c.name, c.set_code, c.set_name, c.collector_number,
                  c.rarity, c.mana_cost, c.cmc, c.type_line, c.oracle_text,
                  c.color_identity, c.image_small, c.image_normal, c.price_usd,
                  c.power, c.toughness,
                  COALESCE(SUM(ci.quantity), 0) AS owned
           FROM cards c
           LEFT JOIN collection_items ci ON ci.scryfall_id = c.scryfall_id
           WHERE c.name LIKE ? AND c.enriched = 1
           GROUP BY c.scryfall_id
           ORDER BY (c.name LIKE ?) DESC, owned DESC, c.name, c.set_code""",
        (f"%{q}%", f"{q}%"),
    )

    # Group printings under one entry per card name.
    grouped: dict[str, dict] = {}
    for row in rows:
        row["color_identity"] = db.jload(row["color_identity"], [])
        # Skip anything outside the commander's identity when one is set.
        if identity is not None and not set(row["color_identity"]) <= identity:
            continue
        entry = grouped.setdefault(
            row["name"], {"name": row["name"], "owned": 0, "printings": []}
        )
        entry["printings"].append(row)
        entry["owned"] += row["owned"]

    results = list(grouped.values())[:limit]

    # If nothing owned matches, offer Scryfall names so unowned cards are findable.
    suggestions = []
    if not results and include_scryfall:
        try:
            suggestions = scryfall.autocomplete(q, identity)[:limit]
        except Exception:  # noqa: BLE001 - offline is fine, just no suggestions
            suggestions = []

    return {
        "results": results,
        "suggestions": suggestions,
        # None means "no commander, nothing filtered"; a list (even empty, for a
        # colourless commander) tells the UI a filter is in effect.
        "identity": sorted(identity) if identity is not None else None,
    }


@app.get("/api/decks/{deck_id}/legality")
def deck_legality(deck_id: int):
    """Size, copies, bans, commanders and colour identity. See rules.py."""
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")
    return rules.check(deck)


@app.get("/api/decks/{deck_id}/combos")
def deck_combos(deck_id: int):
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")
    try:
        return combos.find(deck_id)
    except combos.ComboError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/decks/{deck_id}/report")
def deck_report(deck_id: int):
    """Grades, speed, bracket and record in one place. See report.py."""
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")
    brackets.refresh_list()
    return report.build(deck)


class RolesIn(BaseModel):
    name: str
    roles: list[str] | None = None


@app.post("/api/roles")
def save_roles(payload: RolesIn):
    """Correct what a card counts as, everywhere. None goes back to the guess."""
    roles.save(payload.name, payload.roles)
    return {"ok": True}


@app.get("/api/decks/{deck_id}/tokens")
def deck_tokens(deck_id: int):
    """Tokens and emblems the deck can make."""
    return tokens.for_cards([r["scryfall_id"] for r in db.query(
        f"SELECT scryfall_id FROM deck_cards WHERE deck_id = ? AND {NOT_MAYBE_BARE}",
        (deck_id,))])


# ------------------------------------------------------------------- friends

@app.exception_handler(share.ShareError)
def share_problem(request: Request, exc: share.ShareError):
    return JSONResponse({"detail": str(exc)}, 400)


def _friend(friend_id):
    friend = db.query_one("SELECT * FROM friends WHERE id = ?", (friend_id,))
    if not friend:
        raise HTTPException(404, "No friend with that id.")
    return friend


def _friend_deck(friend_id, ref):
    friend = _friend(friend_id)
    for deck in db.jload(friend["data"], {}).get("decks", []):
        if deck["ref"] == ref:
            return friend, deck
    raise HTTPException(404, "They aren't sharing that deck any more.")


@app.get("/api/friends")
def list_friends():
    wants, mine = wishlist()["cards"], share.spares()
    friends = []
    for f in db.query("SELECT * FROM friends ORDER BY name COLLATE NOCASE"):
        get, give = share.swap(f, wants, mine)
        friends.append({
            "id": f["id"], "name": f["name"], "shared_at": f["shared_at"], "get": get, "give": give,
            "decks": [{k: d[k] for k in ("ref", "name", "bracket", "floor", "commanders",
                                         "identity")}
                      | {"size": sum(q for q, _ in d["cards"])}
                      for d in db.jload(f["data"], {}).get("decks", [])]})
    return {
        "me": share.me(), "friends": friends,
        "loans": db.query("SELECT * FROM loans WHERE returned_at IS NULL ORDER BY friend, name"),
        "feedback": open_feedback(),
    }


class NameIn(BaseModel):
    name: str


@app.post("/api/friends/me")
def set_my_name(payload: NameIn):
    db.set_setting("my_name", payload.name.strip()[:60])
    return share.me()


@app.patch("/api/friends/{friend_id}")
def rename_friend(friend_id: int, payload: NameIn):
    old, name = _friend(friend_id)["name"], payload.name.strip()[:60]
    if not name:
        raise HTTPException(400, "They need a name.")
    db.execute("UPDATE friends SET name = ? WHERE id = ?", (name, friend_id))
    db.execute("UPDATE loans SET friend = ? WHERE friend = ?", (name, old))
    return {"ok": True}


@app.delete("/api/friends/{friend_id}")
def remove_friend(friend_id: int):
    db.execute("DELETE FROM friends WHERE id = ?", (friend_id,))
    return {"ok": True}


class ShareIn(BaseModel):
    decks: list[int] = []
    wants: bool = True
    spares: str = "free"      # free | extras | none


@app.post("/api/share")
def make_share(payload: ShareIn):
    if payload.spares not in ("free", "extras", "none"):
        raise HTTPException(400, "Unknown choice for spare cards.")
    decks = [d for d in db.query("SELECT * FROM decks ORDER BY name") if d["id"] in payload.decks]
    return {"code": share.encode(
        "share", decks=[share.pack_deck(d) for d in decks],
        wants=[[c["need"], c["name"]] for c in wishlist()["cards"]] if payload.wants else [],
        spares=[] if payload.spares == "none" else
        [[s["n"], s["name"]] for s in share.spares(payload.spares == "extras")])}


@app.get("/api/decks/{deck_id}/share")
def share_deck(deck_id: int):
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")
    packed = share.pack_deck(deck)
    if not packed["cards"]:
        raise HTTPException(400, "This deck is empty, so there's nothing to share.")
    return {"code": share.encode("deck", deck=packed)}


class CodeIn(BaseModel):
    code: str


@app.post("/api/share/open")
def open_share(payload: CodeIn):
    """Take in any kind of code a friend sent."""
    data = share.decode(payload.code)
    who, kind = data["from"], data["kind"]
    if who["id"] == share.me()["id"]:
        raise HTTPException(400, "That's one of your own codes. Send it to a friend.")

    if kind == "match":
        saved = play.record(data["match"])
        return {"kind": kind, "message": "Game added" if saved else "You already have that game"}

    friend = db.query_one("SELECT * FROM friends WHERE share_id = ?", (who["id"],))
    name = friend["name"] if friend else who["name"]

    if kind == "feedback":
        if data["to"] != share.me()["id"]:
            raise HTTPException(400, "Those suggestions are for someone else's deck.")
        if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (data["ref"],)):
            raise HTTPException(400, "Those suggestions are for a deck you no longer have.")
        new = db.execute(
            """INSERT OR IGNORE INTO feedback (uid, deck_id, friend, note, changes)
               VALUES (?,?,?,?,?)""",
            (data["uid"], data["ref"], name, data["note"], json.dumps(data["changes"]))).rowcount
        return {"kind": kind, "message": f"Suggestions from {name} added" if new
                else "You already have those suggestions"}

    # Your own name for a friend outlives the one in their later shares.
    old = db.jload(friend["data"], {}) if friend else {}
    if kind == "deck":
        deck = data["deck"]
        kept = [d for d in old.get("decks", []) if d["ref"] != deck["ref"]]
        fresh = {"wants": [], "spares": [], **old,
                 "decks": sorted([*kept, deck], key=lambda d: d["name"].lower())}
    else:
        fresh = {k: data[k] for k in ("decks", "wants", "spares")}
    db.execute(
        """INSERT INTO friends (share_id, name, data, shared_at) VALUES (?,?,?,?)
           ON CONFLICT(share_id) DO UPDATE SET data = excluded.data,
                                               shared_at = excluded.shared_at""",
        (who["id"], name, json.dumps(fresh), data["at"]))
    friend_id = db.query_one("SELECT id FROM friends WHERE share_id = ?", (who["id"],))["id"]
    return {"kind": kind, "friend_id": friend_id,
            "ref": data["deck"]["ref"] if kind == "deck" else None,
            "message": f"{name}'s {'deck' if kind == 'deck' else 'share'} added"}


@app.get("/api/friends/{friend_id}/decks/{ref}")
def friend_deck(friend_id: int, ref: int):
    """A friend's deck, seen against your own collection."""
    friend, deck = _friend_deck(friend_id, ref)
    rows = [{"name": n, "quantity": q} for q, n in deck["cards"]]
    try:
        scryfall.resolve(rows)
        offline = False
    except httpx.HTTPError:
        offline = True
    owned = {share.key(r["name"]): r["n"] for r in db.query(
        """SELECT COALESCE(c.name, ci.name) AS name, SUM(ci.quantity) AS n
           FROM collection_items ci LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id
           GROUP BY 1""")}
    leaders = {share.key(n) for n in deck["commanders"]}
    have = total = unpriced = 0
    cost = 0.0
    for row in rows:
        card = db.query_one(
            f"""SELECT c.type_line, c.mana_cost, c.cmc, c.image_normal, {db.CARD_PRICE} AS price
                FROM cards c WHERE scryfall_id = ?""", (row.get("scryfall_id"),)) or {}
        row.update(card, owned=owned.get(share.key(row["name"]), 0),
                   is_commander=share.key(row["name"]) in leaders,
                   basic=(card.get("type_line") or "").startswith("Basic Land"))
        # Anyone can find basics, so they count as covered.
        got = row["quantity"] if row["basic"] else min(row["owned"], row["quantity"])
        row["short"] = row["quantity"] - got
        total += row["quantity"]
        have += got
        if row["short"]:
            unpriced += card.get("price") is None
            cost += (card.get("price") or 0) * row["short"]
    return {**deck, "friend_id": friend_id, "friend": friend["name"], "cards": rows, "have": have,
            "total": total, "cost": round(cost, 2), "unpriced": unpriced, "offline": offline}


@app.post("/api/friends/{friend_id}/decks/{ref}/copy")
def copy_friend_deck(friend_id: int, ref: int):
    friend, deck = _friend_deck(friend_id, ref)
    name = _free_name(f"{deck['name']} ({friend['name']})")
    deck_id = create_deck(DeckIn(name=name))["id"]
    leaders = {share.key(n) for n in deck["commanders"]}
    result = _add_entries(deck_id, [
        {"name": n, "quantity": q, "section": "commander" if share.key(n) in leaders else ""}
        for q, n in deck["cards"]])
    return {"deck_id": deck_id, "name": name, "skipped": result["skipped"]}


@app.get("/api/friends/{friend_id}/decks/{ref}/tokens")
def friend_deck_tokens(friend_id: int, ref: int):
    _, deck = _friend_deck(friend_id, ref)
    rows = [{"name": n} for _, n in deck["cards"]]
    scryfall.resolve(rows)
    return tokens.for_cards([r["scryfall_id"] for r in rows if r.get("scryfall_id")])


class SuggestIn(BaseModel):
    note: str = ""
    changes: list[dict] = []


@app.post("/api/friends/{friend_id}/decks/{ref}/suggest")
def suggest(friend_id: int, ref: int, payload: SuggestIn):
    """Turn your ideas for a friend's deck into a code to send them."""
    friend, _ = _friend_deck(friend_id, ref)
    if not payload.changes and not payload.note.strip():
        raise HTTPException(400, "Suggest a change or write a note first.")
    return {"code": share.encode(
        "feedback", uid=uuid.uuid4().hex, to=friend["share_id"], ref=ref,
        note=payload.note.strip(),
        changes=[{"action": c.get("action"), "name": c.get("name")} for c in payload.changes])}


def open_feedback(deck_id=None):
    rows = db.query(
        """SELECT f.*, d.name AS deck FROM feedback f JOIN decks d ON d.id = f.deck_id
           WHERE f.done = 0 AND (? IS NULL OR f.deck_id = ?) ORDER BY f.id""",
        (deck_id, deck_id))
    for row in rows:
        row["changes"] = db.jload(row["changes"], [])
    return rows


@app.get("/api/decks/{deck_id}/feedback")
def deck_feedback(deck_id: int):
    return open_feedback(deck_id)


class AnswerIn(BaseModel):
    index: int | None = None      # None closes the whole set
    accept: bool = False


@app.post("/api/feedback/{feedback_id}")
def answer_feedback(feedback_id: int, payload: AnswerIn):
    row = db.query_one("SELECT * FROM feedback WHERE id = ? AND done = 0", (feedback_id,))
    if not row:
        raise HTTPException(404, "Those suggestions are already dealt with.")
    changes, message = db.jload(row["changes"], []), ""
    if payload.index is not None:
        if not 0 <= payload.index < len(changes) or changes[payload.index]["status"] != "open":
            raise HTTPException(400, "That suggestion is already dealt with.")
        change = changes[payload.index]
        if payload.accept:
            # Once per set, so accepting ten doesn't push out ten older versions.
            if not any(c["status"] == "accepted" for c in changes):
                snapshot_deck(row["deck_id"], f"before {row['friend']}'s suggestions")
            result = apply_changes(row["deck_id"], [change])
            if result["skipped"]:
                raise HTTPException(400, result["skipped"][0])
            message = result["applied"][0]
        change["status"] = "accepted" if payload.accept else "rejected"
    left = payload.index is not None and (
        any(c["status"] == "open" for c in changes) or bool(row["note"]))
    db.execute("UPDATE feedback SET changes = ?, done = ? WHERE id = ?",
               (json.dumps(changes), int(not left), feedback_id))
    return {"ok": True, "message": message}


class LoanIn(BaseModel):
    friend: str
    name: str
    quantity: int = 1
    direction: str = "lent"


@app.post("/api/loans")
def add_loan(payload: LoanIn):
    friend, name = payload.friend.strip()[:60], payload.name.strip()[:200]
    if not friend or not name or payload.direction not in ("lent", "borrowed"):
        raise HTTPException(400, "Say who it is and which card.")
    card = scryfall.cached_printing(name)
    if not card:
        try:
            found = scryfall.search_by_name(name)
        except httpx.HTTPError:
            found = None      # offline is no reason not to write it down
        card = {"name": found["name"], "scryfall_id": found["id"]} if found else {"name": name}
    db.execute("INSERT INTO loans (friend, direction, name, scryfall_id, quantity) VALUES (?,?,?,?,?)",
               (friend, payload.direction, card["name"], card.get("scryfall_id"),
                max(1, min(999, payload.quantity))))
    return {"ok": True, "name": card["name"]}


@app.post("/api/loans/{loan_id}/returned")
def return_loan(loan_id: int):
    db.execute("UPDATE loans SET returned_at = CURRENT_TIMESTAMP WHERE id = ?", (loan_id,))
    return {"ok": True}


# ---------------------------------------------------------------------- play

@app.get("/api/play")
def play_overview():
    games = play.matches()
    live = db.query_one("SELECT state FROM live_game")
    return {"live": db.jload(live["state"], None) if live else None, "seats": play.seats(),
            "matches": games[:50], "total": len(games), **play.standings(games)}


@app.put("/api/play/live")
def save_live(state: dict):
    db.execute("INSERT OR REPLACE INTO live_game (id, state) VALUES (1, ?)", (json.dumps(state),))
    return {"ok": True}


@app.delete("/api/play/live")
def end_live():
    db.execute("DELETE FROM live_game")
    return {"ok": True}


@app.post("/api/play/matches")
def save_match(payload: dict):
    match = share.clean_match(payload)
    return {"id": play.record(match)}


@app.get("/api/play/matches/{match_id}/share")
def share_match(match_id: int):
    match = next((m for m in play.matches() if m["id"] == match_id), None)
    if not match:
        raise HTTPException(404, "No game with that id.")
    return {"code": share.encode("match", match=share.clean_match(match))}


@app.delete("/api/play/matches/{match_id}")
def delete_match(match_id: int):
    play.delete(match_id)
    return {"ok": True}


# --------------------------------------------------------------------- games

class GameIn(BaseModel):
    result: str
    played_on: str = ""
    opponents: str = ""
    notes: str = ""


@app.get("/api/decks/{deck_id}/games")
def list_games(deck_id: int):
    games = db.query(
        "SELECT * FROM games WHERE deck_id = ? ORDER BY played_on DESC, id DESC",
        (deck_id,))
    tally = {r: sum(g["result"] == r for g in games) for r in ("win", "loss", "draw")}
    return {"games": games, **tally,
            "rate": round(100 * tally["win"] / len(games)) if games else None}


@app.post("/api/decks/{deck_id}/games")
def log_game(deck_id: int, payload: GameIn):
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")
    if payload.result not in ("win", "loss", "draw"):
        raise HTTPException(400, "A game is a win, a loss or a draw.")
    day = payload.played_on or time.strftime("%Y-%m-%d")
    try:
        time.strptime(day, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "That date isn't valid.") from None
    cur = db.execute(
        "INSERT INTO games (deck_id, played_on, result, opponents, notes) VALUES (?,?,?,?,?)",
        (deck_id, day, payload.result, payload.opponents.strip(), payload.notes.strip()))
    return {"id": cur.lastrowid}


@app.delete("/api/games/{game_id}")
def delete_game(game_id: int):
    db.execute("DELETE FROM games WHERE id = ?", (game_id,))
    return {"ok": True}


@app.get("/api/decks/{deck_id}/export", response_class=PlainTextResponse)
def export_deck(deck_id: int):
    cards = db.query(
        f"""SELECT dc.quantity, COALESCE(c.name, dc.name) AS name, dc.is_commander
            FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
            WHERE dc.deck_id = ? AND {NOT_MAYBE}
            ORDER BY dc.is_commander DESC, name""",
        (deck_id,),
    )
    lines = []
    commanders = [c for c in cards if c["is_commander"]]
    if commanders:
        lines.append("Commander")
        lines += [f"{c['quantity']} {c['name']}" for c in commanders]
        lines.append("")
        lines.append("Deck")
    lines += [f"{c['quantity']} {c['name']}" for c in cards if not c["is_commander"]]
    return "\n".join(lines)


def _front(text):
    """Double-faced cards are stored as "Front // Back"; stores list the front."""
    return (text or "").split(" // ")[0].strip()


@app.get("/api/decks/{deck_id}/missing")
def deck_missing(deck_id: int, include_basics: bool = False):
    """What this deck still needs, counting copies sleeved into other decks.

    A card is "missing" when the copies you own aren't enough to cover this
    deck once every other deck has taken its share -- so a staple sitting in
    another deck shows up here as needing a second physical copy, which is the
    thing you'd actually have to buy.

    Ownership is matched by card name, not printing: any printing of a card is
    playable, and the deck may point at a printing you don't happen to own.
    """
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")

    wanted = db.query(
        f"""SELECT COALESCE(c.name, dc.name) AS name,
                  SUM(dc.quantity) AS want,
                  MAX(c.type_line) AS type_line,
                  MAX(c.set_code) AS set_code,
                  MIN({db.CARD_PRICE}) AS price,
                  MAX(c.image_small) AS image_small,
                  MAX(dc.is_commander) AS is_commander
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'
           GROUP BY COALESCE(c.name, dc.name) COLLATE NOCASE""",
        (deck_id,),
    )

    owned = {
        r["name"].lower(): r["n"] or 0
        for r in db.query(
            """SELECT c.name, SUM(ci.quantity) AS n
               FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
               GROUP BY c.name COLLATE NOCASE"""
        )
    }
    elsewhere = {
        r["name"].lower(): r["n"] or 0
        for r in db.query(
            """SELECT COALESCE(c.name, dc.name) AS name, SUM(dc.quantity) AS n
               FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
               WHERE dc.deck_id != ? AND COALESCE(dc.category, '') != 'maybe'
               GROUP BY COALESCE(c.name, dc.name) COLLATE NOCASE""",
            (deck_id,),
        )
    }

    missing, total_price, skipped_basics = [], 0.0, 0
    for row in wanted:
        key = (row["name"] or "").lower()
        have = owned.get(key, 0)
        claimed = elsewhere.get(key, 0)
        free = max(0, have - claimed)
        need = max(0, (row["want"] or 0) - free)
        if not need:
            continue

        is_basic = (row["type_line"] or "").startswith("Basic Land")
        if is_basic and not include_basics:
            skipped_basics += need
            continue

        price = row["price"] or 0
        total_price += price * need

        missing.append({
            "name": row["name"],
            "buy_name": _front(row["name"]),
            "need": need,
            "want": row["want"],
            "owned": have,
            "committed_elsewhere": claimed,
            # Why it's on the list: never owned, or owned but already spoken for.
            "reason": "in another deck" if have and claimed else "not owned",
            "type_line": row["type_line"],
            "set_code": row["set_code"],
            "price": row["price"],
            "image_small": row["image_small"],
            "is_commander": bool(row["is_commander"]),
            "is_basic": is_basic,
        })

    missing.sort(key=lambda c: (c["reason"] != "not owned", c["name"].lower()))
    return {
        "deck_id": deck_id,
        "missing": missing,
        "cards": sum(c["need"] for c in missing),
        "distinct": len(missing),
        "est_price": round(total_price, 2),
        "skipped_basics": skipped_basics,
        **_cart(missing),
    }


def _cart(cards):
    """The same shopping list as text and as a TCGplayer link."""
    lines = [f"{c['need']} {c['buy_name']}" for c in cards]
    return {
        "cart_text": "\n".join(lines),
        # TCGplayer's Mass Entry accepts "qty Name" entries separated by "||".
        "tcg_url": ("https://www.tcgplayer.com/massentry?productline=Magic&c="
                    + quote("||".join(lines))) if lines else "",
    }


# ------------------------------------------------------------------ wishlist

class WishIn(BaseModel):
    name: str
    quantity: int = 1
    scryfall_id: str | None = None


@app.get("/api/wishlist")
def wishlist(include_basics: bool = False, include_maybe: bool = False):
    """Everything to buy: what all decks together are short of, plus extras.

    Decks are totalled before comparing with what's owned, so one spare copy
    can't be counted as covering two decks. Hand-added cards come on top.
    """
    maybe = "1=1" if include_maybe else NOT_MAYBE
    wanted = {}
    for r in db.query(
        f"""SELECT COALESCE(c.name, dc.name) AS name, d.name AS deck,
                   dc.quantity, dc.scryfall_id, c.type_line, {db.CARD_PRICE} AS price
            FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
            LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
            WHERE {maybe} ORDER BY d.name"""
    ):
        w = wanted.setdefault(r["name"].lower(), {
            "name": r["name"], "scryfall_id": r["scryfall_id"], "price": r["price"],
            "type_line": r["type_line"], "want": 0, "extra": 0, "decks": []})
        w["want"] += r["quantity"]
        if r["deck"] not in w["decks"]:
            w["decks"].append(r["deck"])
        # Decks can point at different printings; plan on the cheapest.
        if r["price"] is not None and (w["price"] is None or r["price"] < w["price"]):
            w["price"], w["scryfall_id"] = r["price"], r["scryfall_id"]

    for r in db.query(
        f"""SELECT w.name, w.scryfall_id, w.quantity, c.type_line, {db.CARD_PRICE} AS price
            FROM wishlist w LEFT JOIN cards c ON c.scryfall_id = w.scryfall_id"""
    ):
        w = wanted.setdefault(r["name"].lower(), {
            "name": r["name"], "scryfall_id": r["scryfall_id"], "price": r["price"],
            "type_line": r["type_line"], "want": 0, "extra": 0, "decks": []})
        w["extra"] = r["quantity"]

    owned = {r["name"].lower(): r["n"] or 0 for r in db.query(
        """SELECT COALESCE(c.name, ci.name) AS name, SUM(ci.quantity) AS n
           FROM collection_items ci LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id
           GROUP BY 1 COLLATE NOCASE""")}

    cards, skipped_basics = [], 0
    for key, w in wanted.items():
        have = owned.get(key, 0)
        need = max(0, w["want"] - have) + w["extra"]
        if not need:
            continue
        if (w["type_line"] or "").startswith("Basic Land") and not include_basics \
                and not w["extra"]:
            skipped_basics += need
            continue
        cards.append({**w, "owned": have, "need": need, "buy_name": _front(w["name"])})
    cards.sort(key=lambda c: c["name"].lower())

    return {
        "cards": cards,
        "copies": sum(c["need"] for c in cards),
        "est_price": round(sum((c["price"] or 0) * c["need"] for c in cards), 2),
        "unpriced": sum(c["price"] is None for c in cards),
        "skipped_basics": skipped_basics,
        **_cart(cards),
    }


@app.post("/api/wishlist")
def wish(payload: WishIn):
    """Want more copies of a card, whether or not a deck needs it."""
    card = scryfall.fetch(payload.scryfall_id) if payload.scryfall_id else None
    if not card:
        card = scryfall.cached_printing(payload.name)
    if not card:
        try:
            found = scryfall.search_by_name(payload.name)
        except httpx.HTTPError:
            raise HTTPException(502, "Couldn't reach Scryfall to look that up.") from None
        if not found:
            raise HTTPException(404, f"Scryfall has no card called \"{payload.name}\".")
        card = {"scryfall_id": found["id"], "name": found["name"]}
    db.execute(
        """INSERT INTO wishlist (name, scryfall_id, quantity) VALUES (?,?,?)
           ON CONFLICT(name) DO UPDATE SET quantity = quantity + excluded.quantity""",
        (card["name"], card["scryfall_id"], max(1, payload.quantity)))
    return {"ok": True, "name": card["name"]}


@app.delete("/api/wishlist")
def unwish(name: str):
    db.execute("DELETE FROM wishlist WHERE name = ?", (name,))
    return {"ok": True}


@app.post("/api/wishlist/got")
def got_it(payload: CopiesIn):
    """Bought: add the copies to the collection and take them off the list."""
    before = next((c for c in wishlist(include_basics=True)["cards"]
                   if c["scryfall_id"] == payload.scryfall_id), None)
    result = add_copies(payload)
    row = db.query_one("SELECT quantity FROM wishlist WHERE name = ?", (result["name"],))
    if row:
        # What decks were short of is covered first, and drops off by itself now
        # the collection has the copies. Only the rest counts as the extras.
        short = before["need"] - before["extra"] if before else 0
        left = row["quantity"] - max(0, payload.quantity - short)
        if left > 0:
            db.execute("UPDATE wishlist SET quantity = ? WHERE name = ?",
                       (left, result["name"]))
        else:
            unwish(result["name"])
    return result


# ------------------------------------------------------------------ deck lab

class PromptIn(BaseModel):
    deck_id: int
    question: str = ""
    include_collection: bool = True
    include_offcolor: bool = True


class ParseIn(BaseModel):
    deck_id: int
    text: str


class ApplyIn(BaseModel):
    deck_id: int
    changes: list[dict]


class ChatIn(BaseModel):
    deck_id: int
    question: str = ""
    include_collection: bool = True
    # Off by default on the billed paths: off-color cards can't go in the deck,
    # so they are tokens spent on cards the answer has to ignore.
    include_offcolor: bool = False


@app.post("/api/lab/prompt")
def lab_prompt(payload: PromptIn):
    prompt = lab.build_prompt(
        payload.deck_id, payload.question, payload.include_collection,
        include_offcolor=payload.include_offcolor,
    )
    if prompt is None:
        raise HTTPException(404, "No deck with that id.")
    return {"prompt": prompt, "chars": len(prompt)}


@app.post("/api/lab/parse")
def lab_parse(payload: ParseIn):
    return {"changes": lab.parse_response(payload.deck_id, payload.text)}


@app.post("/api/lab/apply")
def lab_apply(payload: ApplyIn):
    # One click here can rewrite a dozen slots, so the deck is recorded first
    # and the Versions panel can put it back.
    snapshot_deck(payload.deck_id, f"before {len(payload.changes)} Deck Lab change(s)")
    return apply_changes(payload.deck_id, payload.changes)


def apply_changes(deck_id, changes):
    """Add and remove cards by name. The caller records the deck first."""
    applied, skipped = [], []
    for change in changes:
        name = change.get("name")
        if change.get("action") == "remove":
            row = db.query_one(
                """SELECT scryfall_id FROM deck_cards
                   WHERE deck_id = ? AND name = ? COLLATE NOCASE""",
                (deck_id, name),
            )
            if row:
                db.execute(
                    "DELETE FROM deck_cards WHERE deck_id = ? AND scryfall_id = ?",
                    (deck_id, row["scryfall_id"]),
                )
                applied.append(f"Removed {name}")
            else:
                skipped.append(f"{name} wasn't in the deck")
        else:
            try:
                add_card(deck_id, CardIn(name=name, quantity=1))
                applied.append(f"Added {name}")
            except HTTPException as exc:
                skipped.append(f"{name}: {exc.detail}")
    return {"applied": applied, "skipped": skipped}


@app.post("/api/lab/save")
def lab_save(payload: dict):
    db.execute(
        "INSERT INTO lab_notes (deck_id, title, prompt, response) VALUES (?,?,?,?)",
        (payload.get("deck_id"), payload.get("title", "Untitled"),
         payload.get("prompt", ""), payload.get("response", "")),
    )
    return {"ok": True}


@app.get("/api/lab/notes")
def lab_notes(deck_id: int | None = None):
    if deck_id:
        return db.query(
            "SELECT * FROM lab_notes WHERE deck_id = ? ORDER BY created_at DESC",
            (deck_id,),
        )
    return db.query("SELECT * FROM lab_notes ORDER BY created_at DESC LIMIT 50")


@app.delete("/api/lab/notes/{note_id}")
def lab_note_delete(note_id: int):
    db.execute("DELETE FROM lab_notes WHERE id = ?", (note_id,))
    return {"ok": True}


def _chat_prompt(payload: ChatIn):
    prompt = lab.build_prompt(
        payload.deck_id, payload.question, payload.include_collection,
        include_offcolor=payload.include_offcolor,
    )
    if prompt is None:
        raise HTTPException(404, "No deck with that id.")
    return prompt


def _stream_chat(prompt, model, reply):
    """Relay a model's reply to the page as it arrives, one JSON object a line.

    The first line goes out before the provider has answered, so the page can
    tell "sent and waiting" from "still building the prompt". By the time
    anything fails the response has already started, so failures travel as a
    line too rather than as a status code.
    """
    async def lines():
        yield {"type": "start", "prompt": prompt, "model": model}
        try:
            async for kind, text in reply:
                yield {"type": kind, "text": text}
        except lab.ChatError as exc:
            yield {"type": "error", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never take the app down over a reply
            yield {"type": "error", "detail": f"The call to {model} failed: {exc}"}
        else:
            yield {"type": "done"}

    async def encoded():
        async for line in lines():
            yield json.dumps(line) + "\n"

    return StreamingResponse(
        encoded(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"},
    )


@app.post("/api/lab/claude")
def lab_claude(payload: ChatIn):
    """Ask Claude directly, using the key saved in Settings."""
    api_key = db.get_setting("claude_api_key")
    if not api_key:
        raise HTTPException(400, "Add your Claude API key in Settings first.")

    prompt = _chat_prompt(payload)
    model = (db.get_setting("claude_model") or "").strip() or lab.DEFAULT_CLAUDE_MODEL
    return _stream_chat(prompt, model, lab.chat_claude(prompt, api_key, model))


@app.post("/api/lab/gemini")
def lab_gemini(payload: ChatIn):
    """Ask Gemini directly, using the key saved in Settings."""
    api_key = db.get_setting("gemini_api_key")
    if not api_key:
        raise HTTPException(400, "Add your Gemini API key in Settings first.")

    prompt = _chat_prompt(payload)
    model = (db.get_setting("gemini_model") or "").strip() or lab.DEFAULT_GEMINI_MODEL
    return _stream_chat(prompt, model, lab.chat_gemini(prompt, api_key, model))


@app.post("/api/lab/local")
def lab_local(payload: ChatIn):
    endpoint = db.get_setting("local_endpoint")
    model = db.get_setting("local_model")
    if not endpoint or not model:
        raise HTTPException(
            400, "Set a local model endpoint and name in Settings first."
        )
    prompt = _chat_prompt(payload)
    return _stream_chat(
        prompt, model,
        lab.chat_local(prompt, endpoint, model, db.get_setting("local_api_key")),
    )


# ------------------------------------------------------------------ plumbing

@app.get("/api/enrich/status")
def enrich_status():
    pending = len(scryfall.pending_ids())
    return {**scryfall.progress, "pending": pending}


@app.post("/api/enrich/run")
def enrich_run(force: bool = False):
    return scryfall.enrich_all(force=force)


@app.post("/api/prices/refresh")
def prices_refresh():
    """Re-price the whole cached collection. Shares the enrichment progress
    bar, so the UI already knows how to follow it."""
    return scryfall.refresh_prices()


def prices_as_of():
    """When prices were last pulled, and how many cards have never been priced.

    Cards cached before this column existed have no timestamp, so a collection
    that has never been re-priced reports a count and no date -- which is the
    honest answer rather than a reassuring one.
    """
    row = db.query_one(
        """SELECT MAX(fetched_at) AS newest,
                  SUM(CASE WHEN fetched_at IS NULL THEN 1 ELSE 0 END) AS undated
           FROM cards WHERE enriched = 1"""
    ) or {}
    return {"prices_as_of": row.get("newest"), "prices_undated": row.get("undated") or 0}


@app.get("/api/version")
def version(force: bool = False):
    return updates.check(force=force)


# ------------------------------------------------------------------ presence

# The bundled app is a server; the browser is only a client, so closing the tab
# leaves the exe running with nobody to serve. Every open page holds this stream
# for its whole life, which turns "the tab went away" into something the server
# can actually see. main.py watches the count and shuts down when it stays at
# zero; running from source nothing watches, so nothing closes.
presence = {"clients": 0, "seen": False, "empty_since": time.monotonic()}

BEAT_SECONDS = 5


@app.get("/api/alive")
async def alive(request: Request):
    async def stream():
        presence["clients"] += 1
        presence["seen"] = True
        try:
            while True:
                # A comment frame: EventSource ignores it, but writing keeps
                # the connection warm and gives us a cancellation point.
                yield b": beat\n\n"
                await asyncio.sleep(BEAT_SECONDS)
        finally:
            presence["clients"] -= 1
            if presence["clients"] <= 0:
                presence["empty_since"] = time.monotonic()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


# ------------------------------------------------------------------- storage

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


@app.get("/api/storage")
def get_storage():
    return storage_info()


@app.post("/api/storage")
def set_storage(payload: dict):
    """Move the data folder. DECKMANAGER_DATA, if set, is the last word."""
    if paths.env_override() is not None:
        raise HTTPException(400, "DECKMANAGER_DATA is set, so the folder is fixed.")
    try:
        result = db.relocate(payload.get("path", ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {**storage_info(), **result}


@app.post("/api/storage/open")
def open_storage():
    if not paths.reveal(paths.data_dir()):
        raise HTTPException(400, "Couldn't open a file manager from here.")
    return {"ok": True}


# For db.SECRET_SETTINGS the value is never sent back to the page: the
# form reports whether one is stored and replaces it only when something new is
# typed in, so a reload can't quietly echo the key into the DOM.

@app.get("/api/settings")
def get_settings():
    values = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM settings")}
    for key in db.SECRET_SETTINGS:
        values[f"{key}_set"] = bool(values.pop(key, None))
    return values


@app.post("/api/settings")
def save_settings(payload: dict):
    for key, value in payload.items():
        db.set_setting(key, value)
    return {"ok": True}


@app.post("/api/reset")
def reset_all():
    """Empty every table but keep the file and schema in place."""
    for table in ("games", "deck_versions", "deck_cards", "decks", "collection_items",
                  "collection_edits", "wishlist", "card_roles", "price_history",
                  "value_history", "cards", "lab_notes", "import_log", "friends", "loans",
                  "feedback", "matches", "live_game", "card_tokens"):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM sqlite_sequence")
    return {"ok": True}


@app.get("/api/stats")
def overall_stats():
    totals = db.query_one(
        """SELECT COUNT(DISTINCT scryfall_id) AS printings,
                  SUM(quantity) AS copies FROM collection_items"""
    )
    return {
        # The sidebar shows the version, and this is the one call it already
        # makes on every view -- cheaper than another round trip for a string.
        "version": paths.VERSION,
        "printings": totals["printings"] or 0,
        "copies": totals["copies"] or 0,
        "decks": db.query_one("SELECT COUNT(*) AS n FROM decks")["n"],
        "value": db.collection_value()[0],
        "assigned": db.query_one(
            f"SELECT COALESCE(SUM(quantity),0) AS n FROM deck_cards "
            f"WHERE {NOT_MAYBE_BARE}"
        )["n"],
        "last_import": db.query_one(
            "SELECT * FROM import_log ORDER BY created_at DESC LIMIT 1"
        ),
        **prices_as_of(),
    }


# Browsers reuse files that don't say how long they last, so after an update the
# page could keep running the old version's scripts. no-cache makes them check.
NO_CACHE = {"Cache-Control": "no-cache"}


class FreshStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(NO_CACHE)
        return response


app.mount("/static", FreshStatic(directory=paths.static_dir()), name="static")


@app.get("/")
def index():
    # The version in each address gets past copies cached by releases that didn't
    # send no-cache.
    html = (paths.static_dir() / "index.html").read_text(encoding="utf-8")
    html = re.sub(r'(/static/[^"?]+)"', rf'\1?v={paths.VERSION}"', html)
    # Set before the page is drawn, so it never flashes the default theme. Kept
    # in the database, not the browser, because the port can change between runs.
    theme = db.get_setting("theme") or ""
    if re.fullmatch(r"[a-z]+", theme):
        html = html.replace("<html ", f'<html data-theme="{theme}" ', 1)
    return HTMLResponse(html, headers=NO_CACHE)