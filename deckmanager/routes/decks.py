"""Decks: their cards, versions, checks and game records."""

import json
import time

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from deckmanager import db
from deckmanager.cards import importer, roles, scryfall, tokens
from deckmanager.decks import brackets, combos, report, rules
from deckmanager.decks.rules import MAYBE, NOT_MAYBE, NOT_MAYBE_BARE

router = APIRouter()


def free_name(base):
    """A deck name nothing else has, numbering it if need be."""
    name, n = base, 2
    while db.query_one("SELECT 1 FROM decks WHERE name = ?", (name,)):
        name, n = f"{base} ({n})", n + 1
    return name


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


@router.get("/api/decks")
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


@router.post("/api/decks")
def create_deck(payload: DeckIn):
    existing = db.query_one("SELECT id FROM decks WHERE name = ?", (payload.name,))
    if existing:
        raise HTTPException(400, f"A deck named \"{payload.name}\" already exists.")
    cur = db.execute(
        "INSERT INTO decks (name, format, notes, source) VALUES (?,?,?,'app')",
        (payload.name, payload.format, payload.notes),
    )
    return {"id": cur.lastrowid}


@router.get("/api/decks/{deck_id}")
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


@router.patch("/api/decks/{deck_id}")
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


@router.delete("/api/decks/{deck_id}")
def delete_deck(deck_id: int):
    db.execute("DELETE FROM decks WHERE id = ?", (deck_id,))
    return {"ok": True}


@router.post("/api/decks/{deck_id}/copy")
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


@router.get("/api/decks/{deck_id}/versions")
def list_versions(deck_id: int):
    return db.query(
        """SELECT id, label, card_count, created_at FROM deck_versions
           WHERE deck_id = ? ORDER BY id DESC""",
        (deck_id,),
    )


@router.post("/api/decks/{deck_id}/versions")
def save_version(deck_id: int, payload: dict | None = None):
    """Keep a checkpoint of the deck as it stands right now."""
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")
    label = ((payload or {}).get("label") or "").strip() or "manual checkpoint"
    version_id = snapshot_deck(deck_id, label)
    if version_id is None:
        raise HTTPException(400, "This deck is empty, so there's nothing to save.")
    return {"id": version_id}


@router.post("/api/decks/{deck_id}/versions/{version_id}/restore")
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


@router.delete("/api/decks/{deck_id}/versions/{version_id}")
def delete_version(deck_id: int, version_id: int):
    db.execute("DELETE FROM deck_versions WHERE id = ? AND deck_id = ?",
               (version_id, deck_id))
    return {"ok": True}


@router.post("/api/decks/{deck_id}/cards")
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


@router.patch("/api/decks/{deck_id}/cards/{scryfall_id}")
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


@router.delete("/api/decks/{deck_id}/cards/{scryfall_id}")
def remove_card(deck_id: int, scryfall_id: str):
    db.execute("DELETE FROM deck_cards WHERE deck_id = ? AND scryfall_id = ?",
               (deck_id, scryfall_id))
    return {"ok": True}


class BulkIn(BaseModel):
    text: str
    replace: bool = False


def add_entries(deck_id, entries):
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


@router.post("/api/decks/{deck_id}/bulk")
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

    return add_entries(deck_id, entries)


@router.get("/api/decks/{deck_id}/legality")
def deck_legality(deck_id: int):
    """Size, copies, bans, commanders and colour identity. See rules.py."""
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")
    return rules.check(deck)


@router.get("/api/decks/{deck_id}/combos")
def deck_combos(deck_id: int):
    if not db.query_one("SELECT 1 FROM decks WHERE id = ?", (deck_id,)):
        raise HTTPException(404, "No deck with that id.")
    try:
        return combos.find(deck_id)
    except combos.ComboError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/api/decks/{deck_id}/report")
def deck_report(deck_id: int):
    """Grades, speed, bracket and record in one place. See report.py."""
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(404, "No deck with that id.")
    brackets.refresh_list()
    return report.build(deck)


@router.get("/api/decks/{deck_id}/tokens")
def deck_tokens(deck_id: int):
    """Tokens and emblems the deck can make."""
    return tokens.for_cards([r["scryfall_id"] for r in db.query(
        f"SELECT scryfall_id FROM deck_cards WHERE deck_id = ? AND {NOT_MAYBE_BARE}",
        (deck_id,))])


class GameIn(BaseModel):
    result: str
    played_on: str = ""
    opponents: str = ""
    notes: str = ""


@router.get("/api/decks/{deck_id}/games")
def list_games(deck_id: int):
    games = db.query(
        "SELECT * FROM games WHERE deck_id = ? ORDER BY played_on DESC, id DESC",
        (deck_id,))
    tally = {r: sum(g["result"] == r for g in games) for r in ("win", "loss", "draw")}
    return {"games": games, **tally,
            "rate": round(100 * tally["win"] / len(games)) if games else None}


@router.post("/api/decks/{deck_id}/games")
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


@router.delete("/api/games/{game_id}")
def delete_game(game_id: int):
    db.execute("DELETE FROM games WHERE id = ?", (game_id,))
    return {"ok": True}


@router.get("/api/decks/{deck_id}/export", response_class=PlainTextResponse)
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
