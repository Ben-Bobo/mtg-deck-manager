"""Building decks: adding cards, legality, versions, wishlist and tokens."""

from tests.support import CARDS, FULL_DECK, AppTest, roles


class Decks(AppTest):
    def test_pasted_list_sets_commander_and_maybeboard(self):
        deck = self.deck("Goblins", FULL_DECK + "\nSideboard\n2 Plain Bear")
        d = self.get(f"/api/decks/{deck}")
        self.assertEqual(d["stats"]["total"], 100)
        self.assertEqual([c["name"] for c in d["cards"] if c["is_commander"]], ["Goblin Chief"])
        self.assertEqual([c["name"] for c in d["maybeboard"]], ["Plain Bear"])
        self.assertNotIn("Plain Bear", self.get(f"/api/decks/{deck}/export").text)

    def test_legality_finds_each_kind_of_problem(self):
        deck = self.deck("Bad", "Commander\n1 Goblin Chief\nDeck\n2 Sol Ring\n1 Plain Bear\n1 Banned Thing")
        r = self.get(f"/api/decks/{deck}/legality")
        text = " ".join(i["title"] for i in r["issues"])
        for problem in ("short", "banned", "copy limit", "outside the colour identity"):
            self.assertIn(problem, text)

    def test_versions_put_a_deck_back(self):
        deck = self.deck("Goblins", FULL_DECK)
        saved = self.post(f"/api/decks/{deck}/versions", {"label": "good"})["id"]
        self.call("DELETE", f"/api/decks/{deck}/cards/{CARDS['sol ring']['id']}")
        self.post(f"/api/decks/{deck}/versions/{saved}/restore")
        self.assertEqual(self.get(f"/api/decks/{deck}")["stats"]["total"], 100)

    def test_copy_keeps_cards_and_bracket(self):
        deck = self.deck("Goblins", FULL_DECK)
        self.call("PATCH", f"/api/decks/{deck}", json={"bracket": 3})
        copy = self.get(f"/api/decks/{self.post(f'/api/decks/{deck}/copy')['id']}")
        self.assertEqual((copy["stats"]["total"], copy["bracket"]), (100, 3))

    def test_wishlist_shares_owned_copies_between_decks(self):
        self.own("Sol Ring")
        self.deck("One", "1 Sol Ring")
        self.deck("Two", "1 Sol Ring\n1 Rhystic Study")
        want = {c["name"]: c["need"] for c in self.get("/api/wishlist")["cards"]}
        self.assertEqual(want, {"Sol Ring": 1, "Rhystic Study": 1})

    def test_lab_swaps_are_read_and_applied(self):
        deck = self.deck("Goblins", FULL_DECK)
        reply = "Sure.\n```swaps\n- OUT: Sol Ring\n+ IN: Mana Vault\n```"
        changes = self.post("/api/lab/parse", {"deck_id": deck, "text": reply})["changes"]
        self.assertEqual(self.post("/api/lab/apply", {"deck_id": deck, "changes": changes})["skipped"], [])
        names = {c["name"] for c in self.get(f"/api/decks/{deck}")["cards"]}
        self.assertTrue("Mana Vault" in names and "Sol Ring" not in names)
        prompt = self.post("/api/lab/prompt", {"deck_id": deck, "question": "Help?"})["prompt"]
        self.assertIn("Commander Bracket", prompt)

    def test_tokens(self):
        found = self.get(f"/api/decks/{self.deck('Goblins', FULL_DECK)}/tokens")
        self.assertEqual([(t["name"], t["pt"]) for t in found], [("Goblin", "1/1")])

    def test_roles_can_be_corrected(self):
        self.assertEqual(roles.guess({"type_line": "Artifact", "oracle_text": "{T}: Add {C}{C}."}), ["ramp"])
        deck = self.deck("Goblins", FULL_DECK)
        ramp = lambda: self.get(f"/api/decks/{deck}")["roles"][1]["n"]  # noqa: E731
        self.assertEqual(ramp(), 1)
        self.post("/api/roles", {"name": "Sol Ring", "roles": []})
        self.assertEqual(ramp(), 0)
