"""Sharing between two people, and the playgroup log."""

import base64
import json
import zlib

from tests.support import FULL_DECK, AppTest, share


def pack(data):
    return share.PREFIX + base64.urlsafe_b64encode(zlib.compress(json.dumps(data).encode())).decode()


class Friends(AppTest):
    def swap(self, code, **kwargs):
        return self.post("/api/share/open", {"code": code}, **kwargs)

    def test_trades_show_from_both_sides(self):
        self.own("Rhystic Study")
        code = self.post("/api/share", {"decks": []})["code"]
        self.sit("Sam")
        self.deck("Blue", "1 Rhystic Study")
        self.swap(code)
        self.assertEqual([c["name"] for c in self.get("/api/friends")["friends"][0]["get"]], ["Rhystic Study"])
        code = self.post("/api/share", {"decks": []})["code"]
        self.sit("Ben")
        self.swap(code)
        self.assertEqual([c["name"] for c in self.get("/api/friends")["friends"][0]["give"]], ["Rhystic Study"])

    def test_deck_suggestions_round_trip(self):
        deck = self.deck("Goblins", FULL_DECK)
        code = self.get(f"/api/decks/{deck}/share")["code"]
        self.assertLess(len(code), 2000)
        self.sit("Sam")
        self.own("Sol Ring")
        opened = self.swap(code)
        url = f"/api/friends/{opened['friend_id']}/decks/{opened['ref']}"
        seen = self.get(url)
        self.assertEqual((seen["have"], seen["total"]), (37, 100))    # Sol Ring and the basics
        copy = self.post(url + "/copy")
        self.assertEqual(self.get(f"/api/decks/{copy['deck_id']}")["stats"]["total"], 100)
        ideas = self.post(url + "/suggest", {"note": "faster", "changes": [
            {"action": "remove", "name": "Sol Ring"}, {"action": "add", "name": "Mana Vault"}]})["code"]
        self.swap(ideas, expect=400)                                    # Sam's own code
        self.sit("Ben")
        self.swap(ideas)
        [f] = self.get(f"/api/decks/{deck}/feedback")
        self.post(f"/api/feedback/{f['id']}", {"index": 1, "accept": True})
        self.post(f"/api/feedback/{f['id']}", {"index": 0, "accept": False})
        self.post(f"/api/feedback/{f['id']}", {"index": 1, "accept": True}, expect=400)
        names = {c["name"] for c in self.get(f"/api/decks/{deck}")["cards"]}
        self.assertLessEqual({"Sol Ring", "Mana Vault"}, names)

    def test_lent_cards_are_not_spare(self):
        self.own("Sol Ring")
        self.assertEqual(len(share.spares()), 1)
        self.post("/api/loans", {"friend": "Sam", "name": "sol ring"})
        self.assertEqual(share.spares(), [])
        self.post(f"/api/loans/{self.get('/api/friends')['loans'][0]['id']}/returned")
        self.assertEqual(len(share.spares()), 1)

    def test_bad_codes_are_refused(self):
        who = {"id": "a" * 32, "name": "x"}
        bomb = share.PREFIX + base64.urlsafe_b64encode(zlib.compress(b"0" * 20_000_000)).decode()
        for code in ("", "hello", "DM1:", "DM1:!!!", bomb, pack([]), pack({"kind": "share"}),
                     pack({"kind": "new", "from": who}), pack({"kind": "deck", "from": who, "deck": {}})):
            self.swap(code, expect=400)

    def test_a_game_reaches_both_logs_once(self):
        mine = self.deck("Goblins", FULL_DECK)
        me = share.me()["id"]
        self.sit("Sam")
        theirs, sam = self.deck("Bears", "1 Plain Bear"), share.me()["id"]
        self.sit("Ben")
        match = self.post("/api/play/matches", {"turns": 8, "players": [
            {"name": "Ben", "pid": me, "owner": me, "ref": mine, "deck": "Goblins", "won": True},
            {"name": "Sam", "pid": sam, "owner": sam, "ref": theirs, "deck": "Bears"}, {"name": "Alex"}]})
        self.assertEqual(self.get(f"/api/decks/{mine}/games")["win"], 1)
        code = self.get(f"/api/play/matches/{match['id']}/share")["code"]
        self.sit("Sam")
        self.swap(code)
        self.swap(code)
        self.assertEqual(self.get(f"/api/decks/{theirs}/games")["loss"], 1)
        self.assertEqual({p["name"]: p["wins"] for p in self.get("/api/play")["players"]},
                         {"Ben": 1, "Sam": 0, "Alex": 0})
        self.sit("Ben")
        self.call("DELETE", f"/api/play/matches/{match['id']}")
        self.assertEqual(self.get(f"/api/decks/{mine}/games")["games"], [])

    def test_only_one_winner(self):
        self.post("/api/play/matches", {"players": [{"name": "a", "won": True}, {"name": "b", "won": True}]},
                  expect=400)

    def test_live_game_is_kept(self):
        self.call("PUT", "/api/play/live", json={"turn": 3})
        self.assertEqual(self.get("/api/play")["live"], {"turn": 3})
        self.call("DELETE", "/api/play/live")
        self.assertIsNone(self.get("/api/play")["live"])
