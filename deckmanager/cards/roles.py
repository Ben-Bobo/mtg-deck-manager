"""Works out what job each card does in a deck, from its rules text.

This is pattern matching, not understanding: it gets the common phrasings and
will miss or misread some cards. A player's own answer for a card, saved in
card_roles, always wins over the guess.
"""

import json
import re

from deckmanager import db

# Rough Commander starting points, not rules.
TARGETS = {"lands": 36, "ramp": 10, "draw": 10, "removal": 10, "wipe": 3}
LABELS = {"lands": "Lands", "ramp": "Ramp", "draw": "Card draw",
          "removal": "Removal", "wipe": "Board wipes"}
CHOICES = ("ramp", "draw", "removal", "wipe")

_LAND = r"(?:land|plains|island|swamp|mountain|forest)"
_THING = r"(?:creature|artifact|enchantment|planeswalker|permanent|land|battle|vehicle|token)"
_N = r"(?:a|an|one|two|three|four|five|six|seven|x|that many|\d+)"

RAMP = [re.compile(p) for p in (
    r"\badds? (?:\{|one mana|two mana|three mana|x mana|an amount of|that much|an additional)",
    rf"search your library for [^.]*\b{_LAND}\b[^.]*onto the battlefield",
    rf"put [^.]*\bland cards? [^.]*onto the battlefield",
    r"(?<!controller )(?<!opponent )(?<!player )creates? [^.]*treasure token",
    r"play (?:an additional|two additional|any number of) lands?",
    r"spells (?:you cast|of the chosen \w+(?: you cast)?) cost \{?\w+\}? less",
)]
DRAW = [re.compile(p) for p in (
    rf"(?<!would )(?<!whenever you )(?<!when you )(?<!time you )(?<!if you )"
    rf"(?<!opponent )(?<!opponents )\bdraws? (?:{_N} (?:additional )?cards?|cards equal)",
    r"exile the top [^.]*cards? of your library[^.]*\.[^.]*you may (?:play|cast)",
    r"(?:look at|reveal) the top [^.]*of your library.{0,220}?into your hand",
)]
NOT_DRAW = re.compile(r"\b(?:each|target|an|that) opponent (?:may )?draws?\b[^.]*")
TARGETED = [re.compile(p) for p in (
    rf"(?:destroy|exile) (?:up to \w+ )?(?:another |other |\w+ )?targets? [^.]*",
    rf"return (?:up to \w+ )?(?:another |\w+ )?target [^.]*owner's hand",
    r"put target [^.]*?library",
    r"owner of target [^.]*?library",
    r"target [^.]*creature[^.]* gets? [-−–][^.]*",
    r"(?:target|each) (?:player|opponent) sacrifices [^.]*",
    r"deals? [^.]*damage (?:divided [^.]*)?(?:to|among) (?:any|up to \w+|\w+)? ?targets?[^.]*",
    r"fights? (?:up to one )?(?:another )?target [^.]*",
    r"counter target [^.]*(?:spell|ability)[^.]*",
)]
WIPE = [re.compile(p) for p in (
    rf"(?:destroy|exile) (?:all|each) (?!cards)[^.]*\b{_THING}s?\b[^.]*",
    rf"all [^.]*creatures get [-−–]",
    rf"each (?:other )?creature gets [-−–]",
    rf"damage to each (?:other )?(?:creature|nonblack|nonwhite|non\w+ creature|creature and)",
    rf"return all [^.]*\b{_THING}s?\b[^.]*owners?'s? hands?",
    rf"each player sacrifices (?:all|\w+) [^.]*{_THING}s",
)]


def _is_removal(text):
    for pattern in TARGETED:
        for match in pattern.finditer(text):
            hit = match.group(0)
            # Blinking your own things, or picking at a graveyard, isn't removal.
            if re.search(r"(?<!don't )(?<!not )\byou (?:control|own)\b", hit):
                continue
            if re.search(r"target (?:(?!draws?\b)[^.,])*\b(?:cards?|graveyards?)\b", hit):
                continue
            if hit.startswith("counter") or "damage" in hit or "sacrific" in hit \
                    or re.search(rf"{_THING}|spell", hit):
                return True
    return False


def guess(card):
    """Every role a card's own text suggests. A card can hold several."""
    types = (card.get("type_line") or "").split(" // ")[0]
    # Reminder text describes tokens and keywords, not the card.
    text = re.sub(r"\([^)]*\)", "", (card.get("oracle_text") or "").lower())
    found = []
    if "Land" in types:
        # Nearly every land taps for mana, and that isn't ramp.
        return found
    if any(p.search(text) for p in RAMP):
        found.append("ramp")
    if any(p.search(NOT_DRAW.sub("", text)) for p in DRAW):
        found.append("draw")
    removal = _is_removal(text)
    if removal:
        found.append("removal")
    if any(p.search(text) for p in WIPE) or (
            removal and re.search(r"^overload\b", text, re.M)):
        found.append("wipe")
    return found


def overrides():
    return {r["name"]: db.jload(r["roles"], [])
            for r in db.query("SELECT name, roles FROM card_roles")}


def roles_for(card, saved=None):
    saved = overrides() if saved is None else saved
    return saved[card["name"]] if card["name"] in saved else guess(card)


def save(name, roles):
    """Store the player's answer, or forget it when roles is None."""
    if roles is None:
        db.execute("DELETE FROM card_roles WHERE name = ?", (name,))
        return
    clean = [r for r in CHOICES if r in roles]
    db.execute(
        """INSERT INTO card_roles (name, roles) VALUES (?, ?)
           ON CONFLICT(name) DO UPDATE SET roles = excluded.roles""",
        (name, json.dumps(clean)),
    )


def tally(cards):
    """Counts per role against the targets. Tags each card with its roles."""
    saved = overrides()
    counts = dict.fromkeys(TARGETS, 0)
    for card in cards:
        card["roles"] = roles_for(card, saved)
        for role in card["roles"]:
            counts[role] += card["quantity"]
        if "Land" in (card.get("type_line") or "").split(" // ")[0]:
            counts["lands"] += card["quantity"]
    return [{"role": r, "label": LABELS[r], "n": counts[r], "target": TARGETS[r]}
            for r in TARGETS]
