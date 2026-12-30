"""Playgroup games: logging them, who's ahead, and who can sit down to play."""

import json

from deckmanager import db
from deckmanager.decks import brackets, rules
from deckmanager.social import share


def _known(match):
    """Tie typed names to people already known, so one player isn't two."""
    who = share.me()
    ids = {f["name"].lower(): f["share_id"] for f in
           db.query("SELECT name, share_id FROM friends")}
    if who["name"]:
        ids[who["name"].lower()] = who["id"]
    for p in match["players"]:
        p["pid"] = p["pid"] or ids.get(p["name"].lower(), "")
    return match


def record(match):
    """Save a game once, and add it to the record of each deck of yours in it."""
    if db.query_one("SELECT 1 FROM matches WHERE uid = ?", (match["uid"],)):
        return None
    _known(match)
    mine = share.me()["id"]
    match_id = db.execute(
        """INSERT INTO matches (uid, played_on, turns, minutes, notes, players)
           VALUES (?,?,?,?,?,?)""",
        (match["uid"], match["played_on"], match["turns"], match["minutes"],
         match["notes"], json.dumps(match["players"]))).lastrowid
    drawn = not any(p["won"] for p in match["players"])
    for i, p in enumerate(match["players"]):
        if p["owner"] != mine or not db.query_one(
                "SELECT 1 FROM decks WHERE id = ?", (p["ref"],)):
            continue
        others = ", ".join(
            f"{o['name']} ({o['commander'] or o['deck']})" if o["commander"] or o["deck"]
            else o["name"] for j, o in enumerate(match["players"]) if j != i)
        db.execute(
            """INSERT INTO games (deck_id, played_on, result, opponents, notes, match_id)
               VALUES (?,?,?,?,?,?)""",
            (p["ref"], match["played_on"],
             "draw" if drawn else "win" if p["won"] else "loss",
             others, match["notes"], match_id))
    return match_id


def delete(match_id):
    db.execute("DELETE FROM games WHERE match_id = ?", (match_id,))
    db.execute("DELETE FROM matches WHERE id = ?", (match_id,))


def matches():
    """Every game, newest first, with today's names for the people in them."""
    who = share.me()
    names = {f["share_id"]: f["name"] for f in db.query("SELECT name, share_id FROM friends")}
    names[who["id"]] = who["name"]
    rows = db.query("SELECT * FROM matches ORDER BY played_on DESC, id DESC")
    for row in rows:
        row["players"] = db.jload(row["players"], [])
        for p in row["players"]:
            p["name"] = names.get(p["pid"]) or p["name"]
            p["you"] = p["pid"] == who["id"]
    return rows


def standings(games):
    """Per player: games, wins, and the wins an even table would have given.
    Then your decks against each opponent, where either of you won."""
    people, versus = {}, {}
    mine = share.me()["id"]
    for game in games:
        for p in game["players"]:
            who = people.setdefault(p["pid"] or p["name"].lower(), {
                "name": p["name"], "you": p["you"], "games": 0, "wins": 0, "expected": 0})
            who["games"] += 1
            who["wins"] += p["won"]
            who["expected"] += 1 / len(game["players"])
            if p["owner"] != mine or not p["you"]:
                continue
            for o in game["players"]:
                if o is p:
                    continue
                v = versus.setdefault((p["ref"], o["pid"] or o["name"].lower()), {
                    "deck": p["deck"], "against": o["name"], "won": 0, "lost": 0, "games": 0})
                v["games"] += 1
                v["won"] += p["won"]
                v["lost"] += o["won"]
    for who in people.values():
        who["rate"] = round(100 * who["wins"] / who["games"])
        who["expected"] = round(who["expected"], 2)
    return {
        "players": sorted(people.values(), key=lambda w: (-w["wins"] / w["games"], -w["games"])),
        "versus": sorted(versus.values(), key=lambda v: -v["games"])[:30],
    }


def seats():
    """Everyone who might play, with the decks they could bring."""
    who = share.me()
    people = [{"pid": who["id"], "name": who["name"], "you": True, "friend": None, "decks": [
        {"ref": d["id"], "name": d["name"], "bracket": d["bracket"],
         "floor": brackets.assess(d)["floor"],
         "commanders": [c["name"] for c in leaders], "identity": rules.identity_of(leaders)}
        for d in db.query("SELECT * FROM decks ORDER BY name")
        for leaders in [rules.commanders(d["id"])]]}]
    for f in db.query("SELECT * FROM friends ORDER BY name"):
        people.append({"pid": f["share_id"], "name": f["name"], "you": False, "friend": f["id"],
                       "decks": [{k: d[k] for k in (
                           "ref", "name", "bracket", "floor", "commanders", "identity")}
                           for d in db.jload(f["data"], {}).get("decks", [])]})
    seen = {p["name"].lower() for p in people}
    for game in matches():
        for p in game["players"]:
            if p["name"].lower() not in seen:
                seen.add(p["name"].lower())
                people.append({"pid": p["pid"], "name": p["name"], "you": False,
                               "friend": None, "decks": []})
    return people
