"""Numbers about the whole collection."""

from fastapi import APIRouter

from deckmanager import db, paths
from deckmanager.decks.rules import NOT_MAYBE, NOT_MAYBE_BARE

router = APIRouter()


@router.get("/api/collection/stats")
def collection_stats():
    """Everything worth knowing about the collection as a whole."""

    def scalar(sql, params=()):
        row = db.query_one(sql, params)
        return (list(row.values())[0] if row else 0) or 0

    totals = {
        "printings": scalar("SELECT COUNT(DISTINCT scryfall_id) FROM collection_items"),
        "copies": scalar("SELECT SUM(quantity) FROM collection_items"),
        "distinct_names": scalar(
            """SELECT COUNT(DISTINCT c.name) FROM collection_items ci
               JOIN cards c ON c.scryfall_id = ci.scryfall_id"""
        ),
        "value": db.collection_value()[0],
        "decks": scalar("SELECT COUNT(*) FROM decks"),
        "assigned": scalar(
            f"SELECT SUM(quantity) FROM deck_cards WHERE {NOT_MAYBE_BARE}"
        ),
        "unenriched": scalar("SELECT COUNT(*) FROM cards WHERE enriched = 0"),
    }
    totals["unassigned"] = max(0, totals["copies"] - totals["assigned"])
    totals.update(prices_as_of())

    # Colour identity across owned copies. A gold card counts once per colour.
    colors = {c: 0 for c in "WUBRG"}
    colorless = multicolor = 0
    rows = db.query(
        """SELECT c.color_identity, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 GROUP BY c.color_identity"""
    )
    for row in rows:
        identity = db.jload(row["color_identity"], [])
        n = row["n"] or 0
        if not identity:
            colorless += n
        else:
            if len(identity) > 1:
                multicolor += n
            for ch in identity:
                if ch in colors:
                    colors[ch] += n

    def group(expr, label, limit=None, where="c.enriched = 1"):
        sql = f"""SELECT {expr} AS k, SUM(ci.quantity) AS n
                  FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
                  WHERE {where} GROUP BY k ORDER BY n DESC"""
        if limit:
            sql += f" LIMIT {limit}"
        return [{"key": r["k"] or "Unknown", "n": r["n"] or 0} for r in db.query(sql)]

    # Primary card type, in the order the type line reads.
    types = {}
    for row in db.query(
        """SELECT c.type_line, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 GROUP BY c.type_line"""
    ):
        line = row["type_line"] or ""
        primary = next(
            (t for t in ("Land", "Creature", "Instant", "Sorcery", "Artifact",
                         "Enchantment", "Planeswalker", "Battle") if t in line),
            "Other",
        )
        types[primary] = types.get(primary, 0) + (row["n"] or 0)

    curve = {}
    for row in db.query(
        """SELECT CAST(MIN(c.cmc, 8) AS INTEGER) AS slot, SUM(ci.quantity) AS n
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.enriched = 1 AND c.type_line NOT LIKE '%Land%'
           GROUP BY slot ORDER BY slot"""
    ):
        curve[str(row["slot"])] = row["n"] or 0

    most_valuable = db.query(
        f"""SELECT c.name, c.set_code, SUM(ci.quantity) AS owned,
                  ROUND(SUM({db.COPY_PRICE} * ci.quantity), 2) AS total
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE {db.CARD_PRICE} IS NOT NULL AND c.type_line NOT LIKE 'Basic Land%'
           GROUP BY c.scryfall_id ORDER BY total DESC LIMIT 15"""
    )

    duplicates = db.query(
        """SELECT c.name, SUM(ci.quantity) AS owned
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE c.type_line NOT LIKE 'Basic Land%'
           GROUP BY c.name HAVING owned >= 4 ORDER BY owned DESC, c.name LIMIT 30"""
    )

    idle_value = round(scalar(
        f"""SELECT SUM({db.COPY_PRICE} * ci.quantity)
           FROM collection_items ci JOIN cards c ON c.scryfall_id = ci.scryfall_id
           WHERE ci.scryfall_id NOT IN (
             SELECT scryfall_id FROM deck_cards WHERE COALESCE(category, '') != 'maybe'
           )"""
    ), 2)

    db.record_value()
    return {
        "totals": totals,
        "history": db.query("SELECT day, value, copies FROM value_history ORDER BY day"),
        "movers": _price_movers(),
        "colors": colors,
        "colorless": colorless,
        "multicolor": multicolor,
        "types": types,
        "curve": curve,
        "rarity": group("c.rarity", "rarity"),
        "sets": group("c.set_name", "set", limit=15),
        "finish": group("ci.foil", "finish", where="1=1"),
        "condition": group("ci.condition", "condition", where="1=1"),
        "binders": group("ci.binder_name", "binder", where="1=1"),
        "most_valuable": most_valuable,
        "duplicates": duplicates,
        "idle_value": idle_value,
        "decks": db.query(
            f"""SELECT d.name, COALESCE(SUM(dc.quantity), 0) AS n
                FROM decks d LEFT JOIN deck_cards dc
                  ON dc.deck_id = d.id AND {NOT_MAYBE}
                GROUP BY d.id ORDER BY n DESC"""
        ),
    }


MOVER_DAYS = 90


def _price_movers(limit=10):
    """Owned cards whose price has shifted most over the last few months."""
    field = {"foil": "usd_foil", "etched": "usd_etched"}
    changes = {}
    for r in db.query(
        """SELECT c.scryfall_id, c.name, c.set_code, LOWER(ci.foil) AS foil,
                  SUM(ci.quantity) AS n, h.day, h.usd, h.usd_foil, h.usd_etched,
                  c.price_usd, c.price_usd_foil, c.price_usd_etched
           FROM collection_items ci
           JOIN cards c ON c.scryfall_id = ci.scryfall_id
           JOIN price_history h ON h.scryfall_id = ci.scryfall_id
            AND h.day = (SELECT MIN(day) FROM price_history
                         WHERE scryfall_id = ci.scryfall_id
                           AND day >= date('now', 'localtime', ?)
                           AND CASE LOWER(ci.foil) WHEN 'foil' THEN usd_foil
                                 WHEN 'etched' THEN usd_etched ELSE usd END IS NOT NULL)
           GROUP BY c.scryfall_id, LOWER(ci.foil)""",
        (f"-{MOVER_DAYS} days",),
    ):
        col = field.get(r["foil"], "usd")
        old, new = r[col], r[f"price_{col}"]
        # Same finish on both sides or nothing: a price that merely appeared
        # is not a card that went up.
        if old is None or new is None:
            continue
        entry = changes.setdefault(r["scryfall_id"], {
            "scryfall_id": r["scryfall_id"], "name": r["name"],
            "set_code": r["set_code"], "since": r["day"], "change": 0})
        entry["change"] += (float(new) - float(old)) * r["n"]
    movers = [m for m in changes.values() if abs(m["change"]) >= 0.01]
    movers.sort(key=lambda m: -abs(m["change"]))
    return [{**m, "change": round(m["change"], 2)} for m in movers[:limit]]


def prices_as_of():
    """When prices were last pulled, and how many cards have never been priced.

    Cards cached before this column existed have no timestamp, so a collection
    that has never been re-priced reports a count and no date -- which is the
    honest answer rather than a reassuring one.
    """
    row = db.query_one(
        """SELECT MAX(fetched_at) AS newest,
                  SUM(CASE WHEN fetched_at IS NULL THEN 1 ELSE 0 END) AS undated
           FROM cards WHERE enriched = 1"""
    ) or {}
    return {"prices_as_of": row.get("newest"), "prices_undated": row.get("undated") or 0}


@router.get("/api/stats")
def overall_stats():
    totals = db.query_one(
        """SELECT COUNT(DISTINCT scryfall_id) AS printings,
                  SUM(quantity) AS copies FROM collection_items"""
    )
    return {
        # The sidebar shows the version, and this is the one call it already
        # makes on every view -- cheaper than another round trip for a string.
        "version": paths.VERSION,
        "printings": totals["printings"] or 0,
        "copies": totals["copies"] or 0,
        "decks": db.query_one("SELECT COUNT(*) AS n FROM decks")["n"],
        "value": db.collection_value()[0],
        "assigned": db.query_one(
            f"SELECT COALESCE(SUM(quantity),0) AS n FROM deck_cards "
            f"WHERE {NOT_MAYBE_BARE}"
        )["n"],
        "last_import": db.query_one(
            "SELECT * FROM import_log ORDER BY created_at DESC LIMIT 1"
        ),
        **prices_as_of(),
    }
