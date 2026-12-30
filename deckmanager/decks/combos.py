"""Finds combos in a decklist using Commander Spellbook.

https://commanderspellbook.com -- a public API that takes card names and needs
no key. Only names are sent: not quantities owned, prices, or deck titles.
"""

import re

import httpx

from deckmanager import db
from deckmanager.decks import rules

API = "https://backend.commanderspellbook.com/find-my-combos"
PAGE = "https://commanderspellbook.com/combo/"
HEADERS = {"User-Agent": "LocalMTGDeckManager/1.0", "Accept": "application/json"}

# Their "almost" list can run to hundreds for a five-colour deck.
ALMOST_LIMIT = 40

_cache = {}


class ComboError(Exception):
    """A lookup failure worth showing to the player."""


def _names(card_name):
    """A double-faced card may be referred to by its front face alone."""
    full = (card_name or "").lower()
    return {full, full.split(" // ")[0]}


def _shape(variant, have, owned):
    uses = [u["card"]["name"] for u in variant.get("uses") or []]
    missing = [n for n in uses if not (_names(n) & have)]
    return {
        "id": variant["id"],
        "url": f"{PAGE}{variant['id']}/",
        "cards": uses,
        "missing": [{"name": n, "owned": bool(_names(n) & owned)} for n in missing],
        # "Any sacrifice outlet" style slots, which name no particular card.
        "also_needs": [(r.get("template") or {}).get("name") or "another piece"
                       for r in variant.get("requires") or []],
        "produces": [p["feature"]["name"] for p in variant.get("produces") or []],
        "description": variant.get("description") or "",
        "prerequisites": "\n".join(filter(None, (
            variant.get("easyPrerequisites"), variant.get("notablePrerequisites")))),
        "popularity": variant.get("popularity") or 0,
    }


# What makes a combo one the brackets care about, rather than a nice synergy.
_ENDS_GAME = re.compile(r"infinite|wins? the game|loses? the game", re.I)


def _deck_names(deck_id):
    leaders = {c["name"] for c in rules.commanders(deck_id)}
    names = [r["name"] for r in db.query(
        """SELECT DISTINCT COALESCE(c.name, dc.name) AS name
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'
           ORDER BY name""", (deck_id,))]
    return leaders, names


def _key(leaders, names):
    return tuple(sorted(leaders)), tuple(n for n in names if n not in leaders)


def two_card(deck_id):
    """Two-card combos in the deck, or None if it hasn't been looked up as it
    stands. Reads what find() cached, so it never sends anything itself."""
    results = _cache.get(_key(*_deck_names(deck_id)))
    if results is None:
        return None
    found = []
    for variant in results.get("included") or []:
        uses = variant.get("uses") or []
        features = [p["feature"]["name"] for p in variant.get("produces") or []]
        if (sum(u.get("quantity") or 1 for u in uses) == 2 and not variant.get("requires")
                and any(_ENDS_GAME.search(f) for f in features)):
            found.append([u["card"]["name"] for u in uses])
    return found


def find(deck_id):
    leaders, names = _deck_names(deck_id)
    main = [n for n in names if n not in leaders]
    if not names:
        raise ComboError("This deck is empty.")
    if len(main) > 600:
        raise ComboError("That's too many different cards to check at once.")

    key = _key(leaders, names)
    if key not in _cache:
        try:
            resp = httpx.post(API, headers=HEADERS, timeout=45, json={
                "commanders": [{"card": n} for n in sorted(leaders)],
                "main": [{"card": n} for n in main],
            })
        except httpx.HTTPError:
            raise ComboError("Couldn't reach Commander Spellbook.") from None
        if resp.status_code == 429:
            raise ComboError("Commander Spellbook is busy. Try again in a minute.")
        if not resp.is_success:
            raise ComboError(f"Commander Spellbook returned {resp.status_code}.")
        try:
            results = resp.json()["results"]
        except (ValueError, KeyError, TypeError):
            raise ComboError("Commander Spellbook sent back something unexpected.") from None
        if len(_cache) > 20:
            _cache.clear()
        _cache[key] = results

    results = _cache[key]
    have = set().union(*(_names(n) for n in names))
    owned = set().union(set(), *(_names(r["name"]) for r in db.query(
        """SELECT DISTINCT COALESCE(c.name, ci.name) AS name FROM collection_items ci
           LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id""")))

    included = [_shape(v, have, owned) for v in results.get("included") or []]
    almost = [_shape(v, have, owned) for v in results.get("almostIncluded") or []]
    almost = [c for c in almost if c["missing"]]
    # Cards already owned first: those are free upgrades.
    almost.sort(key=lambda c: (not all(m["owned"] for m in c["missing"]),
                               -c["popularity"]))
    included.sort(key=lambda c: -c["popularity"])
    return {"included": included, "almost": almost[:ALMOST_LIMIT],
            "almost_total": len(almost)}
