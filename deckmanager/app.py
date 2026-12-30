"""Puts the web app together: every route, the page, and its static files."""

import re

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from deckmanager import db, paths
from deckmanager.cards import scryfall
from deckmanager.routes import (collection, decks, friends, lab, play, settings, stats,
                                system, wishlist)
from deckmanager.social import share

app = FastAPI(title="Deck Manager")


@app.exception_handler(httpx.HTTPError)
def offline(request: Request, exc: httpx.HTTPError):
    """Scryfall being unreachable is a normal day, not a server error."""
    return JSONResponse({"detail": "Couldn't reach Scryfall. Check your connection."}, 502)


@app.on_event("startup")
def startup():
    db.init_db()
    scryfall.backfill_foil_prices()


@app.exception_handler(share.ShareError)
def share_problem(request: Request, exc: share.ShareError):
    return JSONResponse({"detail": str(exc)}, 400)


# Browsers reuse files that don't say how long they last, so after an update the
# page could keep running the old version's scripts. no-cache makes them check.
NO_CACHE = {"Cache-Control": "no-cache"}


class FreshStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(NO_CACHE)
        return response


for area in (collection, decks, wishlist, friends, play, lab, stats, settings, system):
    app.include_router(area.router)

app.mount("/static", FreshStatic(directory=paths.static_dir()), name="static")


@app.get("/")
def index():
    # The version in each address gets past copies cached by releases that didn't
    # send no-cache.
    html = (paths.static_dir() / "index.html").read_text(encoding="utf-8")
    html = re.sub(r'(/static/[^"?]+)"', rf'\1?v={paths.VERSION}"', html)
    # Set before the page is drawn, so it never flashes the default theme. Kept
    # in the database, not the browser, because the port can change between runs.
    theme = db.get_setting("theme") or ""
    if re.fullmatch(r"[a-z]+", theme):
        html = html.replace("<html ", f'<html data-theme="{theme}" ', 1)
    return HTMLResponse(html, headers=NO_CACHE)
