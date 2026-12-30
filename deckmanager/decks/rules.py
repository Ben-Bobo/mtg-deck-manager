"""Deck construction rules: who the commanders are, and what isn't legal."""

import re

from deckmanager import db

WUBRG = "WUBRG"

# A maybeboard card is a candidate, not part of the deck. It lives in the same
# table so it keeps its printing and quantity, but it is excluded everywhere
# the question is "what is in this deck": size, stats, legality, exports, the
# buy list, and which copies you have committed. One spelling, used by every
# query that has to make that distinction.
MAYBE = "maybe"
NOT_MAYBE = "COALESCE(dc.category, '') != 'maybe'"
NOT_MAYBE_BARE = "COALESCE(category, '') != 'maybe'"

# format -> (deck size, exact size or a minimum, copies of one card allowed)
FORMATS = {"commander": (100, True, 1)}
DEFAULT_FORMAT = (60, False, 4)

ANY_NUMBER = re.compile(r"a deck can have any number of cards named", re.I)
UP_TO = re.compile(r"a deck can have up to (\w+) cards named", re.I)
WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten".split())}


def commanders(deck_id):
    return db.query(
        """SELECT dc.scryfall_id, COALESCE(c.name, dc.name) AS name,
                  c.color_identity, c.type_line, c.oracle_text, c.power, c.enriched,
                  c.image_small, c.image_normal
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND dc.is_commander = 1
           ORDER BY dc.rowid""",
        (deck_id,),
    )


def identity_of(cards):
    """Combined colour identity of one or more commanders, in WUBRG order."""
    found = set()
    for card in cards:
        found |= set(db.jload(card.get("color_identity"), []))
    return [c for c in WUBRG if c in found]


def _pair_line(card, pattern):
    """First match of a keyword line, ignoring its reminder text."""
    match = re.search(rf"^{pattern}(?= \(|$)", card.get("oracle_text") or "",
                      re.I | re.M)
    return match.groups()[0].lower() if match and match.groups() else bool(match)


def can_pair(a, b):
    """Whether two cards may share the command zone."""
    if _pair_line(a, "Partner") and _pair_line(b, "Partner"):
        return True
    if _pair_line(a, "Friends forever") and _pair_line(b, "Friends forever"):
        return True

    # "Partner—Survivors", "Partner—Friends forever": same label on both.
    group = _pair_line(a, r"Partner\s*[—–-]\s*(.+?)")
    if group and group == _pair_line(b, r"Partner\s*[—–-]\s*(.+?)"):
        return True

    for one, two in ((a, b), (b, a)):
        types = two.get("type_line") or ""
        named = _pair_line(one, "Partner with (.+?)")
        if named and named == (two.get("name") or "").lower():
            return True
        if _pair_line(one, "Choose a Background") and "Background" in types:
            return True
        if _pair_line(one, "Doctor's companion") and "Time Lord Doctor" in types:
            return True
    return False


def _can_lead(card):
    types = (card.get("type_line") or "").split(" // ")[0]
    if "can be your commander" in (card.get("oracle_text") or "").lower():
        return True
    if "Legendary" not in types:
        return False
    return ("Creature" in types or "Vehicle" in types or "Background" in types
            or ("Spacecraft" in types and card.get("power") is not None))


def set_commander(deck_id, scryfall_id, on=True, force=False):
    """Mark or unmark a commander, keeping a legal partner already in place.

    `force` keeps an existing commander without checking the pair: a pasted
    list that names two is taken at its word, and check() reports it if the
    two can't actually go together.
    """
    if on:
        current = [c for c in commanders(deck_id) if c["scryfall_id"] != scryfall_id]
        new = db.query_one(
            """SELECT COALESCE(c.name, dc.name) AS name, c.type_line, c.oracle_text
               FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
               WHERE dc.deck_id = ? AND dc.scryfall_id = ?""",
            (deck_id, scryfall_id),
        )
        if not new:
            return
        if not (len(current) == 1 and (force or can_pair(current[0], new))):
            db.execute("UPDATE deck_cards SET is_commander = 0 WHERE deck_id = ?",
                       (deck_id,))
    db.execute(
        "UPDATE deck_cards SET is_commander = ? WHERE deck_id = ? AND scryfall_id = ?",
        (int(on), deck_id, scryfall_id),
    )


def _copy_limit(card, default):
    text = card.get("oracle_text") or ""
    if "Basic" in (card.get("type_line") or "") or ANY_NUMBER.search(text):
        return None
    match = UP_TO.search(text)
    if match:
        return WORDS.get(match.group(1).lower(), default)
    return default


def check(deck):
    """Every construction problem in a deck, grouped into printable issues."""
    fmt = (deck["format"] or "commander").lower()
    size, exact, copies = FORMATS.get(fmt, DEFAULT_FORMAT)
    cards = db.query(
        """SELECT dc.scryfall_id, dc.quantity, dc.is_commander,
                  COALESCE(c.name, dc.name) AS name, c.color_identity,
                  c.type_line, c.oracle_text, c.legalities, c.enriched
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'
           ORDER BY name""",
        (deck["id"],),
    )
    if not cards:
        return {"checked": False, "reason": "Nothing to check yet: this deck is empty."}

    issues = []

    def issue(title, rows=()):
        issues.append({"title": title, "cards": list(rows)})

    def row(card, why):
        return {"name": card["name"], "scryfall_id": card["scryfall_id"], "why": why}

    total = sum(c["quantity"] for c in cards)
    if total < size:
        issue(f"{total} of {size} cards: {size - total} short")
    elif exact and total > size:
        issue(f"{total} cards: {total - size} over the {size}-card limit")

    leaders = commanders(deck["id"]) if fmt == "commander" else []
    identity = identity_of(leaders)
    if fmt == "commander":
        if not leaders:
            issue("No commander set, so colour identity can't be checked")
        bad = [c for c in leaders if c["enriched"] and not _can_lead(c)]
        if bad:
            issue("Can't be a commander", (row(c, c["type_line"]) for c in bad))
        if len(leaders) > 2 or (
            len(leaders) == 2 and all(c["enriched"] for c in leaders)
            and not can_pair(*leaders)
        ):
            issue("These can't be commanders together",
                  (row(c, "no matching partner ability") for c in leaders))

    known = [c for c in cards if c["enriched"]]
    banned, not_legal, limited = [], [], []
    for card in known:
        status = db.jload(card["legalities"], {}).get(fmt)
        if status == "banned":
            banned.append(row(card, f"banned in {fmt}"))
        elif status == "not_legal":
            not_legal.append(row(card, f"not legal in {fmt}"))
        elif status == "restricted" and card["quantity"] > 1:
            limited.append(row(card, "restricted to one copy"))
    if banned:
        issue(f"{len(banned)} banned card(s)", banned)
    if not_legal:
        issue(f"{len(not_legal)} card(s) not legal in this format", not_legal)

    # Copies are counted by name: two printings are still two of one card.
    by_name = {}
    for card in known:
        by_name.setdefault(card["name"], []).append(card)
    for group in by_name.values():
        limit = _copy_limit(group[0], copies)
        n = sum(c["quantity"] for c in group)
        if limit is not None and n > limit:
            limited.append(row(group[0], f"{n} copies, limit {limit}"))
    if limited:
        issue(f"{len(limited)} card(s) over the copy limit", limited)

    if leaders and all(c["enriched"] for c in leaders):
        off = []
        for card in known:
            extra = set(db.jload(card["color_identity"], [])) - set(identity)
            if extra and not card["is_commander"]:
                letters = "".join(c for c in WUBRG if c in extra)
                off.append(row(card, f"{letters} is outside the colour identity"))
        if off:
            issue(f"{len(off)} card(s) outside the colour identity", off)

    unknown = [c["name"] for c in cards if not c["enriched"]]
    return {
        "checked": True,
        "commander": " & ".join(c["name"] for c in leaders),
        "identity": identity,
        "total": total,
        "format": fmt,
        "issues": issues,
        "unknown": unknown,
        "ok": not issues and not unknown,
    }
