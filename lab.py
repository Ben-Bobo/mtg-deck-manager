"""Deck Lab: builds a context bundle for Claude and reads its answer back.

Without an API key the loop is: the app writes a prompt containing your deck
and the relevant parts of your collection, you paste it into Claude, then paste
the reply back here. Suggested swaps are parsed into changes you can apply.

With a key in Settings the app makes the call itself and fills the reply box in,
so the parsing step is the only thing left. Two routes exist: chat_claude() talks
to the Anthropic API, and chat_local() talks to any OpenAI-compatible server --
a local one (Ollama, LM Studio, llama.cpp) or a hosted service with a key.
"""

import re

import anthropic
import httpx

import db

BASICS = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}

# Safety caps only. A prompt of ~4000 cards is roughly 50k tokens, which Claude
# handles comfortably, so these exist to stop a pathological collection blowing
# up the request rather than to trim normal ones. Nothing under these numbers is
# ever cut, and if a cut does happen the prompt says so explicitly.
LEGAL_LIMIT = 4000
OFFCOLOR_LIMIT = 2000

INSTRUCTIONS = """\
You are helping a player build and tune a Magic: The Gathering Commander deck. \
The player owns every card listed under COLLECTION, so only suggest cards from \
that list unless they explicitly ask for cards to acquire.

Put every card change in a fenced block exactly like this so the app can apply it:

```swaps
+ IN: Card To Add
- OUT: Card To Remove
```

Each line stands on its own: a `+ IN:` line adds a card and a `- OUT:` line cuts \
one. Pair them when you mean a straight swap; use `+ IN:` lines by themselves to \
fill out an incomplete deck, and `- OUT:` lines by themselves to trim an \
oversized one.

Outside that block, explain your reasoning normally: what the deck is trying to \
do, why each card earns its slot, and any anti-synergies you noticed.

Review *each card* for fit. If you have any questions or doubts about a card, \
search for more info on Scryfall. It is better to be accurate than to add cards \
that don't belong, and never suggest a card outside the commander's colour identity.
"""


def _target_size(fmt):
    """The deck size the format is aiming for, or None if we shouldn't assume one."""
    return 100 if (fmt or "").lower() == "commander" else None


def _goal(fmt, total):
    """A one-line brief telling Claude whether to add, cut, or swap."""
    target = _target_size(fmt)
    if target is None:
        return None
    if total < target:
        need = target - total
        return (
            f"This deck has {total} of {target} cards. Recommend {need} more "
            f"card{'s' if need != 1 else ''} to finish it — use `+ IN:` lines — and "
            f"only cut cards that are actively hurting the deck."
        )
    if total > target:
        over = total - target
        return (
            f"This deck has {total} cards, {over} over the {target}-card limit. "
            f"Recommend cuts with `- OUT:` lines to bring it back to {target}."
        )
    return (
        f"This deck is at its {target}-card target, so recommend swaps — pair each "
        f"`- OUT:` with a `+ IN:` — rather than changing the deck size."
    )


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


def build_prompt(deck_id, question, include_collection=True,
                 collection_limit=LEGAL_LIMIT, include_offcolor=True):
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
    goal = _goal(deck["format"], total)
    if goal:
        lines.append(f"Goal: {goal}")

    lines += ["", f"### Decklist ({total} cards)"]

    listed = 0
    for card in cards:
        if card["is_commander"]:
            continue
        type_line = card.get("type_line") or "?"
        cost = card.get("mana_cost") or ""
        lines.append(f"{card['quantity']}x {card['name']} — {cost} {type_line}".strip())
        listed += 1
    if not listed:
        lines.append("(No cards yet besides the commander — build the deck out from "
                     "the collection below.)")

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
            lines.append(
                f"[Truncated: {len(legal) - collection_limit} more playable cards "
                f"were omitted to keep this prompt a workable size.]"
            )

        if offcolor and include_offcolor:
            lines += [
                "",
                f"### COLLECTION — outside color identity, illegal in this deck "
                f"({len(offcolor)} cards)",
            ]
            lines += offcolor[:OFFCOLOR_LIMIT]
            if len(offcolor) > OFFCOLOR_LIMIT:
                lines.append(
                    f"[Truncated: {len(offcolor) - OFFCOLOR_LIMIT} more off-color "
                    f"cards omitted. These are illegal in this deck anyway.]"
                )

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


class ChatError(Exception):
    """A model call that failed for a reason worth putting in front of the player."""


def chat_local(prompt, endpoint, model, api_key=None):
    """Send the prompt to an OpenAI-compatible server.

    A local server needs no key; a hosted one (OpenAI, OpenRouter, Groq) takes
    the same request shape with a bearer token, so both go through here.
    """
    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/v1/chat/completions" if "/v1" not in url else f"{url}/chat/completions"

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    with httpx.Client(timeout=300, headers=headers) as client:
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


# ------------------------------------------------------------------ claude

DEFAULT_CLAUDE_MODEL = "claude-opus-5"

# A full deck prompt runs to tens of thousands of tokens and a "build out the
# rest of the deck" reply is long, so give the answer room. Requests this size
# stream: waiting on a complete response can outlast the HTTP timeout before the
# first byte ever arrives.
CLAUDE_MAX_TOKENS = 32000


def _api_detail(exc):
    """The human-readable half of an API error, when there is one."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        message = (body.get("error") or {}).get("message")
        if message:
            return message
    return getattr(exc, "message", None) or str(exc)


def chat_claude(prompt, api_key, model=None):
    """Send the prompt straight to Claude and hand back the text of the reply."""
    client = anthropic.Anthropic(api_key=api_key)

    try:
        # `thinking` is deliberately left unset. Claude Opus 5 reasons
        # adaptively by default, which is what this wants, and spelling it out
        # would reject any older model someone types into the model box.
        with client.messages.stream(
            model=(model or "").strip() or DEFAULT_CLAUDE_MODEL,
            max_tokens=CLAUDE_MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            message = stream.get_final_message()
    except anthropic.AuthenticationError:
        raise ChatError("Claude rejected that API key.") from None
    except anthropic.PermissionDeniedError:
        raise ChatError("That key isn't allowed to use this model.") from None
    except anthropic.RateLimitError:
        raise ChatError("Claude is rate-limiting this key. Try again shortly.") from None
    except anthropic.APIConnectionError:
        raise ChatError("Couldn't reach Claude. Check your connection.") from None
    except anthropic.APIStatusError as exc:
        raise ChatError(f"Claude returned {exc.status_code}: {_api_detail(exc)}") from None

    text = "\n".join(b.text for b in message.content if b.type == "text").strip()

    if message.stop_reason == "refusal":
        raise ChatError("Claude declined to answer that one.")
    if not text:
        raise ChatError("Claude sent back an empty reply.")
    if message.stop_reason == "max_tokens":
        text += (
            f"\n\n[Claude hit the {CLAUDE_MAX_TOKENS:,}-token reply limit, so this is "
            f"cut off. Ask for a shorter answer, or fewer changes at a time.]"
        )
    return text