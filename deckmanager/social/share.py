"""Share codes: decks, trade lists, feedback and game results between friends.

There is no server. One app writes a code, the player sends it however they
like, and the other app reads it. A code is compressed JSON, and holds card
names rather than ids or prices so that a deck fits in a chat message.

Codes come from other people's machines, so nothing in one is trusted: clean()
rebuilds the payload from the few fields it knows, checked and cut to size.
"""

import base64
import json
import re
import time
import uuid
import zlib

from deckmanager import db
from deckmanager.decks import brackets, rules

PREFIX = "DM1:"
MAX_CODE = 2_000_000
MAX_JSON = 8_000_000
MAX_CARDS = 20_000

ID = re.compile(r"[0-9a-f]{32}")


class ShareError(ValueError):
    """A code that can't be used, in words for the player."""


def me():
    """This player's name, and an id that stays the same if the name changes."""
    share_id = db.get_setting("share_id")
    if not share_id:
        share_id = uuid.uuid4().hex
        db.set_setting("share_id", share_id)
    return {"id": share_id, "name": db.get_setting("my_name") or ""}


def encode(kind, **body):
    who = me()
    if not who["name"]:
        raise ShareError("Add your name on the Friends page first, "
                         "so your friends know who it's from.")
    payload = {"kind": kind, "from": who, "at": time.strftime("%Y-%m-%d"), **body}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")


def decode(text):
    text = re.sub(r"\s+", "", text or "").strip("`")
    if not text.startswith(PREFIX):
        raise ShareError("That isn't a share code. They start with DM1:")
    if len(text) > MAX_CODE:
        raise ShareError("That code is too big to be a real one.")
    body = text[len(PREFIX):]
    try:
        packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        # Bounded, so a small code can't unpack into something enormous.
        unpacker = zlib.decompressobj()
        raw = unpacker.decompress(packed, MAX_JSON)
        if not unpacker.eof:
            raise ValueError
        return clean(json.loads(raw))
    except ShareError:
        raise
    except (ValueError, zlib.error, RecursionError, TypeError, AttributeError):
        raise ShareError("That code is incomplete or damaged. "
                         "Ask for it again, or send it as a file.") from None


# ----------------------------------------------------------------- checking

def _str(value, limit=200):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _int(value, low=0, high=999, default=0):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    return int(max(low, min(high, value)))


def _day(value):
    value = _str(value, 10)
    try:
        time.strptime(value, "%Y-%m-%d")
        return value
    except ValueError:
        return time.strftime("%Y-%m-%d")


def _id(value):
    return value if isinstance(value, str) and ID.fullmatch(value) else ""


def _list(value, limit):
    return value[:limit] if isinstance(value, list) else []


def _cards(value):
    found = []
    for row in _list(value, MAX_CARDS):
        if isinstance(row, list) and len(row) >= 2 and _str(row[1]):
            found.append([_int(row[0], 1, 999, 1), _str(row[1])])
    return found


def _deck(value):
    if not isinstance(value, dict) or not _str(value.get("name")):
        return None
    return {
        "ref": _int(value.get("ref"), 0, 2**53),
        "name": _str(value["name"], 120),
        "bracket": _int(value.get("bracket"), 0, 5) or None,
        "floor": _int(value.get("floor"), 1, 5, 1),
        "commanders": [_str(n) for n in _list(value.get("commanders"), 2) if _str(n)],
        "identity": [c for c in rules.WUBRG if c in _list(value.get("identity"), 5)],
        "cards": _cards(value.get("cards"))[:1000],
    }


def _player(value):
    if not isinstance(value, dict) or not _str(value.get("name")):
        return None
    return {
        "pid": _id(value.get("pid")), "name": _str(value["name"], 60),
        "deck": _str(value.get("deck"), 120), "owner": _id(value.get("owner")),
        "ref": _int(value.get("ref"), 0, 2**53),
        "commander": _str(value.get("commander"), 300),
        "bracket": _int(value.get("bracket"), 0, 5) or None,
        "life": _int(value.get("life"), -9999, 99999),
        "won": value.get("won") is True,
    }


def clean_match(value):
    """A finished game, from a code or from this app's own page."""
    players = [p for p in map(_player, _list(value.get("players"), 8)) if p]
    if len(players) < 2:
        raise ShareError("A game needs at least two named players.")
    if sum(p["won"] for p in players) > 1:
        raise ShareError("Only one player can win. Leave it as a draw instead.")
    return {
        "uid": _id(value.get("uid")) or uuid.uuid4().hex,
        "played_on": _day(value.get("played_on")),
        "turns": _int(value.get("turns")), "minutes": _int(value.get("minutes"), 0, 6000),
        "notes": _str(value.get("notes"), 500), "players": players,
    }


def clean(data):
    if not isinstance(data, dict):
        raise ShareError("That code is damaged.")
    sender = data.get("from") if isinstance(data.get("from"), dict) else {}
    who = {"id": _id(sender.get("id")), "name": _str(sender.get("name"), 60)}
    if not who["id"] or not who["name"]:
        raise ShareError("That code doesn't say who it's from.")
    kind = data.get("kind")
    out = {"kind": kind, "from": who, "at": _day(data.get("at"))}

    if kind == "share":
        out["decks"] = [d for d in map(_deck, _list(data.get("decks"), 300)) if d]
        out["wants"] = _cards(data.get("wants"))
        out["spares"] = _cards(data.get("spares"))
    elif kind == "deck":
        out["deck"] = _deck(data.get("deck"))
        if not out["deck"] or not out["deck"]["cards"]:
            raise ShareError("There's no deck in that code.")
    elif kind == "feedback":
        out.update(to=_id(data.get("to")), ref=_int(data.get("ref"), 0, 2**53),
                   uid=_id(data.get("uid")), note=_str(data.get("note"), 1000))
        out["changes"] = [
            {"action": c["action"], "name": _str(c.get("name")), "status": "open"}
            for c in _list(data.get("changes"), 200)
            if isinstance(c, dict) and c.get("action") in ("add", "remove")
            and _str(c.get("name"))]
        if not out["uid"] or not (out["changes"] or out["note"]):
            raise ShareError("There are no suggestions in that code.")
    elif kind == "match":
        out["match"] = clean_match(data.get("match") or {})
    else:
        raise ShareError("That code is from a newer version of Deck Manager. Update this one first.")
    return out


# ----------------------------------------------------------------- building

def pack_deck(deck):
    """A deck as it goes into a code. The maybeboard and notes stay private."""
    leaders = rules.commanders(deck["id"])
    return {
        "ref": deck["id"], "name": deck["name"], "bracket": deck["bracket"],
        "floor": brackets.assess(deck)["floor"],
        "commanders": [c["name"] for c in leaders], "identity": rules.identity_of(leaders),
        "cards": [[r["n"], r["name"]] for r in db.query(
            """SELECT COALESCE(c.name, dc.name) AS name, SUM(dc.quantity) AS n
               FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
               WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'
               GROUP BY 1 ORDER BY 1""", (deck["id"],))],
    }


def key(name):
    return (name or "").split(" // ")[0].strip().lower()


def spares(keep_one=False):
    """Cards owned that no deck is using and nobody has borrowed.

    With `keep_one`, only copies beyond the first you keep for yourself.
    """
    used = {}
    for r in db.query(
        """SELECT COALESCE(c.name, dc.name) AS name, SUM(dc.quantity) AS n
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE COALESCE(dc.category, '') != 'maybe' GROUP BY 1
           UNION ALL SELECT name, SUM(quantity) FROM loans
           WHERE direction = 'lent' AND returned_at IS NULL GROUP BY 1"""
    ):
        used[key(r["name"])] = used.get(key(r["name"]), 0) + r["n"]
    found = []
    for r in db.query(
        f"""SELECT c.name, SUM(ci.quantity) AS n, MIN({db.CARD_PRICE}) AS price,
                   MAX(c.scryfall_id) AS scryfall_id
            FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
            WHERE COALESCE(c.type_line, '') NOT LIKE 'Basic %'
              AND COALESCE(c.type_line, '') NOT LIKE '%Token%'
            GROUP BY c.name ORDER BY c.name"""
    ):
        taken = used.get(key(r["name"]), 0)
        free = r["n"] - (max(1, taken) if keep_one else taken)
        if free > 0:
            found.append({**r, "n": free})
    return found


def swap(friend, wants, mine):
    """What this friend has that you want, and what you have that they want."""
    data = db.jload(friend["data"], {})
    theirs = {key(n): q for q, n in data.get("spares", [])}
    they_want = {key(n): q for q, n in data.get("wants", [])}
    get = [{"name": w["name"], "n": min(w["need"], theirs[key(w["name"])]),
            "price": w["price"], "scryfall_id": w["scryfall_id"]}
           for w in wants if key(w["name"]) in theirs]
    give = [{"name": s["name"], "n": min(s["n"], they_want[key(s["name"])]),
             "price": s["price"], "scryfall_id": s["scryfall_id"]}
            for s in mine if key(s["name"]) in they_want]
    return get, give
