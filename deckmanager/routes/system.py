"""Background lookups, updates, and noticing when the last page closes."""

import asyncio
import time

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from deckmanager import updates
from deckmanager.cards import scryfall

router = APIRouter()


@router.get("/api/enrich/status")
def enrich_status():
    pending = len(scryfall.pending_ids())
    return {**scryfall.progress, "pending": pending}


@router.post("/api/enrich/run")
def enrich_run(force: bool = False):
    return scryfall.enrich_all(force=force)


@router.post("/api/prices/refresh")
def prices_refresh():
    """Re-price the whole cached collection. Shares the enrichment progress
    bar, so the UI already knows how to follow it."""
    return scryfall.refresh_prices()


@router.get("/api/version")
def version(force: bool = False):
    return updates.check(force=force)


# The bundled app is a server; the browser is only a client, so closing the tab
# leaves the exe running with nobody to serve. Every open page holds this stream
# for its whole life, which turns "the tab went away" into something the server
# can actually see. main.py watches the count and shuts down when it stays at
# zero; running from source nothing watches, so nothing closes.
presence = {"clients": 0, "seen": False, "empty_since": time.monotonic()}


BEAT_SECONDS = 5


@router.get("/api/alive")
async def alive(request: Request):
    async def stream():
        presence["clients"] += 1
        presence["seen"] = True
        try:
            while True:
                # A comment frame: EventSource ignores it, but writing keeps
                # the connection warm and gives us a cancellation point.
                yield b": beat\n\n"
                await asyncio.sleep(BEAT_SECONDS)
        finally:
            presence["clients"] -= 1
            if presence["clients"] <= 0:
                presence["empty_since"] = time.monotonic()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
