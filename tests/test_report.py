"""Brackets and the report card."""

import unittest

from tests.support import FULL_DECK, AppTest, brackets, report


def _denies(text, name="Some Card"):
    return brackets.is_land_denial({"name": name, "oracle_text": text})


class LandDenial(unittest.TestCase):
    def test_wiping_or_locking_lands_counts(self):
        for text in ("Destroy all lands.", "Destroy all nonbasic lands.",
                     "Destroy all artifacts, creatures, and lands.",
                     "Return all lands to their owners' hands.", "Nonbasic lands are Mountains.",
                     "Exile all permanents.", "Each player sacrifices four lands."):
            self.assertTrue(_denies(text), text)
        self.assertTrue(_denies("", "Winter Orb"))

    def test_ordinary_cards_do_not(self):
        for text in ("Destroy target land.", "Destroy all nonland permanents.", "Destroy all creatures.",
                     "Destroy all permanents except for artifacts and lands.",
                     "Destroy all lands you control.", "Each player sacrifices a land."):
            self.assertFalse(_denies(text), text)


class Brackets(AppTest):
    def floor(self, *names):
        self.n = getattr(self, "n", 0) + 1
        self.last = self.deck(f"Deck {self.n}", "\n".join(f"1 {n}" for n in names))
        return self.get(f"/api/decks/{self.last}/report")["bracket"]["floor"]

    def test_each_limit(self):
        self.assertEqual(self.floor("Sol Ring", "Plain Bear"), 1)
        self.assertEqual(self.floor("Time Warp"), 1)                    # one is fine
        self.assertEqual(self.floor("Rhystic Study"), 3)                # a Game Changer
        self.assertEqual(self.floor("Mana Vault"), 4)                   # fast mana
        self.assertEqual(self.floor("Time Warp", "Time Stretch"), 4)
        self.assertEqual(self.floor("Armageddon"), 5)

    def test_combos_count_only_once_looked_up(self):
        self.assertEqual(self.floor("Demonic Consultation", "Thassa's Oracle"), 3)
        self.get(f"/api/decks/{self.last}/combos")
        b = self.get(f"/api/decks/{self.last}/report")["bracket"]
        self.assertEqual((b["floor"], b["combos_checked"]), (4, True))

    def test_your_own_bracket(self):
        self.floor("Armageddon")
        self.call("PATCH", f"/api/decks/{self.last}", json={"bracket": 2})
        self.assertTrue(self.get(f"/api/decks/{self.last}/report")["bracket"]["too_low"])
        self.call("PATCH", f"/api/decks/{self.last}", json={"bracket": 9}, expect=400)

    def test_bundled_list_covers_fast_mana(self):
        self.assertLessEqual(brackets.FAST_MANA, {n.lower() for n in brackets.BUNDLED})


class Grades(AppTest):
    def test_a_full_deck_is_graded_the_same_way_twice(self):
        deck = self.deck("Goblins", FULL_DECK)
        first = self.get(f"/api/decks/{deck}/report")
        self.assertTrue(first["graded"])
        self.assertEqual(first, self.get(f"/api/decks/{deck}/report"))

    def test_an_unfinished_deck_is_not_graded(self):
        r = self.get(f"/api/decks/{self.deck('Small', '1 Sol Ring')}/report")
        self.assertFalse(r["graded"])
        self.assertIn("80 cards", r["reason"])

    def test_land_count_drives_consistency(self):
        def smooth(lands):
            blank = {"cmc": 3, "is_commander": 0, "roles": [], "type_line": "Creature"}
            return report.simulate([{**blank, "type_line": "Land", "quantity": lands},
                                    {**blank, "quantity": 99 - lands}])["smooth"]
        self.assertGreater(smooth(38), smooth(24))
        self.assertGreater(smooth(38), smooth(60))
