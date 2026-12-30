"""What to buy: one deck's missing cards, and the wishlist."""

from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from deckmanager import db
from deckmanager.cards import scryfall
from deckmanager.decks.rules import NOT_MAYBE
from deckmanager.routes.collection import CopiesIn, add_copies

router = APIRouter()


def _front(text):
    """Double-faced cards are stored as "Front // Back"; stores list the front."""
    return (text or "").split(" // ")[0].strip()


@router.get("/api/decks/{deck_id}/missing")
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


class WishIn(BaseModel):
    name: str
    quantity: int = 1
    scryfall_id: str | None = None


@router.get("/api/wishlist")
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


@router.post("/api/wishlist")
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


@router.delete("/api/wishlist")
def unwish(name: str):
    db.execute("DELETE FROM wishlist WHERE name = ?", (name,))
    return {"ok": True}


@router.post("/api/wishlist/got")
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
