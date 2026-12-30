"""Which tokens and emblems a set of cards can make, from Scryfall's links."""

import json

import httpx

from deckmanager import db
from deckmanager.cards import scryfall


def _slim(card):
    face = (card.get("card_faces") or [{}])[0]
    images = card.get("image_uris") or face.get("image_uris") or {}
    power, tough = (card.get(k) or face.get(k) for k in ("power", "toughness"))
    return {
        "id": card["id"], "name": card["name"].split(" // ")[0],
        "pt": f"{power}/{tough}" if power is not None and tough is not None else "",
        "colors": card.get("colors") or face.get("colors") or [],
        "text": card.get("oracle_text") or face.get("oracle_text") or "",
        "image": images.get("normal"),
    }


def for_cards(ids):
    """Tokens for these printings, each once. Looked up once, then kept."""
    ids = list(dict.fromkeys(ids))
    known = {r["scryfall_id"]: db.jload(r["tokens"], []) for r in
             db.query("SELECT * FROM card_tokens")}
    todo = [i for i in ids if i not in known]
    if todo:
        with httpx.Client(headers=scryfall.HEADERS, timeout=30) as client:
            links = {}
            for card in scryfall.collection(client, todo):
                links[card["id"]] = [
                    p["id"] for p in card.get("all_parts") or []
                    if p["id"] != card["id"] and (
                        p.get("component") == "token"
                        or (p.get("type_line") or "").startswith("Emblem"))]
            wanted = list(dict.fromkeys(t for made in links.values() for t in made))
            details = {c["id"]: _slim(c) for c in scryfall.collection(client, wanted)}
        for card_id, made in links.items():
            known[card_id] = [details[t] for t in made if t in details]
            db.execute("INSERT OR REPLACE INTO card_tokens VALUES (?, ?)",
                       (card_id, json.dumps(known[card_id])))
    # Printings differ only in art, so the same token from two cards is one.
    found = {}
    for card_id in ids:
        for token in known.get(card_id, []):
            found.setdefault((token["name"], token["pt"], tuple(token["colors"]),
                              token["text"]), token)
    return sorted(found.values(), key=lambda t: (t["name"], t["pt"]))
