"""Deck Lab: builds a context bundle for Claude and reads its answer back.

Without an API key the loop is: the app writes a prompt containing your deck
and the relevant parts of your collection, you paste it into Claude, then paste
the reply back here. Suggested swaps are parsed into changes you can apply.

With a key in Settings the app makes the call itself and fills the reply box in,
so the parsing step is the only thing left. Three routes exist: chat_claude()
talks to the Anthropic API, chat_gemini() to Google's, and chat_local() to any
OpenAI-compatible server -- a local one (Ollama, LM Studio, llama.cpp) or a
hosted service with a key.

All three are async generators yielding (kind, text) pairs as the reply arrives,
where kind is "thinking" or "text". Streaming is what lets the page show whether
a slow call is working, and being async means that cancelling the request (the
Stop button, or a closed tab) drops the connection to the provider too.
"""

import json
import re

import anthropic
import httpx

from deckmanager import db
from deckmanager.cards import roles
from deckmanager.decks import report, rules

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


def build_prompt(deck_id, question, include_collection=True,
                 collection_limit=LEGAL_LIMIT, include_offcolor=True):
    deck = db.query_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
    if not deck:
        return None

    cards = db.query(
        """SELECT dc.quantity, dc.name, dc.is_commander, dc.category,
                  c.type_line, c.mana_cost, c.cmc, c.oracle_text, c.color_identity
           FROM deck_cards dc
           LEFT JOIN cards c ON c.scryfall_id = dc.scryfall_id
           WHERE dc.deck_id = ?
           ORDER BY dc.is_commander DESC, c.cmc, dc.name""",
        (deck_id,),
    )

    # Candidates on the maybeboard aren't in the deck: listing them as if they
    # were would throw off the card count and the goal built from it.
    maybe = [c for c in cards if (c["category"] or "") == "maybe"]
    cards = [c for c in cards if (c["category"] or "") != "maybe"]

    lines = [INSTRUCTIONS, "", f"## DECK: {deck['name']}", f"Format: {deck['format']}"]

    leaders = [c for c in cards if c["is_commander"]]
    for commander in leaders:
        lines.append(f"Commander: {commander['name']}")
        if commander.get("oracle_text"):
            lines.append(f"  {commander['oracle_text'].replace(chr(10), ' / ')}")

    if deck.get("notes"):
        lines.append(f"Player's notes: {deck['notes']}")

    total = sum(c["quantity"] for c in cards)
    goal = _goal(deck["format"], total)
    if goal:
        lines.append(f"Goal: {goal}")

    counts = ", ".join(f"{r['label'].lower()} {r['n']} (aim for about {r['target']})"
                       for r in roles.tally(cards))
    lines.append(f"Rough role counts, estimated from card text: {counts}")
    lines += report.for_prompt(deck)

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

    if maybe:
        lines += ["", "### Maybeboard (being considered, NOT in the deck)"]
        lines += [f"{c['quantity']}x {c['name']}" for c in maybe]

    if include_collection:
        identity = set(rules.identity_of(rules.commanders(deck_id)))
        in_deck = {c["name"] for c in cards + maybe}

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
            "SELECT scryfall_id, image_normal FROM cards WHERE name = ? COLLATE NOCASE "
            "AND enriched = 1 LIMIT 1",
            (name,),
        )
        change["scryfall_id"] = card["scryfall_id"] if card else None
        change["image"] = card["image_normal"] if card else None

        if change["action"] == "remove" and not change["found_in_deck"]:
            change["warning"] = "Not in this deck"
        elif change["action"] == "add" and not change["owned"]:
            change["warning"] = "You don't own this"
        elif change["action"] == "add" and not change["scryfall_id"]:
            change["warning"] = "No card data yet — run a lookup first"

    return changes


class ChatError(Exception):
    """A model call that failed for a reason worth putting in front of the player."""


# How long a provider may send nothing at all before the call is abandoned. It
# restarts with every chunk, so a long answer is never cut off for being long.
SILENCE_LIMIT = 300


def _error_detail(resp):
    """The provider's own explanation, which Google can wrap in a list."""
    try:
        body = resp.json()
        if isinstance(body, list):
            body = body[0]
        return body["error"]["message"]
    except (ValueError, LookupError, TypeError):
        return resp.reason_phrase or "no details given"


async def _stream_openai(who, url, model, prompt, api_key=None):
    """Stream a chat completion from any server speaking OpenAI's format."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
    }
    wrote, reason, finished = False, None, False

    try:
        async with (
            httpx.AsyncClient(timeout=httpx.Timeout(SILENCE_LIMIT, connect=20)) as client,
            client.stream("POST", url, headers=headers, json=body) as resp,
        ):
            if not resp.is_success:
                await resp.aread()
                detail = _error_detail(resp)
                if resp.status_code == 429:
                    # Keep the provider's text: it says which limit was hit, and
                    # a per-minute cap and a used-up daily quota call for very
                    # different waits.
                    raise ChatError(f"{who} rate or quota limit reached: {detail}")
                raise ChatError(f"{who} returned {resp.status_code}: {detail}")

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    finished = True
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    error = chunk["error"]
                    detail = error.get("message") if isinstance(error, dict) else error
                    raise ChatError(f"{who} stopped with an error: {detail}")

                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                reason = choice.get("finish_reason") or reason
                # Not in OpenAI's spec, but Ollama, LM Studio and OpenRouter
                # send reasoning under one of these names.
                thinking = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(thinking, str):
                    yield "thinking", thinking
                if delta.get("content"):
                    wrote = True
                    yield "text", delta["content"]
    except httpx.ConnectTimeout:
        raise ChatError(f"Couldn't reach {who}. Check your connection.") from None
    except httpx.TimeoutException:
        raise ChatError(
            f"{who} sent nothing for {SILENCE_LIMIT // 60} minutes, so the call was dropped."
        ) from None
    except httpx.TransportError:
        raise ChatError(
            f"The connection to {who} dropped partway through the reply." if wrote
            else f"Couldn't reach {who}. Check your connection."
        ) from None

    if not wrote:
        raise ChatError(f"{who} sent back an empty reply ({reason or 'no reason given'}).")
    if reason == "length":
        yield "text", (
            f"\n\n[{who} hit its reply limit, so this is cut off. Ask for a "
            "shorter answer, or fewer changes at a time.]"
        )
    elif not reason and not finished:
        raise ChatError(f"{who} ended the reply early, so it may be incomplete.")


def chat_local(prompt, endpoint, model, api_key=None):
    """Send the prompt to an OpenAI-compatible server.

    A local server needs no key; a hosted one (OpenAI, OpenRouter, Groq) takes
    the same request shape with a bearer token, so both go through here.
    """
    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/v1/chat/completions" if "/v1" not in url else f"{url}/chat/completions"
    return _stream_openai(model, url, model, prompt, api_key)


# ------------------------------------------------------------------ gemini

# On Google's free tier as well as the paid one, so a key with no billing set up
# works out of the box.
DEFAULT_GEMINI_MODEL = "gemini-helium"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


def chat_gemini(prompt, api_key, model):
    """Send the prompt to Gemini through its OpenAI-compatible endpoint."""
    return _stream_openai("Gemini", GEMINI_URL, model, prompt, api_key)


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


async def chat_claude(prompt, api_key, model):
    """Send the prompt straight to Claude and stream the reply back."""
    wrote = False
    try:
        # `thinking` is deliberately left unset. Claude Opus 5 reasons
        # adaptively by default, which is what this wants, and spelling it out
        # would reject any older model someone types into the model box.
        async with (
            anthropic.AsyncAnthropic(api_key=api_key) as client,
            client.messages.stream(
                model=model,
                max_tokens=CLAUDE_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
            ) as stream,
        ):
            async for event in stream:
                if event.type == "content_block_start":
                    if event.content_block.type == "thinking":
                        # The thinking text itself can be withheld, so the block
                        # opening is the dependable sign that it has started.
                        yield "thinking", ""
                    elif event.content_block.type == "text" and wrote:
                        yield "text", "\n"
                elif event.type == "thinking":
                    yield "thinking", event.thinking
                elif event.type == "text" and event.text:
                    wrote = True
                    yield "text", event.text
            message = await stream.get_final_message()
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

    if message.stop_reason == "refusal":
        raise ChatError("Claude declined to answer that one.")
    if not wrote:
        raise ChatError("Claude sent back an empty reply.")
    if message.stop_reason == "max_tokens":
        yield "text", (
            f"\n\n[Claude hit the {CLAUDE_MAX_TOKENS:,}-token reply limit, so this is "
            f"cut off. Ask for a shorter answer, or fewer changes at a time.]"
        )
