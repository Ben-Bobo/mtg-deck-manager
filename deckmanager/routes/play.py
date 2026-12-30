"""Play: the live game tracker, the game log and standings."""

import json

from fastapi import APIRouter, HTTPException

from deckmanager import db
from deckmanager.social import play, share

router = APIRouter()


@router.get("/api/play")
def play_overview():
    games = play.matches()
    live = db.query_one("SELECT state FROM live_game")
    return {"live": db.jload(live["state"], None) if live else None, "seats": play.seats(),
            "matches": games[:50], "total": len(games), **play.standings(games)}


@router.put("/api/play/live")
def save_live(state: dict):
    db.execute("INSERT OR REPLACE INTO live_game (id, state) VALUES (1, ?)", (json.dumps(state),))
    return {"ok": True}


@router.delete("/api/play/live")
def end_live():
    db.execute("DELETE FROM live_game")
    return {"ok": True}


@router.post("/api/play/matches")
def save_match(payload: dict):
    match = share.clean_match(payload)
    return {"id": play.record(match)}


@router.get("/api/play/matches/{match_id}/share")
def share_match(match_id: int):
    match = next((m for m in play.matches() if m["id"] == match_id), None)
    if not match:
        raise HTTPException(404, "No game with that id.")
    return {"code": share.encode("match", match=share.clean_match(match))}


@router.delete("/api/play/matches/{match_id}")
def delete_match(match_id: int):
    play.delete(match_id)
    return {"ok": True}
