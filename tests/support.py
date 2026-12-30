"""Shared setup: a throwaway data folder per test, and a stand-in for the internet.

Nothing here reaches a real site or a real collection. Scryfall and Commander
Spellbook are answered from CARDS; any other address behaves as if offline.
"""

import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Set before anything is imported, so even a mistake can't open a real database.
_fallback = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DECKMANAGER_DATA"] = _fallback.name

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from deckmanager import app as web  # noqa: E402
from deckmanager import db, paths  # noqa: E402
from deckmanager.cards import importer, roles, scryfall  # noqa: E402,F401
from deckmanager.decks import brackets, combos, report  # noqa: E402,F401
from deckmanager.social import share  # noqa: E402,F401


def _card(name, type_line, text="", cmc=0, identity="", **more):
    card_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, name))
    return {
        "id": card_id, "name": name, "type_line": type_line, "oracle_text": text, "cmc": cmc,
        "color_identity": list(identity), "colors": list(identity), "set": "tst",
        "set_name": "Test Set", "collector_number": str(abs(hash(name)) % 500), "rarity": "rare",
        "mana_cost": "", "legalities": {"commander": "legal"}, "prices": {"usd": "1.50"},
        "image_uris": {"normal": f"https://cards.scryfall.io/normal/front/{card_id}.jpg"},
        "layout": "normal", **more}


CARDS = {c["name"].lower(): c for c in [
    _card("Goblin Chief", "Legendary Creature — Goblin", "Create a 1/1 Goblin token.", 4, "R",
          all_parts=[{"id": "token-goblin", "component": "token", "name": "Goblin",
                      "type_line": "Token Creature — Goblin"}]),
    _card("Sol Ring", "Artifact", "{T}: Add {C}{C}.", 1),
    _card("Mana Vault", "Artifact", "{T}: Add {C}{C}{C}.", 1),
    _card("Rhystic Study", "Enchantment", "You may draw a card.", 3, "U"),
    _card("Demonic Consultation", "Instant", "Exile cards.", 1, "B"),
    _card("Thassa's Oracle", "Creature — Merfolk", "You win the game.", 2, "U"),
    _card("Time Warp", "Sorcery", "Target player takes an extra turn after this one.", 5, "U"),
    _card("Time Stretch", "Sorcery", "Target player takes two extra turns after this one.", 10, "U"),
    _card("Armageddon", "Sorcery", "Destroy all lands.", 4, "W"),
    _card("Shock Bolt", "Instant", "Shock Bolt deals 2 damage to any target.", 1, "R"),
    _card("Plain Bear", "Creature — Bear", "", 2, "G"),
    _card("Banned Thing", "Artifact", "", 1, legalities={"commander": "banned"}),
    _card("Mountain", "Basic Land — Mountain", "({T}: Add {R}.)", 0, "R"),
]}
BY_ID = {c["id"]: c for c in CARDS.values()}
BY_ID["token-goblin"] = _card("Goblin", "Token Creature — Goblin", power="1", toughness="1") | {
    "id": "token-goblin"}
GAME_CHANGERS = ["Mana Vault", "Rhystic Study", "Demonic Consultation", "Thassa's Oracle"]


def _internet(request):
    url, body = request.url, json.loads(request.content or b"{}")
    if url.host == "api.scryfall.com":
        if url.path == "/cards/collection":
            found = [BY_ID.get(i.get("id")) or CARDS.get((i.get("name") or "").lower())
                     for i in body["identifiers"]]
            missing = [i for i, card in zip(body["identifiers"], found) if not card]
            return httpx.Response(200, json={"data": [c for c in found if c], "not_found": missing})
        if url.path == "/cards/named":
            card = CARDS.get(url.params["fuzzy"].lower())
            return httpx.Response(200 if card else 404, json=card or {})
        if url.path == "/cards/search" and "gamechanger" in url.params["q"]:
            return httpx.Response(200, json={"data": [CARDS[n.lower()] for n in GAME_CHANGERS]})
        card = BY_ID.get(url.path.rpartition("/")[2])
        return httpx.Response(200 if card else 404, json=card or {})
    if url.host == "backend.commanderspellbook.com":
        names = {c["card"] for c in body["main"]}
        pair = ["Demonic Consultation", "Thassa's Oracle"]
        combo = {"id": "1", "uses": [{"card": {"name": n}, "quantity": 1} for n in pair],
                 "requires": [], "produces": [{"feature": {"name": "Win the game"}}]}
        return httpx.Response(200, json={"results": {
            "included": [combo] if set(pair) <= names else [], "almostIncluded": []}})
    raise httpx.ConnectError("offline", request=request)


class _Client(httpx.Client):
    def __init__(self, **kwargs):
        super().__init__(**kwargs, transport=httpx.MockTransport(_internet))


def _post(url, **kwargs):
    timeout = kwargs.pop("timeout", None)
    with _Client(timeout=timeout) as client:
        return client.post(url, **kwargs)


httpx.Client, httpx.post = _Client, _post
scryfall.REQUEST_DELAY = 0


class AppTest(unittest.TestCase):
    """A fresh, empty app for each test, reached the way the page reaches it."""

    def setUp(self):
        self.people = {}
        self.sit("Ben")
        self.http = TestClient(web.app)
        self.addCleanup(self._leave)

    def _leave(self):
        self.wait()
        db.close_all()
        paths._resolved = None
        for folder in self.people.values():
            folder.cleanup()

    def sit(self, name):
        """Switch to one person's computer, setting it up the first time."""
        new = name not in self.people
        if new:
            self.people[name] = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        db.close_all()
        paths._resolved = Path(self.people[name].name)
        combos._cache.clear()
        brackets._last_try = 0.0
        if new:
            db.init_db()
            db.set_setting("my_name", name)

    @staticmethod
    def wait():
        """Card lookups run in the background; let them finish."""
        deadline = time.monotonic() + 10
        while scryfall.progress["running"] and time.monotonic() < deadline:
            time.sleep(0.01)

    def call(self, method, path, expect=200, **kwargs):
        reply = self.http.request(method, path, **kwargs)
        self.assertEqual(reply.status_code, expect, f"{method} {path}: {reply.text[:300]}")
        return reply.json() if "json" in reply.headers.get("content-type", "") else reply

    def get(self, path, **kwargs):
        return self.call("GET", path, **kwargs)

    def post(self, path, json=None, **kwargs):
        return self.call("POST", path, json=json, **kwargs)

    def deck(self, name, text):
        deck_id = self.post("/api/decks", {"name": name})["id"]
        self.assertEqual(self.post(f"/api/decks/{deck_id}/bulk", {"text": text})["skipped"], [])
        return deck_id

    def own(self, *cards, **counts):
        for name in cards:
            self.post("/api/collection/cards", {
                "scryfall_id": CARDS[name.lower()]["id"], "quantity": counts.get("each", 1)})


FULL_DECK = "Commander\n1 Goblin Chief\nDeck\n1 Sol Ring\n36 Mountain\n62 Shock Bolt"
