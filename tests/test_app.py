"""The page itself, settings, and where data lives."""

import re
import tempfile
from pathlib import Path

from tests.support import AppTest, db, paths, web


class Page(AppTest):
    def test_every_file_the_page_names_is_served(self):
        html = self.get("/").text
        links = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
        self.assertGreater(len(links), 6)
        for link in links:
            self.assertIn(f"?v={paths.VERSION}", link)
            self.assertEqual(self.get(link).headers["cache-control"], "no-cache")

    def test_every_theme_has_colours_and_is_applied(self):
        read = lambda ext: "".join(  # noqa: E731
            f.read_text(encoding="utf-8") for f in paths.static_dir().rglob(f"*.{ext}"))
        names = re.findall(r"\['(\w+)', '", re.search(r"THEMES = \[.*?\];", read("js"), re.S)[0])
        self.assertIn("slate", names)
        for name in names:
            self.assertIn(f'[data-theme="{name}"]', read("css"))
        self.post("/api/settings", {"theme": "island"})
        self.assertIn('data-theme="island"', self.get("/").text)
        self.post("/api/settings", {"theme": '"><script>'})
        self.assertNotIn("data-theme", self.get("/").text)

    def test_buttons_call_functions_that_exist(self):
        js = "".join(f.read_text(encoding="utf-8") for f in paths.static_dir().rglob("*.js"))
        html = (paths.static_dir() / "index.html").read_text(encoding="utf-8")
        defined = set(re.findall(r"^  (?:async )?(\w+)(?:\(|: )", js, re.M))
        self.assertEqual(set(re.findall(r"\bui\.(\w+)\(", js + html)) - defined, set())

    def test_no_two_routes_clash(self):
        areas = {id(m.router): m.router for m in vars(web).values()
                 if hasattr(m, "router") and m is not web.app}
        seen = [(m, re.sub(r"\{\w+\}", "{}", r.path)) for area in areas.values() for r in area.routes
                for m in r.methods]
        self.assertGreater(len(seen), 75)
        self.assertEqual(len(seen), len(set(seen)))


class Settings(AppTest):
    def test_keys_never_come_back(self):
        self.post("/api/settings", {"claude_api_key": "sk-SECRET"})
        self.assertNotIn("sk-SECRET", self.get("/api/settings", ).__repr__())
        self.assertTrue(self.get("/api/settings")["claude_api_key_set"])

    def test_source_runs_keep_data_beside_the_project(self):
        self.assertFalse(paths.INSTALLED)
        self.assertEqual(paths.default_data_dir(), Path(__file__).resolve().parent.parent / "data")

    def test_moving_the_database(self):
        self.deck("Goblins", "1 Sol Ring")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            self.assertTrue(paths.usable(Path(folder)))
            real, paths.set_data_dir = paths.set_data_dir, lambda p: setattr(paths, "_resolved", p)
            try:
                self.assertTrue(db.relocate(folder)["moved"])
                self.assertEqual(len(self.get("/api/decks")), 1)
            finally:
                paths.set_data_dir = real
                db.close_all()
