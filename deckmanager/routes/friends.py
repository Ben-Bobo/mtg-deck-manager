"""Friends: sharing codes, trades, deck suggestions and loans."""

import json
import uuid

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from deckmanager import db
from deckmanager.cards import scryfall, tokens
from deckmanager.routes.decks import (DeckIn, add_entries, apply_changes, create_deck,
                                      free_name, snapshot_deck)
from deckmanager.routes.wishlist import wishlist
from deckmanager.social import play, share

router = APIRouter()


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


@router.get("/api/friends")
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


@router.post("/api/friends/me")
def set_my_name(payload: NameIn):
    db.set_setting("my_name", payload.name.strip()[:60])
    return share.me()


@router.patch("/api/friends/{friend_id}")
def rename_friend(friend_id: int, payload: NameIn):
    old, name = _friend(friend_id)["name"], payload.name.strip()[:60]
    if not name:
        raise HTTPException(400, "They need a name.")
    db.execute("UPDATE friends SET name = ? WHERE id = ?", (name, friend_id))
    db.execute("UPDATE loans SET friend = ? WHERE friend = ?", (name, old))
    return {"ok": True}


@router.delete("/api/friends/{friend_id}")
def remove_friend(friend_id: int):
    db.execute("DELETE FROM friends WHERE id = ?", (friend_id,))
    return {"ok": True}


class ShareIn(BaseModel):
    decks: list[int] = []
    wants: bool = True
    spares: str = "free"      # free | extras | none


@router.post("/api/share")
def make_share(payload: ShareIn):
    if payload.spares not in ("free", "extras", "none"):
        raise HTTPException(400, "Unknown choice for spare cards.")
    decks = [d for d in db.query("SELECT * FROM decks ORDER BY name") if d["id"] in payload.decks]
    return {"code": share.encode(
        "share", decks=[share.pack_deck(d) for d in decks],
        wants=[[c["need"], c["name"]] for c in wishlist()["cards"]] if payload.wants else [],
        spares=[] if payload.spares == "none" else
        [[s["n"], s["name"]] for s in share.spares(payload.spares == "extras")])}


@router.get("/api/decks/{deck_id}/share")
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


@router.post("/api/share/open")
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


@router.get("/api/friends/{friend_id}/decks/{ref}")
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


@router.post("/api/friends/{friend_id}/decks/{ref}/copy")
def copy_friend_deck(friend_id: int, ref: int):
    friend, deck = _friend_deck(friend_id, ref)
    name = free_name(f"{deck['name']} ({friend['name']})")
    deck_id = create_deck(DeckIn(name=name))["id"]
    leaders = {share.key(n) for n in deck["commanders"]}
    result = add_entries(deck_id, [
        {"name": n, "quantity": q, "section": "commander" if share.key(n) in leaders else ""}
        for q, n in deck["cards"]])
    return {"deck_id": deck_id, "name": name, "skipped": result["skipped"]}


@router.get("/api/friends/{friend_id}/decks/{ref}/tokens")
def friend_deck_tokens(friend_id: int, ref: int):
    _, deck = _friend_deck(friend_id, ref)
    rows = [{"name": n} for _, n in deck["cards"]]
    scryfall.resolve(rows)
    return tokens.for_cards([r["scryfall_id"] for r in rows if r.get("scryfall_id")])


class SuggestIn(BaseModel):
    note: str = ""
    changes: list[dict] = []


@router.post("/api/friends/{friend_id}/decks/{ref}/suggest")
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


@router.get("/api/decks/{deck_id}/feedback")
def deck_feedback(deck_id: int):
    return open_feedback(deck_id)


class AnswerIn(BaseModel):
    index: int | None = None      # None closes the whole set
    accept: bool = False


@router.post("/api/feedback/{feedback_id}")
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


@router.post("/api/loans")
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


@router.post("/api/loans/{loan_id}/returned")
def return_loan(loan_id: int):
    db.execute("UPDATE loans SET returned_at = CURRENT_TIMESTAMP WHERE id = ?", (loan_id,))
    return {"ok": True}
