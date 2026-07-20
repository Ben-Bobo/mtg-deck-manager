"""Reads a ManaBox CSV export into the collection and its deck binders.

A ManaBox export is a full snapshot, so re-importing replaces the collection
and refreshes any deck that came from a binder. Decks built inside the app are
left alone.
"""

import csv
import io

import db

REQUIRED = {"Name", "Scryfall ID", "Quantity"}


def _num(value, cast=float, default=None):
    try:
        return cast(str(value).strip())
    except (TypeError, ValueError):
        return default


def parse_csv(text):
    """Return (rows, error). Rows are normalized dicts."""
    # Strip a BOM if the file came from a spreadsheet export.
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))

    if not reader.fieldnames:
        return [], "That file has no header row."

    headers = {h.strip() for h in reader.fieldnames}
    missing = REQUIRED - headers
    if missing:
        return [], (
            "That doesn't look like a ManaBox export. Missing column(s): "
            + ", ".join(sorted(missing))
        )

    rows = []
    for raw in reader:
        clean = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        if not clean.get("Scryfall ID") or not clean.get("Name"):
            continue
        rows.append(
            {
                "binder_name": clean.get("Binder Name") or "Unsorted",
                "binder_type": (clean.get("Binder Type") or "").lower(),
                "name": clean["Name"],
                "set_code": clean.get("Set code", ""),
                "collector_number": clean.get("Collector number", ""),
                "foil": clean.get("Foil") or "normal",
                "rarity": clean.get("Rarity", ""),
                "quantity": _num(clean.get("Quantity"), int, 1) or 1,
                "scryfall_id": clean["Scryfall ID"],
                "purchase_price": _num(clean.get("Purchase price"), float, None),
                "condition": clean.get("Condition", ""),
                "language": clean.get("Language") or "en",
                "added": clean.get("Added", ""),
            }
        )
    return rows, None


def import_rows(rows, filename="upload.csv"):
    """Replace the collection and all binder-sourced decks with this snapshot."""
    conn = db.get_conn()

    # Clear the previous snapshot but keep app-built decks intact.
    conn.execute("DELETE FROM collection_items")
    conn.execute(
        "DELETE FROM deck_cards WHERE deck_id IN "
        "(SELECT id FROM decks WHERE source = 'manabox')"
    )

    deck_ids = {}
    deck_rows = 0

    for row in rows:
        conn.execute(
            """
            INSERT INTO collection_items (
                scryfall_id, name, set_code, collector_number, foil,
                condition, language, quantity, purchase_price, binder_name, added
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(scryfall_id, foil, condition, language, binder_name)
            DO UPDATE SET quantity = quantity + excluded.quantity
            """,
            (
                row["scryfall_id"], row["name"], row["set_code"],
                row["collector_number"], row["foil"], row["condition"],
                row["language"], row["quantity"], row["purchase_price"],
                row["binder_name"], row["added"],
            ),
        )

        # Placeholder card row so the UI has a name before Scryfall responds.
        conn.execute(
            """INSERT INTO cards (scryfall_id, name, set_code, collector_number,
                                  rarity, enriched)
               VALUES (?,?,?,?,?,0)
               ON CONFLICT(scryfall_id) DO NOTHING""",
            (row["scryfall_id"], row["name"], row["set_code"],
             row["collector_number"], row["rarity"]),
        )

        if row["binder_type"] == "deck":
            name = row["binder_name"]
            if name not in deck_ids:
                conn.execute(
                    """INSERT INTO decks (name, source) VALUES (?, 'manabox')
                       ON CONFLICT(name) DO UPDATE SET
                         source = 'manabox', updated_at = CURRENT_TIMESTAMP""",
                    (name,),
                )
                found = conn.execute(
                    "SELECT id FROM decks WHERE name = ?", (name,)
                ).fetchone()
                deck_ids[name] = found["id"]

            conn.execute(
                """INSERT INTO deck_cards (deck_id, scryfall_id, name, quantity)
                   VALUES (?,?,?,?)
                   ON CONFLICT(deck_id, scryfall_id)
                   DO UPDATE SET quantity = quantity + excluded.quantity""",
                (deck_ids[name], row["scryfall_id"], row["name"], row["quantity"]),
            )
            deck_rows += 1

    conn.commit()

    # Guess the commander: a legendary creature in a 100-card singleton deck.
    for deck_id in deck_ids.values():
        guess_commander(deck_id)

    new_cards = conn.execute(
        "SELECT COUNT(*) AS n FROM cards WHERE enriched = 0"
    ).fetchone()["n"]

    conn.execute(
        """INSERT INTO import_log (filename, rows, new_cards, decks_found)
           VALUES (?,?,?,?)""",
        (filename, len(rows), new_cards, len(deck_ids)),
    )
    conn.commit()

    return {
        "rows": len(rows),
        "decks": sorted(deck_ids.keys()),
        "deck_rows": deck_rows,
        "needs_lookup": new_cards,
    }


def guess_commander(deck_id):
    """Mark a legendary creature matching the deck name as the commander.

    Only runs on decks that are actually commander-sized, so a large bulk
    binder exported as a 'deck' doesn't get a random legend pinned to it.
    """
    deck = db.query_one("SELECT name FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        return

    size = db.query_one(
        "SELECT COALESCE(SUM(quantity), 0) AS n FROM deck_cards WHERE deck_id = ?",
        (deck_id,),
    )["n"]
    if not 90 <= size <= 110:
        return

    candidates = db.query(
        """SELECT dc.scryfall_id, dc.name, c.type_line, c.rarity, c.cmc
           FROM deck_cards dc
           LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ?""",
        (deck_id,),
    )

    legends = [
        c for c in candidates
        if c.get("type_line") and "Legendary" in c["type_line"]
        and "Creature" in c["type_line"]
    ]
    if not legends:
        return

    # A guess, not a rule — the deck view lets you reassign with one click.
    # Face commanders of precons are usually mythic; a name that echoes the
    # deck name is a weaker but useful signal; mana value breaks ties.
    deck_words = {w.lower().strip(",") for w in deck["name"].split() if len(w) > 3}

    def score(card):
        points = 0
        if (card.get("rarity") or "") == "mythic":
            points += 3
        card_words = {w.lower().strip(",") for w in card["name"].split()}
        if deck_words & card_words:
            points += 2
        return (points, card.get("cmc") or 0)

    best = max(legends, key=score)
    db.execute(
        "UPDATE deck_cards SET is_commander = 1 WHERE deck_id = ? AND scryfall_id = ?",
        (deck_id, best["scryfall_id"]),
    )
