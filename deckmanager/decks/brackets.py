"""Works out the lowest Commander Bracket a decklist fits.

Follows the Commander Format Panel's update of 14 December 2026:
https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026

A list can only rule brackets out. The rest is what the player means the deck
to do, so this reports a floor and the cards behind it, never a verdict.
"""

import json
import re
import time

import httpx

from deckmanager import db
from deckmanager.cards import scryfall
from deckmanager.decks import combos

RULES_DATE = "2026-12-14"
NAMES = {1: "Exhibition", 2: "Battlecruiser", 3: "Clash", 4: "High-Power", 5: "Unlimited"}

# What each bracket allows, in the words Deck Lab passes to a model.
LIMITS = {
    1: "no Game Changers, no two-card combos, at most one extra-turn card, no mass land denial",
    2: "no Game Changers, no two-card combos, at most one extra-turn card, no mass land denial",
    3: "at most three Game Changers and none of them fast mana, no two-card combos, "
       "at most one extra-turn card, no mass land denial",
    4: "at most six Game Changers with at most three of them fast mana, no mass land denial",
    5: "no restrictions",
}

# The list as of RULES_DATE, for when Scryfall has never been reached.
BUNDLED = """Ad Nauseam|Ancient Tomb|Aura Shards|Bolas's Citadel|Braids, Cabal Minion
Chrome Mox|Crop Rotation|Cyclonic Rift|Demonic Consultation|Demonic Tutor
Displacer Kitten|Drannith Magistrate|Enlightened Tutor|Entomb|Farewell
Field of the Dead|Fierce Guardianship|Force of Will|Gaea's Cradle|Gamble
Gemstone Caverns|Gifts Ungiven|Glacial Chasm|Grand Arbiter Augustin IV|Grim Monolith
Griselbrand|Humility|Imperial Seal|Intuition|Jeska's Will|Lion's Eye Diamond|Mana Drain
Mana Vault|Mishra's Workshop|Mox Amber|Mox Diamond|Mox Opal|Mystical Tutor
Narset, Parter of Veils|Natural Order|Necropotence|Notion Thief|Opposition Agent
Orcish Bowmasters|Rhystic Study|Seedborn Muse|Serra's Sanctum|Smothering Tithe
Survival of the Fittest|Sylvan Primordial|Tainted Pact|Teferi's Protection
Tergrid, God of Fright|Thassa's Oracle|The One Ring|The Tabernacle at Pendrell Vale
Underworld Breach|Vampiric Tutor|Worldly Tutor""".replace("\n", "|").split("|")

# The panel's "Permanent Fast Mana" category. Scryfall doesn't mark it, so a
# card added to it later has to be added here by hand.
FAST_MANA = {n.lower() for n in (
    "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns", "Grim Monolith",
    "Lion's Eye Diamond", "Mana Vault", "Mishra's Workshop", "Mox Amber", "Mox Diamond",
    "Mox Opal", "Serra's Sanctum")}

EXTRA_TURN = re.compile(r"\btakes? (?:an|one|two|three|x|that many) extra turns?\b")

# The panel doesn't define mass land denial. This covers wiping, bouncing or
# locking down everyone's lands, and overwriting what they tap for.
_LANDS = r"\b(?:lands|plains|islands|swamps|mountains|forests)\b"
LAND_DENIAL = [re.compile(p) for p in (
    rf"(?:destroy|exile) all (?:(?!except)[^.])*{_LANDS}(?! you control)",
    r"(?:destroy|exile|return) all (?:other )?permanents(?=[.,]| to | at | other than)(?![^.]*\bexcept\b)",
    rf"each player [^.]*sacrifices (?!two|three)[^.]*{_LANDS}",
    rf"return all (?:(?!except)[^.])*{_LANDS}[^.]*owners?'",
    r"lands are (?:plains|islands|swamps|mountains|forests)\b(?! in addition)",
    r"(?<!target )lands don't untap during",
)]
LAND_DENIAL_NAMES = {n.lower() for n in (
    "Balance", "Balancing Act", "Bend or Break", "Burning of Xinye", "Cataclysm",
    "Contamination", "Desolation", "Sway of the Stars", "Thoughts of Ruin",
    "Wake of Destruction", "Worldpurge",
    "Fall of the Thran", "Global Ruin", "Hokori, Dust Drinker", "Infernal Darkness",
    "Keldon Firebombers", "Land Equilibrium", "Limited Resources", "Magus of the Balance",
    "Mana Breach", "Mana Vortex", "Naked Singularity", "Overburden", "Quicksilver Fountain",
    "Reality Twist", "Realm Razer", "Restore Balance", "Ritual of Subdual", "Stasis",
    "Static Orb", "Storm Cauldron", "Sunder", "Winter Moon", "Winter Orb")}
# These give a basic back for each land they take.
NOT_LAND_DENIAL = {"from the ashes", "wave of vitriol"}

_MAX_AGE = 7 * 86400
_RETRY_AFTER = 3600
_last_try = 0.0


def _front(name):
    return (name or "").split(" // ")[0].strip().lower()


def refresh_list():
    """Pull the Game Changers list from Scryfall when ours is over a week old.

    Fetched as a list of names rather than kept per card, so a change to it
    reaches every cached printing with one request.
    """
    global _last_try
    saved = db.jload(db.get_setting("game_changers"), {})
    if time.time() - saved.get("at", 0) < _MAX_AGE:
        return
    if _last_try and time.monotonic() - _last_try < _RETRY_AFTER:
        return
    _last_try = time.monotonic()
    names, page = [], 1
    try:
        with httpx.Client(headers=scryfall.HEADERS, timeout=8) as client:
            while True:
                resp = scryfall._get(client, "/cards/search",
                                     {"q": "is:gamechanger", "unique": "cards", "page": page},
                                     retries=1)
                resp.raise_for_status()
                body = resp.json()
                names += [c["name"] for c in body["data"]]
                if not body.get("has_more"):
                    break
                page += 1
    except (httpx.HTTPError, ValueError, KeyError):
        return  # the last list, or the bundled one, still stands
    if names:
        db.set_setting("game_changers", json.dumps({"at": time.time(), "names": names}))


def game_changers():
    """(front-face names in lower case, the date the list is from)."""
    saved = db.jload(db.get_setting("game_changers"), {})
    if saved.get("names"):
        day = time.strftime("%Y-%m-%d", time.localtime(saved.get("at", 0)))
        return {_front(n) for n in saved["names"]}, day
    return {_front(n) for n in BUNDLED}, RULES_DATE


def _text(card):
    return re.sub(r"\([^)]*\)", "", (card.get("oracle_text") or "").lower())


def is_land_denial(card):
    name = _front(card["name"])
    return name in LAND_DENIAL_NAMES or (name not in NOT_LAND_DENIAL and any(
        p.search(_text(card)) for p in LAND_DENIAL))


def assess(deck):
    """The bracket floor for a deck, and each reason for it. No network calls."""
    cards = db.query(
        """SELECT dc.scryfall_id, dc.quantity, COALESCE(c.name, dc.name) AS name,
                  c.oracle_text, c.enriched
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'
           ORDER BY name""", (deck["id"],))
    listed, as_of = game_changers()
    changers = [c for c in cards if _front(c["name"]) in listed]
    fast = [c for c in changers if _front(c["name"]) in FAST_MANA]
    turns = [c for c in cards if EXTRA_TURN.search(_text(c))]
    denial = [c for c in cards if is_land_denial(c)]
    pairs = combos.two_card(deck["id"])   # None until the player asks for a lookup

    reasons = []

    def reason(floor, title, why, found):
        reasons.append({"floor": floor, "title": title, "why": why, "cards": [
            {"name": c["name"], "scryfall_id": c.get("scryfall_id")} for c in found]})

    def count(n, one, many=None):
        return f"{n} {one if n == 1 else many or one + 's'}"

    if changers:
        n = len(changers)
        reason(5 if n > 6 else 4 if n > 3 else 3, count(n, "Game Changer"),
               "Brackets 1 and 2 allow none, bracket 3 up to three, bracket 4 up to six.",
               changers)
    if fast:
        reason(5 if len(fast) > 3 else 4, count(len(fast), "fast mana Game Changer"),
               "Bracket 3 and below allow none, bracket 4 up to three.", fast)
    if pairs:
        reason(4, count(len(pairs), "two-card combo"),
               "Only brackets 4 and 5 allow combos you mean to assemble.",
               [{"name": " + ".join(p)} for p in pairs])
    if turns:
        many = len(turns) > 1
        reason(4 if many else 1, count(len(turns), "extra-turn card"),
               "Below bracket 4, the guide is one at most." if many else
               "One is fine anywhere, unless the deck is built to reuse it.", turns)
    if denial:
        reason(5, count(len(denial), "mass land denial card"),
               "Only bracket 5 allows it.", denial)

    floor = max([r["floor"] for r in reasons], default=1)
    reasons.sort(key=lambda r: -r["floor"])
    yours = deck.get("bracket")
    return {
        "floor": floor, "name": NAMES[floor], "reasons": reasons,
        "combos_checked": pairs is not None,
        "yours": yours, "yours_name": NAMES.get(yours),
        "too_low": bool(yours and yours < floor),
        "names": NAMES, "list_date": as_of, "rules_date": RULES_DATE,
        "unknown": sum(not c["enriched"] for c in cards),
    }
