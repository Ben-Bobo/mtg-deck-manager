"""Backups must be complete, safe to hand around, and safe to restore."""

import sqlite3
import tempfile
from pathlib import Path

from tests.support import FULL_DECK, AppTest, db, paths


class Backup(AppTest):
    def setUp(self):
        super().setUp()
        self.own("Sol Ring", each=3)
        self.deck("Goblins", FULL_DECK)
        db.set_setting("claude_api_key", "sk-SECRET")
        self.file = self.get("/api/backup").content

    def restore(self, data, confirm=True, **kwargs):
        return self.call("POST", f"/api/backup/restore?confirm={confirm}",
                         files={"file": ("b.db", data)}, **kwargs)

    def altered(self, *statements):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "b.db"
            path.write_bytes(self.file)
            conn = sqlite3.connect(path)
            for sql in statements:
                conn.execute(sql)
            conn.commit()
            conn.close()
            return path.read_bytes()

    def test_keys_stay_out_of_the_file(self):
        self.assertNotIn(b"sk-SECRET", self.file)

    def test_everything_comes_back(self):
        before = self.get("/api/decks"), self.get("/api/collection")
        self.post("/api/reset")
        self.assertEqual(self.get("/api/decks"), [])
        self.restore(self.file)
        self.assertEqual((self.get("/api/decks"), self.get("/api/collection")), before)
        self.assertEqual(db.get_setting("claude_api_key"), "sk-SECRET")

    def test_looking_changes_nothing(self):
        self.post("/api/reset")
        self.assertEqual(self.restore(self.file, confirm=False)["backup"], {"decks": 1, "copies": 3})
        self.assertEqual(self.get("/api/decks"), [])

    def test_bad_files_are_refused(self):
        newer = self.altered("PRAGMA user_version = 99")
        other = self.altered("DROP TABLE decks")
        for data in (b"hello", self.file[:20000], newer, other):
            self.restore(data, expect=400)
        self.assertEqual(len(self.get("/api/decks")), 1)

    def test_a_backup_from_an_older_version(self):
        old = self.altered("ALTER TABLE decks DROP COLUMN bracket", "DROP TABLE matches",
                           "PRAGMA user_version = 0")
        self.restore(old)
        self.assertEqual(len(self.get("/api/decks")), 1)

    def test_a_safety_copy_can_undo_it(self):
        self.deck("Second", "1 Sol Ring")
        saved = Path(self.restore(self.file)["safety_copy"])
        self.assertEqual(saved.parent, paths.data_dir())
        self.assertEqual(len(self.get("/api/decks")), 1)
        self.restore(saved.read_bytes())
        self.assertEqual(len(self.get("/api/decks")), 2)
