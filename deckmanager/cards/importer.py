"""Reads card lists into the collection and its deck binders.

A ManaBox export is a full snapshot, so re-importing replaces the collection
and refreshes any deck that came from a binder. Decks built inside the app are
left alone. Moxfield and Archidekt CSVs and plain card lists are read too; those
don't say which printing by Scryfall id, so scryfall.resolve() fills that in.

Changes made to the collection inside the app survive a re-import. Each one is
kept in collection_edits as "the file said base_qty, the player says qty". If
the next file still says base_qty, the player's number stands; if the file has
moved, the file is newer and wins.
"""

import csv
import io
import re

from deckmanager import db

APP_BINDER = "Added in app"

KEY = ("scryfall_id", "foil", "condition", "language", "binder_name")
KEY_WHERE = " AND ".join(f"COALESCE({k}, '') = ?" for k in KEY)
DETAILS = ("name", "set_code", "collector_number", "purchase_price", "added")

# Column names seen across ManaBox, Moxfield, Archidekt and similar exports.
COLUMNS = {
    "quantity": ("quantity", "count", "qty", "amount"),
    "name": ("name", "card name", "card"),
    "scryfall_id": ("scryfall id", "scryfall_id", "scryfallid"),
    "set_code": ("set code", "edition code", "set", "edition"),
    "collector_number": ("collector number", "card number", "number"),
    "foil": ("foil", "finish", "printing"),
    "rarity": ("rarity",),
    "condition": ("condition",),
    "language": ("language",),
    "purchase_price": ("purchase price", "price paid"),
    "added": ("added", "date added"),
    "binder_name": ("binder name", "folder name"),
    "binder_type": ("binder type",),
}
CONDITIONS = {
    "nm": "near_mint", "m": "mint", "lp": "light_played",
    "lightly_played": "light_played", "good_(lightly_played)": "light_played",
    "mp": "played", "moderately_played": "played", "hp": "poor",
    "heavily_played": "poor", "dmg": "poor", "d": "poor", "damaged": "poor",
}
LANGUAGES = {
    "english": "en", "spanish": "es", "french": "fr", "german": "de",
    "italian": "it", "portuguese": "pt", "japanese": "ja", "korean": "ko",
    "russian": "ru", "chinese simplified": "zhs", "simplified chinese": "zhs",
    "chinese traditional": "zht", "traditional chinese": "zht",
    "jp": "ja", "kr": "ko", "cs": "zhs", "ct": "zht", "sp": "es",
}


def _num(value, cast=float, default=None):
    try:
        return cast(str(value).strip().lstrip("$"))
    except (TypeError, ValueError):
        return default


def _finish(value):
    value = (value or "").strip().lower()
    if "etched" in value:
        return "etched"
    if value in ("", "normal", "nonfoil", "non-foil", "false", "no", "0", "regular"):
        return "normal"
    return "foil"


def _condition(value):
    slug = (value or "").strip().lower().replace(" ", "_")
    return CONDITIONS.get(slug, slug)


def _language(value):
    value = (value or "").strip().lower()
    return LANGUAGES.get(value, value) or "en"


# ------------------------------------------------------------- plain lists

SECTION_HEADERS = {
    "deck", "commander", "commanders", "sideboard", "maybeboard", "considering",
    "companion", "about", "tokens", "main", "mainboard",
    "creature", "creatures", "instant", "instants", "sorcery", "sorceries",
    "artifact", "artifacts", "enchantment", "enchantments", "planeswalker",
    "planeswalkers", "battle", "battles", "land", "lands",
}
ASIDE = {"sideboard", "maybeboard", "considering"}
SKIPPED = {"about", "tokens"}

LINE = re.compile(r"^(?:(\d+)\s*[xX]?\s+)?(.+)$")
PRINTING = re.compile(r"\s*\(([A-Za-z0-9]{2,6})\)\s*([\w★†\-]+)?\s*$")
BRACKETS = re.compile(r"\s*\[([^\]]*)\]\s*[\w\-]*\s*$")


def parse_decklist(text):
    """Read a pasted list into dicts of quantity, name, printing and section.

    `section` is "commander", "maybe" (sideboards and maybeboards) or "".
    """
    entries, section = [], ""

    for raw in (text or "").lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line or line.startswith(("//", "#")):
            continue

        bare = re.sub(r"\s*[(\[]\d+[)\]]$", "", line.rstrip(":").strip()).strip().lower()
        if bare in SECTION_HEADERS:
            section = ("commander" if bare.startswith("commander")
                       else "maybe" if bare in ASIDE
                       else "skip" if bare in SKIPPED else "")
            continue
        if section == "skip":
            continue

        here = section
        if line.upper().startswith("SB:"):
            line, here = line[3:].strip(), "maybe"

        # Archidekt appends ^tag,#colour^ and [Category{flags}].
        line = re.sub(r"\s*\^[^^]*\^", "", line)
        flags = {f.lower() for f in re.findall(r"\*([^*]+)\*", line)}
        line = re.sub(r"\s*\*[^*]*\*", "", line).strip()
        if flags & {"cmdr", "commander"}:
            here = "commander"

        match = LINE.match(line)
        if not match:
            continue
        name = match.group(2).strip()

        category = BRACKETS.search(name)
        if category:
            name = name[:category.start()].strip()
            label = category.group(1).lower()
            if label.startswith("commander"):
                here = "commander"
            elif label.startswith(tuple(ASIDE)):
                here = "maybe"

        set_code = number = ""
        printing = PRINTING.search(name)
        if printing:
            name = name[:printing.start()].strip()
            set_code = printing.group(1).upper()
            number = printing.group(2) or ""

        quantity = int(match.group(1) or 1)
        if name and quantity:
            entries.append({
                "quantity": quantity, "name": name, "section": here,
                "set_code": set_code, "collector_number": number,
                "foil": ("etched" if flags & {"e", "etched"}
                         else "foil" if flags & {"f", "foil"} else "normal"),
            })
    return entries


# --------------------------------------------------------------------- files

def _row(**given):
    return {
        "binder_name": "Unsorted", "binder_type": "", "name": "", "set_code": "",
        "collector_number": "", "foil": "normal", "rarity": "", "quantity": 1,
        "scryfall_id": "", "purchase_price": None, "condition": "",
        "language": "en", "added": "", "section": "", **given,
    }


def parse_file(text, filename=""):
    """Return (format name, rows, error). Rows are normalized dicts."""
    # Strip a BOM if the file came from a spreadsheet export.
    text = text.lstrip("\ufeff")
    if text.lower().startswith("sep="):
        text = text.split("\n", 1)[-1]
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if not first:
        return "", [], "That file is empty."

    delimiter = max(",;\t", key=first.count)
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    headers = {(h or "").strip().lower(): h for h in reader.fieldnames or []}
    columns = {
        field: next((headers[n] for n in names if n in headers), None)
        for field, names in COLUMNS.items()
    }

    if not columns["name"] or not (columns["quantity"] or columns["scryfall_id"]):
        if filename.lower().endswith(".csv"):
            return "", [], ("That CSV needs at least a name column and a quantity "
                            "column. ManaBox, Moxfield and Archidekt exports all work.")
        rows = [_row(**e) for e in parse_decklist(text)]
        return "Card list", rows, None if rows else "Couldn't find any card lines in that."

    if {"edition name", "edition code", "multiverse id"} & set(headers):
        kind = "Archidekt"
    elif "tradelist count" in headers or {"count", "edition"} <= set(headers):
        kind = "Moxfield"
    elif {"scryfall id", "quantity"} <= set(headers):
        kind = "ManaBox"
    else:
        kind = "CSV"

    rows = []
    for raw in reader:
        def get(field):
            value = raw.get(columns[field]) if columns[field] else ""
            return value.strip() if isinstance(value, str) else ""

        quantity = _num(get("quantity"), int, 1) or 1
        if not get("name") or quantity < 0:
            continue
        # ManaBox values are already in the stored form; leave them untouched
        # so a re-import matches the rows from the one before.
        same = kind == "ManaBox"
        rows.append(_row(
            binder_name=get("binder_name") or "Unsorted",
            binder_type=get("binder_type").lower(),
            name=get("name"),
            set_code=get("set_code") if same else get("set_code").upper(),
            collector_number=get("collector_number"),
            foil=(get("foil") or "normal") if same else _finish(get("foil")),
            rarity=get("rarity"),
            quantity=quantity,
            scryfall_id=get("scryfall_id"),
            purchase_price=_num(get("purchase_price")),
            condition=get("condition") if same else _condition(get("condition")),
            language=(get("language") or "en") if same else _language(get("language")),
            added=get("added"),
        ))
    return kind, rows, None if rows else "That file has a header but no card rows."


# ------------------------------------------------------------ editing copies

def _key(row):
    return tuple(row.get(k) or "" for k in KEY)


def _insert_copies(conn, row, quantity):
    conn.execute(
        """INSERT INTO collection_items (
               scryfall_id, foil, condition, language, binder_name,
               name, set_code, collector_number, purchase_price, added, quantity
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(scryfall_id, foil, condition, language, binder_name)
           DO UPDATE SET quantity = quantity + excluded.quantity""",
        (*_key(row), *(row.get(d) for d in DETAILS), quantity),
    )


def _copies(conn, key):
    row = conn.execute(
        f"SELECT * FROM collection_items WHERE {KEY_WHERE}", key).fetchone()
    return dict(row) if row else None


def _put_copies(conn, row, quantity):
    """Make the stored count for one printing/finish/binder exactly `quantity`."""
    key = _key(row)
    conn.execute(f"DELETE FROM collection_items WHERE {KEY_WHERE}", key)
    if quantity > 0:
        _insert_copies(conn, row, quantity)


def edit_copies(conn, row, quantity=None, add=0):
    """Change a count by hand and remember it for the next import.

    Give `quantity` to set the count or `add` to move it. The caller commits.
    """
    key = _key(row)
    current = _copies(conn, key)
    row = {**row, **{d: (current or row).get(d) for d in DETAILS}}
    now = current["quantity"] if current else 0
    target = max(0, now + add if quantity is None else quantity)

    edit = conn.execute(
        f"SELECT base_qty FROM collection_edits WHERE {KEY_WHERE}", key).fetchone()
    base = edit["base_qty"] if edit else now

    _put_copies(conn, row, target)
    conn.execute(f"DELETE FROM collection_edits WHERE {KEY_WHERE}", key)
    if target != base:
        conn.execute(
            f"""INSERT INTO collection_edits ({', '.join(KEY + DETAILS)}, base_qty, qty)
                VALUES ({','.join('?' * (len(KEY) + len(DETAILS) + 2))})""",
            (*key, *(row.get(d) for d in DETAILS), base, target),
        )
    return target


def _by_printing(conn, sql):
    return {(r["scryfall_id"], r["foil"]): r["n"] for r in conn.execute(sql)}


def _replay_edits(conn, file_before):
    """Put hand-made changes back on top of a freshly imported snapshot."""
    file_now = _by_printing(conn, """SELECT scryfall_id, foil, SUM(quantity) AS n
                                     FROM collection_items GROUP BY 1, 2""")
    kept, dropped = 0, []
    for edit in [dict(r) for r in conn.execute("SELECT * FROM collection_edits")]:
        key = _key(edit)
        in_file = (_copies(conn, key) or {}).get("quantity") or 0
        stands = in_file == edit["base_qty"]

        # A card added here and since added in ManaBox too lands in a different
        # binder, so the key alone can't see it. If the file's own count of that
        # printing grew by at least as much, treat it as the same purchase.
        if stands and edit["base_qty"] == 0:
            printing = (edit["scryfall_id"], edit["foil"])
            grew = file_now.get(printing, 0) - file_before.get(printing, 0)
            if grew >= edit["qty"]:
                stands = False
                file_before[printing] = file_before.get(printing, 0) + edit["qty"]

        if stands:
            _put_copies(conn, edit, edit["qty"])
            kept += 1
        else:
            conn.execute(f"DELETE FROM collection_edits WHERE {KEY_WHERE}", key)
            dropped.append(edit["name"])
    return kept, dropped


# ------------------------------------------------------------------ importing

def _placeholder(conn, row):
    """A card row so the UI has a name before Scryfall responds."""
    conn.execute(
        """INSERT INTO cards (scryfall_id, name, set_code, collector_number,
                              rarity, enriched)
           VALUES (?,?,?,?,?,0)
           ON CONFLICT(scryfall_id) DO NOTHING""",
        (row["scryfall_id"], row["name"], row["set_code"],
         row["collector_number"], row["rarity"]),
    )


def import_rows(rows, filename="upload.csv", mode="replace", decks=True):
    """Bring rows into the collection.

    "replace" treats the file as the whole collection; "add" puts its cards on
    top of what's there. `decks` is whether the file describes deck binders --
    only ManaBox's does, and a file that doesn't mustn't empty them.
    """
    conn = db.get_conn()
    try:
        result = _import(conn, rows, mode, decks)
    except Exception:
        conn.rollback()   # never leave the collection half-replaced
        raise
    conn.commit()

    # Guess the commander: a legendary creature in a 100-card singleton deck.
    for deck_id in result.pop("deck_ids"):
        guess_commander(deck_id)

    conn.execute(
        """INSERT INTO import_log (filename, rows, new_cards, decks_found)
           VALUES (?,?,?,?)""",
        (filename, len(rows), result["needs_lookup"], len(result["decks"])),
    )
    conn.commit()
    return result


def _import(conn, rows, mode, decks):
    deck_ids, deck_rows, kept, dropped = {}, 0, 0, []

    if mode == "add":
        for row in rows:
            _placeholder(conn, row)
            edit_copies(conn, row, add=row["quantity"])
    else:
        # What the last file said, with hand-made changes taken back out.
        file_before = _by_printing(conn, """
            SELECT scryfall_id, foil, SUM(n) AS n FROM (
              SELECT scryfall_id, foil, quantity AS n FROM collection_items
              UNION ALL
              SELECT scryfall_id, foil, base_qty - qty FROM collection_edits
            ) GROUP BY 1, 2""")
        conn.execute("DELETE FROM collection_items")

        # The file can't say who the commander is or what's on the maybeboard,
        # so carry those over rather than guessing afresh on every import.
        marks = {}
        if decks:
            for r in conn.execute(
                """SELECT d.name AS deck, dc.name, dc.is_commander, dc.category
                   FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
                   WHERE d.source = 'manabox'
                     AND (dc.is_commander = 1 OR COALESCE(dc.category, '') != '')"""
            ):
                marks[(r["deck"], r["name"])] = (r["is_commander"], r["category"])
            conn.execute(
                "DELETE FROM deck_cards WHERE deck_id IN "
                "(SELECT id FROM decks WHERE source = 'manabox')"
            )

        for row in rows:
            _insert_copies(conn, row, row["quantity"])
            _placeholder(conn, row)

            if decks and row["binder_type"] == "deck":
                name = row["binder_name"]
                if name not in deck_ids:
                    conn.execute(
                        """INSERT INTO decks (name, source) VALUES (?, 'manabox')
                           ON CONFLICT(name) DO UPDATE SET
                             source = 'manabox', updated_at = CURRENT_TIMESTAMP""",
                        (name,),
                    )
                    deck_ids[name] = conn.execute(
                        "SELECT id FROM decks WHERE name = ?", (name,)
                    ).fetchone()["id"]

                is_commander, category = marks.get((name, row["name"]), (0, ""))
                conn.execute(
                    """INSERT INTO deck_cards (deck_id, scryfall_id, name, quantity,
                                               is_commander, category)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(deck_id, scryfall_id)
                       DO UPDATE SET quantity = quantity + excluded.quantity""",
                    (deck_ids[name], row["scryfall_id"], row["name"],
                     row["quantity"], is_commander, category or ""),
                )
                deck_rows += 1

        kept, dropped = _replay_edits(conn, file_before)

    needs_lookup = conn.execute(
        "SELECT COUNT(*) AS n FROM cards WHERE enriched = 0").fetchone()["n"]
    return {
        "rows": len(rows),
        "copies": sum(r["quantity"] for r in rows),
        "decks": sorted(deck_ids),
        "deck_ids": list(deck_ids.values()),
        "deck_rows": deck_rows,
        "needs_lookup": needs_lookup,
        "edits_kept": kept,
        "edits_dropped": dropped,
    }


def guess_commander(deck_id):
    """Mark a legendary creature matching the deck name as the commander.

    Only runs on decks that are actually commander-sized, so a large bulk
    binder exported as a 'deck' doesn't get a random legend pinned to it.
    """
    deck = db.query_one("SELECT name FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        return

    # A commander the player chose, carried over from the last import, stands.
    if db.query_one(
        "SELECT 1 FROM deck_cards WHERE deck_id = ? AND is_commander = 1", (deck_id,)
    ):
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
