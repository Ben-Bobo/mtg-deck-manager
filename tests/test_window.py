"""How the app opens: its address, and a window or a tab."""

import socket
from unittest import mock

from deckmanager import main, window
from tests.support import AppTest


class Opening(AppTest):
    def opened(self, browser="edge.exe", **popen):
        with mock.patch.object(window, "app_browser", return_value=browser), \
                mock.patch.object(window.subprocess, "Popen", **popen) as app, \
                mock.patch.object(window.webbrowser, "open") as tab:
            window.show("http://x")
        return app.call_args and app.call_args[0][0], tab.called

    def test_window_unless_settings_say_tab(self):
        self.assertEqual(self.opened(), (["edge.exe", "--app=http://x"], False))
        self.post("/api/settings", {"open_in": "tab"})
        self.assertEqual(self.opened(), (None, True))
        self.post("/api/settings", {"open_in": "window"})
        self.assertFalse(self.opened()[1])

    def test_falls_back_to_a_tab(self):
        self.assertTrue(self.opened(browser=None)[1])
        self.assertTrue(self.opened(side_effect=OSError)[1])

    def test_address_hides_only_the_standard_port(self):
        self.assertEqual(window.address(80), "http://deckmanager.localhost")
        self.assertEqual(window.address(8000), "http://deckmanager.localhost:8000")

    def test_a_port_in_use_is_skipped(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            self.assertFalse(main.is_free(port))
            with mock.patch.object(main, "PREFERRED_PORTS", [port]):
                self.assertNotEqual(main.free_port(), port)
        self.assertTrue(main.is_free(port))
