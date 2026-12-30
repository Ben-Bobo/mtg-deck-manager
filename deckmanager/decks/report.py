"""The deck report card: how a deck runs, measured rather than judged.

Consistency and Balance get letters because more of them is always better.
Speed, power and results are shown as plain facts: a slow deck or a bracket 2
deck isn't a bad one. There is no overall score, because nothing here can see
whether the cards work together.
"""

import random
import statistics

from deckmanager import db
from deckmanager.cards import roles
from deckmanager.decks import brackets

GAMES = 3000
LAST_TURN = 12
MIN_CARDS = 80        # a half-built list would only be graded on being unfinished
FLOOD = 7             # this many lands in the first eleven cards
# Share of games with a smooth start. A stock 36 lands and 10 cheap ramp comes out
# at about 0.86, 24 lands at 0.60, and 50 lands at 0.73.
CONSISTENCY = ((0.86, "A"), (0.80, "B"), (0.72, "C"), (0.62, "D"))
BALANCE = ((0.95, "A"), (0.85, "B"), (0.70, "C"), (0.55, "D"))


def _letter(value, scale):
    return next((letter for mark, letter in scale if value >= mark), "F")


def _is_land(card):
    faces = (card.get("type_line") or "").split(" // ")
    # A modal double-faced card with a land on the back can always be a land drop.
    return "Land" in faces[0] or (
        card.get("layout") == "modal_dfc" and any("Land" in f for f in faces[1:]))


def simulate(cards, games=GAMES):
    """Play out the opening turns many times over and count what happened.

    Everyone draws on turn one, as in a multiplayer game. The first mulligan is
    free. Colours, tapped lands and card draw are ignored.
    """
    library, leader = [], None
    for card in cards:
        cmc = int(card.get("cmc") or 0)
        if card["is_commander"]:
            leader = max(cmc, leader or 0)
            continue
        ramp = 0
        if "ramp" in card["roles"]:
            ramp = 2 if "{c}{c}" in (card.get("oracle_text") or "").lower() else 1
        library += [(_is_land(card), cmc, ramp)] * card["quantity"]

    # Seeded, so the same list always gets the same report.
    rng = random.Random(7)
    playable = short = flooded = 0
    arrivals = []
    for _ in range(games):
        for mulligans in range(4):
            drawn = rng.sample(library, min(len(library), 7 + LAST_TURN))
            ok = 2 <= sum(c[0] for c in drawn[:7]) <= 5
            if mulligans == 0:
                playable += ok
            if ok:
                break
        hand, rest = drawn[:7], drawn[7:]
        for _ in range(mulligans - 1):
            # Put back the dearest spell, or a land if that's all there is.
            hand.remove(max(hand, key=lambda c: (not c[0], c[1])))

        early = hand + rest[:4]
        lands = sum(c[0] for c in early)
        cheap = sum(1 for c in early if not c[0] and c[2] and c[1] <= 2)
        if lands + cheap < 4:
            short += 1
        elif lands >= FLOOD:
            flooded += 1

        if leader is None:
            continue
        in_play = extra = 0
        for turn in range(1, LAST_TURN + 1):
            hand += rest[turn - 1:turn]
            land = next((c for c in hand if c[0]), None)
            if land:
                hand.remove(land)
                in_play += 1
            mana = in_play + extra
            if mana >= leader:
                break
            for card in sorted((c for c in hand if c[2] and not c[0]), key=lambda c: c[1]):
                if card[1] <= mana:
                    mana -= card[1]
                    extra += card[2]
                    hand.remove(card)
        else:
            turn = LAST_TURN + 1
        arrivals.append(turn)

    return {
        "playable": playable / games, "short": short / games, "flooded": flooded / games,
        "smooth": 1 - (short + flooded) / games,
        "commander_turn": int(statistics.median(arrivals)) if arrivals else None,
    }


def _consistency(sim):
    if sim["flooded"] > sim["short"]:
        advice = "Flooding is the bigger risk, so a few lands could become spells."
    elif sim["smooth"] < CONSISTENCY[1][0]:
        advice = "Running short is the bigger risk, so add lands or cheap ramp."
    else:
        advice = "The mana base is doing its job."
    return {"grade": _letter(sim["smooth"], CONSISTENCY), "advice": advice,
            **{k: round(sim[k] * 100) for k in ("smooth", "playable", "short", "flooded")}}


def _balance(tally):
    parts, short = [], []
    for row in tally:
        ratio = min(1, row["n"] / row["target"])
        if row["role"] == "lands" and row["n"] > row["target"] + 5:
            ratio = row["target"] / row["n"]
        parts.append(ratio)
        if row["n"] < row["target"]:
            short.append({"label": row["label"], "by": row["target"] - row["n"]})
    score = sum(parts) / len(parts)
    return {"grade": _letter(score, BALANCE), "score": round(score * 100), "roles": tally,
            "short": sorted(short, key=lambda s: -s["by"])}


def _speed(cards, sim):
    spells = [c for c in cards if not _is_land(c)]
    n = sum(c["quantity"] for c in spells)
    average = sum((c["cmc"] or 0) * c["quantity"] for c in spells) / n if n else 0
    return {
        "label": "Fast" if average < 2.6 else "Medium" if average <= 3.4 else "Slow",
        "average": round(average, 2),
        "cheap_ramp": sum(c["quantity"] for c in spells
                          if "ramp" in c["roles"] and (c["cmc"] or 0) <= 2),
        "commander_turn": sim["commander_turn"], "last_turn": LAST_TURN,
    }


def _results(deck_id):
    games = {r["result"]: r["n"] for r in db.query(
        "SELECT result, COUNT(*) AS n FROM games WHERE deck_id = ? GROUP BY result",
        (deck_id,))}
    total = sum(games.values())
    return {"win": games.get("win", 0), "loss": games.get("loss", 0),
            "draw": games.get("draw", 0), "games": total,
            "rate": round(100 * games.get("win", 0) / total) if total else None}


def build(deck):
    cards = db.query(
        """SELECT dc.quantity, dc.is_commander, COALESCE(c.name, dc.name) AS name,
                  c.type_line, c.oracle_text, c.cmc, c.layout, c.enriched
           FROM deck_cards dc LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND COALESCE(dc.category, '') != 'maybe'""", (deck["id"],))
    result = {"bracket": brackets.assess(deck), "results": _results(deck["id"]),
              "graded": False, "reason": ""}
    total = sum(c["quantity"] for c in cards)
    unknown = sum(c["quantity"] for c in cards if not c["enriched"])
    if (deck["format"] or "commander").lower() != "commander":
        result["reason"] = "Grades are only worked out for Commander decks."
    elif total < MIN_CARDS:
        result["reason"] = f"Grades appear once the deck has {MIN_CARDS} cards. It has {total}."
    elif unknown > total * 0.1:
        result["reason"] = (f"{unknown} cards have no details yet. "
                            "Run a lookup on the Import screen first.")
    else:
        tally = roles.tally(cards)
        sim = simulate(cards)
        result.update(graded=True, consistency=_consistency(sim),
                      balance=_balance(tally), speed=_speed(cards, sim))
    return result


def for_prompt(deck):
    """The report as a few lines for Deck Lab."""
    r = build(deck)
    b, lines = r["bracket"], []
    if r["graded"]:
        c, s = r["consistency"], r["speed"]
        lines.append(
            f"Simulated openings: {c['smooth']}% start smoothly, {c['short']}% are short of "
            f"mana by turn four, {c['flooded']}% flood. Average mana value {s['average']}.")
    if (deck["format"] or "commander").lower() == "commander":
        why = "; ".join(f"{x['title']}: {', '.join(c['name'] for c in x['cards'])}"
                        for x in b["reasons"])
        lines.append(f"Commander Bracket, judged by the list alone: {b['floor']} "
                     f"({b['name']}){' or higher' if b['floor'] < 5 else ''}"
                     f"{'. ' + why if why else ''}.")
        if b["yours"]:
            lines.append(
                f"The player wants this to be a bracket {b['yours']} ({b['yours_name']}) deck: "
                f"{brackets.LIMITS[b['yours']]}. Don't suggest cards that break that.")
    return lines
