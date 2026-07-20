"""Deck Lab: builds a context bundle for Claude and reads its answer back.

Without an API key the loop is: the app writes a prompt containing your deck
and the relevant parts of your collection, you paste it into Claude, then paste
the reply back here. Suggested swaps are parsed into changes you can apply.

If a local OpenAI-compatible server is configured (Ollama, LM Studio, llama.cpp),
the same prompt can be sent to it directly instead.
"""

import re

import httpx

import db

BASICS = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}

# Cards outside the commander's colors are listed as context but can't be
# played, so they get a tighter cap than the legal pool.
OFFCOLOR_LIMIT = 400

INSTRUCTIONS = """\
You are helping upgrade a Magic: The Gathering Commander deck. The player owns \
every card listed under COLLECTION, so only suggest cards from that list unless \
they explicitly ask for cards to acquire.

When you recommend changes, put them in a fenced block exactly like this so the \
app can apply them:

```swaps
- OUT: Card Name Here
+ IN: Other Card Name
- OUT: Second Card
+ IN: Second Replacement
```

Outside that block, explain your reasoning normally: what the deck is trying to \
do, why each swap improves it, and any anti-synergies you noticed.
"""


def _color_identity_of(deck_id):
    rows = db.query(
        """SELECT c.color_identity FROM deck_cards dc
           JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ? AND dc.is_commander = 1""",
        (deck_id,),
    )
    if not rows:
        return []
    return db.jload(rows[0]["color_identity"], [])


def build_prompt(deck_id, question, include_collection=True, collection_limit=1500):
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        return None

    cards = db.query(
        """SELECT dc.quantity, dc.name, dc.is_commander,
                  c.type_line, c.mana_cost, c.cmc, c.oracle_text, c.color_identity
           FROM deck_cards dc
           LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ?
           ORDER BY dc.is_commander DESC, c.cmc, dc.name""",
        (deck_id,),
    )

    lines = [INSTRUCTIONS, "", f"## DECK: {deck['name']}", f"Format: {deck['format']}"]

    commander = next((c for c in cards if c["is_commander"]), None)
    if commander:
        lines.append(f"Commander: {commander['name']}")
        if commander.get("oracle_text"):
            lines.append(f"  {commander['oracle_text'].replace(chr(10), ' / ')}")

    if deck.get("notes"):
        lines.append(f"Player's notes: {deck['notes']}")

    total = sum(c["quantity"] for c in cards)
    lines += ["", f"### Decklist ({total} cards)"]

    for card in cards:
        if card["is_commander"]:
            continue
        type_line = card.get("type_line") or "?"
        cost = card.get("mana_cost") or ""
        lines.append(f"{card['quantity']}x {card['name']} — {cost} {type_line}".strip())

    if include_collection:
        identity = set(_color_identity_of(deck_id))
        in_deck = {c["name"] for c in cards}

        pool = db.query(
            """SELECT c.name, c.type_line, c.mana_cost, c.oracle_text,
                      c.color_identity, SUM(ci.quantity) AS owned
               FROM collection_items ci
               JOIN cards c ON c.scryfall_id = ci.scryfall_id
               WHERE c.enriched = 1
               GROUP BY c.name
               ORDER BY c.name"""
        )

        legal, offcolor = [], []
        for card in pool:
            if card["name"] in in_deck or card["name"] in BASICS:
                continue
            if not card.get("type_line") or "Token" in (card["type_line"] or ""):
                continue

            card_identity = set(db.jload(card["color_identity"], []))
            entry = (
                f"{card['name']} — {card.get('mana_cost') or ''} "
                f"{card.get('type_line') or ''}"
            ).strip()

            if not identity or card_identity <= identity:
                legal.append(entry)
            else:
                offcolor.append(entry)

        lines += [
            "",
            f"### COLLECTION — inside the commander's color identity "
            f"({len(legal)} cards)",
        ]
        lines += legal[:collection_limit]
        if len(legal) > collection_limit:
            lines.append(f"...and {len(legal) - collection_limit} more.")

        if offcolor:
            lines += [
                "",
                f"### COLLECTION — outside color identity, illegal in this deck "
                f"({len(offcolor)} cards)",
            ]
            offcolor_limit = OFFCOLOR_LIMIT
            lines += offcolor[:offcolor_limit]
            if len(offcolor) > offcolor_limit:
                lines.append(f"...and {len(offcolor) - offcolor_limit} more.")

    lines += ["", "### QUESTION", question or "How should I upgrade this deck?"]
    return "\n".join(lines)


SWAP_BLOCK = re.compile(r"```swaps\s*(.*?)```", re.DOTALL | re.IGNORECASE)
OUT_LINE = re.compile(r"^[-–\s]*OUT:\s*(.+?)\s*$", re.IGNORECASE)
IN_LINE = re.compile(r"^[+\s]*IN:\s*(.+?)\s*$", re.IGNORECASE)


def parse_response(deck_id, text):
    """Pull OUT/IN pairs from a reply and check them against what's owned."""
    blocks = SWAP_BLOCK.findall(text or "")
    body = "\n".join(blocks) if blocks else (text or "")

    changes = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        out_match = OUT_LINE.match(line)
        in_match = IN_LINE.match(line)
        if out_match:
            changes.append({"action": "remove", "name": out_match.group(1)})
        elif in_match:
            changes.append({"action": "add", "name": in_match.group(1)})

    for change in changes:
        name = change["name"]
        change["found_in_deck"] = bool(
            db.query_one(
                "SELECT 1 FROM deck_cards WHERE deck_id = ? AND name = ? COLLATE NOCASE",
                (deck_id, name),
            )
        )
        owned = db.query_one(
            """SELECT SUM(quantity) AS n FROM collection_items
               WHERE name = ? COLLATE NOCASE""",
            (name,),
        )
        change["owned"] = (owned or {}).get("n") or 0

        card = db.query_one(
            "SELECT scryfall_id FROM cards WHERE name = ? COLLATE NOCASE "
            "AND enriched = 1 LIMIT 1",
            (name,),
        )
        change["scryfall_id"] = card["scryfall_id"] if card else None

        if change["action"] == "remove" and not change["found_in_deck"]:
            change["warning"] = "Not in this deck"
        elif change["action"] == "add" and not change["owned"]:
            change["warning"] = "You don't own this"
        elif change["action"] == "add" and not change["scryfall_id"]:
            change["warning"] = "No card data yet — run a lookup first"

    return changes


def chat_local(prompt, endpoint, model):
    """Send the prompt to a local OpenAI-compatible server."""
    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/v1/chat/completions" if "/v1" not in url else f"{url}/chat/completions"

    with httpx.Client(timeout=300) as client:
        resp = client.post(
            url,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]
