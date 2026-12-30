"""What you own: importing, editing, searching, and single cards."""

import csv
import io
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from deckmanager import db
from deckmanager.cards import importer, roles, scryfall
from deckmanager.decks import rules
from deckmanager.decks.rules import NOT_MAYBE
from deckmanager.routes.decks import DeckIn, add_entries, create_deck, free_name

router = APIRouter()


@router.post("/api/import")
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
        name = free_name(Path(filename).stem or "Imported deck")
        deck_id = create_deck(DeckIn(name=name))["id"]
        return {"deck_id": deck_id, "deck_name": name, "format": kind,
                **add_entries(deck_id, rows)}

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


@router.post("/api/collection/cards")
def add_copies(payload: CopiesIn):
    """Add copies you own on top of what's there."""
    if payload.quantity < 1:
        raise HTTPException(400, "Add at least one copy.")
    return _edit_copies(payload, add=payload.quantity)


@router.patch("/api/collection/cards")
def set_copies(payload: CopiesIn):
    """Set how many copies of one printing, finish and binder you own."""
    return _edit_copies(payload, quantity=max(0, payload.quantity))


@router.get("/api/cardnames")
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


@router.get("/api/printings")
def card_printings(name: str):
    try:
        return scryfall.printings(name)
    except httpx.HTTPError:
        raise HTTPException(502, "Couldn't reach Scryfall for the printings.") from None


@router.get("/api/collection")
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


@router.get("/api/card/{scryfall_id}")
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


@router.get("/api/collection/export")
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


@router.get("/api/cardsearch")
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


class RolesIn(BaseModel):
    name: str
    roles: list[str] | None = None


@router.post("/api/roles")
def save_roles(payload: RolesIn):
    """Correct what a card counts as, everywhere. None goes back to the guess."""
    roles.save(payload.name, payload.roles)
    return {"ok": True}
