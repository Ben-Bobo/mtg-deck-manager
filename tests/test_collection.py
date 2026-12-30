"""Importing collections and lists, and editing what you own."""

import unittest

from tests.support import CARDS, AppTest, importer

HEAD = ("Binder Name,Binder Type,Name,Set code,Set name,Collector number,Foil,Rarity,Quantity,"
        "ManaBox ID,Scryfall ID,Purchase price,Misprint,Altered,Condition,Language,"
        "Purchase price currency,Added\n")


def row(name, n, binder="Box", kind="binder"):
    return (f'{binder},{kind},"{name}",TST,Test Set,1,normal,rare,{n},1,{CARDS[name.lower()]["id"]},'
            "1.00,false,false,near_mint,en,USD,2026-01-01\n")


class ReadingLists(unittest.TestCase):
    def test_sections_counts_and_printings(self):
        got = importer.parse_decklist(
            "Commander\n1 Goblin Chief (TST) 12 *F*\nDeck\n4x Sol Ring\nMountain\nSideboard\n2 Plain Bear")
        self.assertEqual([(e["quantity"], e["name"], e["section"]) for e in got], [
            (1, "Goblin Chief", "commander"), (4, "Sol Ring", ""), (1, "Mountain", ""),
            (2, "Plain Bear", "maybe")])
        self.assertEqual((got[0]["set_code"], got[0]["foil"]), ("TST", "foil"))


class Collection(AppTest):
    def load(self, text, name="ManaBox.csv", mode=""):
        r = self.call("POST", f"/api/import?mode={mode}", files={"file": (name, text.encode())})
        self.wait()
        return r

    def owned(self):
        return {c["name"]: c["owned"] for c in self.get("/api/collection")["cards"]}

    def test_reimport_replaces_and_makes_decks(self):
        self.load(HEAD + row("Sol Ring", 3) + row("Goblin Chief", 1, "Goblins", "deck"))
        self.assertEqual(self.owned(), {"Sol Ring": 3, "Goblin Chief": 1})
        self.assertEqual([d["name"] for d in self.get("/api/decks")], ["Goblins"])
        self.load(HEAD + row("Sol Ring", 2))
        self.assertEqual(self.owned(), {"Sol Ring": 2})

    def test_hand_edits_survive_the_same_file(self):
        text = HEAD + row("Sol Ring", 3)
        self.load(text)
        copy = self.get(f"/api/card/{CARDS['sol ring']['id']}")["copies"][0]
        self.call("PATCH", "/api/collection/cards", json={
            "scryfall_id": CARDS["sol ring"]["id"], "quantity": 5,
            **{k: copy[k] for k in ("foil", "condition", "language", "binder_name")}})
        self.load(text)
        self.assertEqual(self.owned(), {"Sol Ring": 5})

    def test_plain_list_asks_first_and_can_become_a_deck(self):
        self.assertTrue(self.load("2 Sol Ring", "list.txt")["needs_choice"])
        self.assertEqual(self.load("2 Sol Ring", "list.txt", "deck")["deck_name"], "list")
        self.assertEqual(self.load("2 Sol Ring", "list.txt", "deck")["deck_name"], "list (2)")

    def test_export_can_be_imported_again(self):
        self.own("Sol Ring", "Plain Bear", each=2)
        before, text = self.owned(), self.get("/api/collection/export").text
        self.load(text)
        self.assertEqual(self.owned(), before)
