"""Deck Lab: building prompts, asking models, and applying the answers."""

import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from deckmanager import db
from deckmanager.decks import lab
from deckmanager.routes.decks import apply_changes, snapshot_deck

router = APIRouter()


class PromptIn(BaseModel):
    deck_id: int
    question: str = ""
    include_collection: bool = True
    include_offcolor: bool = True


class ParseIn(BaseModel):
    deck_id: int
    text: str


class ApplyIn(BaseModel):
    deck_id: int
    changes: list[dict]


class ChatIn(BaseModel):
    deck_id: int
    question: str = ""
    include_collection: bool = True
    # Off by default on the billed paths: off-color cards can't go in the deck,
    # so they are tokens spent on cards the answer has to ignore.
    include_offcolor: bool = False


@router.post("/api/lab/prompt")
def lab_prompt(payload: PromptIn):
    prompt = lab.build_prompt(
        payload.deck_id, payload.question, payload.include_collection,
        include_offcolor=payload.include_offcolor,
    )
    if prompt is None:
        raise HTTPException(404, "No deck with that id.")
    return {"prompt": prompt, "chars": len(prompt)}


@router.post("/api/lab/parse")
def lab_parse(payload: ParseIn):
    return {"changes": lab.parse_response(payload.deck_id, payload.text)}


@router.post("/api/lab/apply")
def lab_apply(payload: ApplyIn):
    # One click here can rewrite a dozen slots, so the deck is recorded first
    # and the Versions panel can put it back.
    snapshot_deck(payload.deck_id, f"before {len(payload.changes)} Deck Lab change(s)")
    return apply_changes(payload.deck_id, payload.changes)


@router.post("/api/lab/save")
def lab_save(payload: dict):
    db.execute(
        "INSERT INTO lab_notes (deck_id, title, prompt, response) VALUES (?,?,?,?)",
        (payload.get("deck_id"), payload.get("title", "Untitled"),
         payload.get("prompt", ""), payload.get("response", "")),
    )
    return {"ok": True}


@router.get("/api/lab/notes")
def lab_notes(deck_id: int | None = None):
    if deck_id:
        return db.query(
            "SELECT * FROM lab_notes WHERE deck_id = ? ORDER BY created_at DESC",
            (deck_id,),
        )
    return db.query("SELECT * FROM lab_notes ORDER BY created_at DESC LIMIT 50")


@router.delete("/api/lab/notes/{note_id}")
def lab_note_delete(note_id: int):
    db.execute("DELETE FROM lab_notes WHERE id = ?", (note_id,))
    return {"ok": True}


def _chat_prompt(payload: ChatIn):
    prompt = lab.build_prompt(
        payload.deck_id, payload.question, payload.include_collection,
        include_offcolor=payload.include_offcolor,
    )
    if prompt is None:
        raise HTTPException(404, "No deck with that id.")
    return prompt


def _stream_chat(prompt, model, reply):
    """Relay a model's reply to the page as it arrives, one JSON object a line.

    The first line goes out before the provider has answered, so the page can
    tell "sent and waiting" from "still building the prompt". By the time
    anything fails the response has already started, so failures travel as a
    line too rather than as a status code.
    """
    async def lines():
        yield {"type": "start", "prompt": prompt, "model": model}
        try:
            async for kind, text in reply:
                yield {"type": kind, "text": text}
        except lab.ChatError as exc:
            yield {"type": "error", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never take the app down over a reply
            yield {"type": "error", "detail": f"The call to {model} failed: {exc}"}
        else:
            yield {"type": "done"}

    async def encoded():
        async for line in lines():
            yield json.dumps(line) + "\n"

    return StreamingResponse(
        encoded(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"},
    )


@router.post("/api/lab/claude")
def lab_claude(payload: ChatIn):
    """Ask Claude directly, using the key saved in Settings."""
    api_key = db.get_setting("claude_api_key")
    if not api_key:
        raise HTTPException(400, "Add your Claude API key in Settings first.")

    prompt = _chat_prompt(payload)
    model = (db.get_setting("claude_model") or "").strip() or lab.DEFAULT_CLAUDE_MODEL
    return _stream_chat(prompt, model, lab.chat_claude(prompt, api_key, model))


@router.post("/api/lab/gemini")
def lab_gemini(payload: ChatIn):
    """Ask Gemini directly, using the key saved in Settings."""
    api_key = db.get_setting("gemini_api_key")
    if not api_key:
        raise HTTPException(400, "Add your Gemini API key in Settings first.")

    prompt = _chat_prompt(payload)
    model = (db.get_setting("gemini_model") or "").strip() or lab.DEFAULT_GEMINI_MODEL
    return _stream_chat(prompt, model, lab.chat_gemini(prompt, api_key, model))


@router.post("/api/lab/local")
def lab_local(payload: ChatIn):
    endpoint = db.get_setting("local_endpoint")
    model = db.get_setting("local_model")
    if not endpoint or not model:
        raise HTTPException(
            400, "Set a local model endpoint and name in Settings first."
        )
    prompt = _chat_prompt(payload)
    return _stream_chat(
        prompt, model,
        lab.chat_local(prompt, endpoint, model, db.get_setting("local_api_key")),
    )
