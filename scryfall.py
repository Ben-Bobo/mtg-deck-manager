"""Fetches card details from Scryfall and caches them in SQLite.

Scryfall asks for 50-100ms between requests and a descriptive User-Agent.
The collection endpoint takes up to 75 IDs at a time, so a full collection
enriches in a few dozen requests rather than a few thousand.
"""

import json
import threading
import time

import httpx

import db

API = "https://api.scryfall.com"
HEADERS = {
    "User-Agent": "LocalMTGDeckManager/1.0",
    "Accept": "application/json",
}
BATCH_SIZE = 75
REQUEST_DELAY = 0.12

# Progress is polled by the UI while enrichment runs in the background.
progress = {"running": False, "done": 0, "total": 0, "errors": 0, "message": "Idle"}
_lock = threading.Lock()

# One shared gate keeps every call site (bulk paste, autocomplete, single
# lookups) spaced out. Without it, pasting a 50-card list fires 50 requests
# back-to-back and Scryfall starts returning 429s, which used to look like
# "card not found".
_request_lock = threading.Lock()
_last_request = 0.0


def _now():
    """Timestamp for the price/data freshness column."""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _throttle():
    global _last_request
    with _request_lock:
        wait = REQUEST_DELAY - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _get(client, path, params, retries=3):
    """GET a Scryfall endpoint with pacing and 429 back-off."""
    resp = None
    for attempt in range(retries + 1):
        _throttle()
        resp = client.get(f"{API}{path}", params=params)
        if resp.status_code == 429 and attempt < retries:
            retry_after = resp.headers.get("Retry-After")
            time.sleep(float(retry_after) if retry_after
                       else REQUEST_DELAY * (attempt + 2))
            continue
        return resp
    return resp


def _store(card):
    """Write one Scryfall card object into the cards table."""
    images = card.get("image_uris") or {}
    faces = card.get("card_faces") or []

    # Double-faced cards keep images on the faces instead of the top level.
    if not images and faces:
        images = faces[0].get("image_uris") or {}

    mana_cost = card.get("mana_cost")
    oracle = card.get("oracle_text")
    if faces and not mana_cost:
        mana_cost = " // ".join(f.get("mana_cost", "") for f in faces).strip(" /")
    if faces and not oracle:
        oracle = "\n//\n".join(f.get("oracle_text", "") for f in faces)

    db.execute(
        """
        INSERT INTO cards (
            scryfall_id, name, set_code, set_name, collector_number, rarity,
            mana_cost, cmc, type_line, oracle_text, power, toughness,
            colors, color_identity, keywords, legalities,
            image_small, image_normal, price_usd, scryfall_uri, layout,
            card_faces, fetched_at, enriched, enrich_error
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,NULL)
        ON CONFLICT(scryfall_id) DO UPDATE SET
            name=excluded.name, set_code=excluded.set_code,
            set_name=excluded.set_name, collector_number=excluded.collector_number,
            rarity=excluded.rarity, mana_cost=excluded.mana_cost, cmc=excluded.cmc,
            type_line=excluded.type_line, oracle_text=excluded.oracle_text,
            power=excluded.power, toughness=excluded.toughness,
            colors=excluded.colors, color_identity=excluded.color_identity,
            keywords=excluded.keywords, legalities=excluded.legalities,
            image_small=excluded.image_small, image_normal=excluded.image_normal,
            price_usd=excluded.price_usd, scryfall_uri=excluded.scryfall_uri,
            layout=excluded.layout, card_faces=excluded.card_faces,
            fetched_at=excluded.fetched_at, enriched=1, enrich_error=NULL
        """,
        (
            card.get("id"),
            card.get("name"),
            (card.get("set") or "").upper(),
            card.get("set_name"),
            card.get("collector_number"),
            card.get("rarity"),
            mana_cost,
            card.get("cmc") or 0,
            card.get("type_line"),
            oracle,
            card.get("power"),
            card.get("toughness"),
            json.dumps(card.get("colors") or []),
            json.dumps(card.get("color_identity") or []),
            json.dumps(card.get("keywords") or []),
            json.dumps(card.get("legalities") or {}),
            images.get("small"),
            images.get("normal"),
            (card.get("prices") or {}).get("usd"),
            card.get("scryfall_uri"),
            card.get("layout"),
            json.dumps(faces) if faces else None,
            _now(),
        ),
    )


def pending_ids():
    rows = db.query(
        """
        SELECT DISTINCT ci.scryfall_id
        FROM collection_items ci
        LEFT JOIN cards c ON c.scryfall_id = ci.scryfall_id
        WHERE c.scryfall_id IS NULL OR c.enriched = 0
        """
    )
    return [r["scryfall_id"] for r in rows]


def enrich_all(force=False):
    """Fetch every card the collection references but hasn't cached yet."""
    with _lock:
        if progress["running"]:
            return progress

    if force:
        db.execute("UPDATE cards SET enriched = 0")

    ids = pending_ids()
    progress.update(
        running=True, done=0, total=len(ids), errors=0,
        message=f"Looking up {len(ids)} cards" if ids else "Everything is up to date",
    )

    if not ids:
        progress["running"] = False
        return progress

    thread = threading.Thread(target=_run, args=(ids,), daemon=True)
    thread.start()
    return progress


def _run(ids):
    try:
        with httpx.Client(headers=HEADERS, timeout=30) as client:
            for start in range(0, len(ids), BATCH_SIZE):
                batch = ids[start:start + BATCH_SIZE]
                identifiers = [{"id": i} for i in batch]
                try:
                    resp = client.post(
                        f"{API}/cards/collection", json={"identifiers": identifiers}
                    )
                    resp.raise_for_status()
                    payload = resp.json()

                    for card in payload.get("data", []):
                        _store(card)

                    # Scryfall returns anything it couldn't match separately.
                    for miss in payload.get("not_found", []):
                        missed_id = miss.get("id")
                        progress["errors"] += 1
                        db.execute(
                            """INSERT INTO cards (scryfall_id, name, enriched, enrich_error)
                               VALUES (?, ?, 0, 'Not found on Scryfall')
                               ON CONFLICT(scryfall_id) DO UPDATE SET
                                 enrich_error = 'Not found on Scryfall'""",
                            (missed_id, _name_for(missed_id)),
                        )
                except Exception as exc:  # noqa: BLE001 - keep going on partial failure
                    progress["errors"] += len(batch)
                    progress["message"] = f"Batch failed: {exc}"

                progress["done"] = min(start + BATCH_SIZE, len(ids))
                progress["message"] = f"Looked up {progress['done']} of {len(ids)} cards"
                time.sleep(REQUEST_DELAY)
    finally:
        progress["running"] = False
        # Commanders can only be spotted once type lines are known.
        try:
            _detect_commanders()
        except Exception:  # noqa: BLE001 - detection is best-effort
            pass
        if progress["errors"]:
            progress["message"] = (
                f"Finished with {progress['errors']} card(s) Scryfall couldn't match"
            )
        else:
            progress["message"] = f"Cached {progress['done']} cards"


def _detect_commanders():
    """Fill in a commander for any deck that doesn't have one yet."""
    import importer

    decks = db.query(
        """SELECT d.id FROM decks d
           WHERE d.format = 'commander'
             AND NOT EXISTS (
               SELECT 1 FROM deck_cards dc
               WHERE dc.deck_id = d.id AND dc.is_commander = 1
             )"""
    )
    for deck in decks:
        importer.guess_commander(deck["id"])


def _name_for(scryfall_id):
    row = db.query_one(
        "SELECT name FROM collection_items WHERE scryfall_id = ? LIMIT 1",
        (scryfall_id,),
    )
    return row["name"] if row else "Unknown card"


# ------------------------------------------------------------------ prices

def refresh_prices():
    """Re-fetch just the price of every card already cached.

    Prices are the one cached field that goes stale on its own -- everything
    else about a printing is fixed once it's published. A full re-enrich would
    rewrite oracle text, images and legalities for thousands of cards to get
    them; this asks Scryfall for the same batches but keeps only what moves.
    """
    with _lock:
        if progress["running"]:
            return progress

    ids = [
        r["scryfall_id"]
        for r in db.query("SELECT scryfall_id FROM cards WHERE enriched = 1")
    ]
    progress.update(
        running=True, done=0, total=len(ids), errors=0,
        message=f"Refreshing prices for {len(ids)} cards" if ids
                else "No cards to price yet",
    )

    if not ids:
        progress["running"] = False
        return progress

    threading.Thread(target=_run_prices, args=(ids,), daemon=True).start()
    return progress


def _run_prices(ids):
    stamp = _now()
    try:
        with httpx.Client(headers=HEADERS, timeout=30) as client:
            for start in range(0, len(ids), BATCH_SIZE):
                batch = ids[start:start + BATCH_SIZE]
                try:
                    resp = client.post(
                        f"{API}/cards/collection",
                        json={"identifiers": [{"id": i} for i in batch]},
                    )
                    resp.raise_for_status()
                    for card in resp.json().get("data", []):
                        # A card with no USD price (unpriced promo, or a
                        # printing delisted from the market) writes NULL back
                        # rather than keeping a number that no longer holds.
                        db.execute(
                            """UPDATE cards SET price_usd = ?, fetched_at = ?
                               WHERE scryfall_id = ?""",
                            ((card.get("prices") or {}).get("usd"), stamp,
                             card.get("id")),
                        )
                except Exception as exc:  # noqa: BLE001 - partial failure is fine
                    progress["errors"] += len(batch)
                    progress["message"] = f"Batch failed: {exc}"

                progress["done"] = min(start + BATCH_SIZE, len(ids))
                progress["message"] = (
                    f"Priced {progress['done']} of {len(ids)} cards"
                )
                time.sleep(REQUEST_DELAY)
    finally:
        progress["running"] = False
        if progress["errors"]:
            progress["message"] = (
                f"Finished with {progress['errors']} card(s) Scryfall didn't price"
            )
        else:
            progress["message"] = f"Refreshed {progress['done']} prices"


def search_by_name(name):
    """Look up a card by name for adding cards that aren't in the collection."""
    with httpx.Client(headers=HEADERS, timeout=20) as client:
        resp = _get(client, "/cards/named", {"fuzzy": name})
        if resp.status_code != 200:
            return None
        card = resp.json()
        _store(card)
        return card


def autocomplete(partial, identity=None):
    """Suggest card names for a partial query.

    With no identity, uses Scryfall's fast name-autocomplete. When an identity is
    given (a set of colour letters, possibly empty for a colourless commander),
    autocomplete can't express the colour constraint, so fall back to a full
    search with `id<=` so only names inside that identity come back.
    """
    with httpx.Client(headers=HEADERS, timeout=15) as client:
        if identity is None:
            resp = _get(client, "/cards/autocomplete", {"q": partial})
            if resp.status_code != 200:
                return []
            return resp.json().get("data", [])

        # "c" is Scryfall's token for colourless; id<=c matches only colourless.
        token = "".join(sorted(identity)).lower() or "c"
        resp = _get(
            client, "/cards/search",
            {"q": f"{partial} id<={token}", "unique": "cards", "order": "name"},
        )
        if resp.status_code != 200:  # 404 just means nothing matched
            return []
        seen, names = set(), []
        for card in resp.json().get("data", []):
            name = card.get("name")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        return names
