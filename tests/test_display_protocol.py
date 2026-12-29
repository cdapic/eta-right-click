import json
import os
import socket
import sys
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import main


DISPLAY_PAYLOAD = {
    "name": "display",
    "monitors": [
        {
            "x": 0,
            "y": 0,
            "width": 1152,
            "height": 768,
            "scale": 1.6667,
            "transform": 0,
            "primary": True,
            "connectors": ["eDP-1"],
            "builtin": True,
        }
    ],
}


class ParseDisplayReplyTests(unittest.TestCase):
    def test_valid_reply_is_validated(self):
        monitors = main._parse_display_reply(DISPLAY_PAYLOAD)
        self.assertEqual(len(monitors), 1)
        self.assertEqual(monitors[0]["connector"], "eDP-1")
        self.assertEqual(monitors[0]["width"], 1152)
        self.assertTrue(monitors[0]["builtin"])

    def test_wrong_name_or_non_dict_returns_none(self):
        self.assertIsNone(main._parse_display_reply({"name": "window"}))
        self.assertIsNone(main._parse_display_reply({"monitors": []}))
        self.assertIsNone(main._parse_display_reply(None))
        self.assertIsNone(main._parse_display_reply([]))
        self.assertIsNone(main._parse_display_reply("display"))
        self.assertIsNone(main._parse_display_reply(123))

    def test_valid_name_with_invalid_monitors_returns_empty_list(self):
        self.assertEqual(
            main._parse_display_reply({"name": "display", "monitors": "bad"}),
            [],
        )
        self.assertEqual(
            main._parse_display_reply({"name": "display"}), []
        )


class QueryDisplayLayoutTests(unittest.TestCase):
    def setUp(self):
        self._saved_connections = list(main.agent_connections)
        self._saved_display = main._display_monitors
        main.agent_connections[:] = []
        main._display_monitors = None
        self.sockets = []

    def tearDown(self):
        main._display_monitors = self._saved_display
        for sock in self.sockets:
            try:
                sock.close()
            except OSError:
                pass
        existing = list(main.agent_connections)
        main.agent_connections[:] = self._saved_connections
        for sock in existing:
            if sock not in self._saved_connections:
                try:
                    sock.close()
                except OSError:
                    pass

    def _socketpair(self):
        server, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sockets.extend([server, peer])
        return server, peer

    def _peer_responder(self, peer, response_bytes=None, close=False):
        seen = []

        def run():
            try:
                data = b""
                while b"\n" not in data:
                    chunk = peer.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                seen.append(data)
                if close:
                    peer.close()
                    return
                if response_bytes is not None:
                    peer.sendall(response_bytes)
            except OSError:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, seen

    def test_query_display_layout_roundtrip(self):
        server, peer = self._socketpair()
        main.agent_connections[:] = [server]
        thread, seen = self._peer_responder(
            peer, (json.dumps(DISPLAY_PAYLOAD) + "\n").encode()
        )
        monitors = main.query_display_layout(timeout=1.0)
        thread.join(timeout=2)

        self.assertEqual(len(monitors), 1)
        self.assertEqual(monitors[0]["connector"], "eDP-1")
        self.assertEqual(monitors[0]["transform"], 0)
        self.assertEqual(len(seen), 1)
        request = json.loads(seen[0].decode())
        self.assertEqual(request, {"name": "display"})
        self.assertIn(server, main.agent_connections)

    def test_invalid_reply_clears_connection_and_continues(self):
        bad_server, bad_peer = self._socketpair()
        good_server, good_peer = self._socketpair()
        main.agent_connections[:] = [bad_server, good_server]

        bad_thread, _ = self._peer_responder(bad_peer, b"not json\n")
        good_thread, _ = self._peer_responder(
            good_peer, (json.dumps(DISPLAY_PAYLOAD) + "\n").encode()
        )
        monitors = main.query_display_layout(timeout=1.0)
        bad_thread.join(timeout=2)
        good_thread.join(timeout=2)

        self.assertEqual(len(monitors), 1)
        self.assertNotIn(bad_server, main.agent_connections)
        self.assertIn(good_server, main.agent_connections)

    def test_garbage_and_wrong_name_do_not_raise(self):
        for response, expected_kept in (
            (b"garbage\n", False),
            (b"[1,2,3]\n", True),
            (b'{"name":"window"}\n', True),
            (b"null\n", True),
        ):
            with self.subTest(response=response):
                server, peer = self._socketpair()
                main.agent_connections[:] = [server]
                thread, _ = self._peer_responder(peer, response)
                self.assertIsNone(main.query_display_layout(timeout=1.0))
                thread.join(timeout=2)
                if expected_kept:
                    self.assertEqual(main.agent_connections, [server])
                else:
                    self.assertEqual(main.agent_connections, [])

    def test_disconnect_does_not_raise_and_clears_connection(self):
        server, peer = self._socketpair()
        main.agent_connections[:] = [server]
        thread, _ = self._peer_responder(peer, close=True)
        self.assertIsNone(main.query_display_layout(timeout=1.0))
        thread.join(timeout=2)
        self.assertEqual(main.agent_connections, [])

    def test_no_agent_returns_none(self):
        self.assertIsNone(main.query_display_layout())


class DisplayCacheTests(unittest.TestCase):
    def setUp(self):
        self._saved_display = main._display_monitors
        main._display_monitors = None

    def tearDown(self):
        main._display_monitors = self._saved_display

    def test_refresh_updates_cache_and_get_returns_copy(self):
        monitors = [{
            "x": 0, "y": 0, "width": 1152, "height": 768,
            "scale": 1.6667, "transform": 0, "primary": True,
            "connector": "eDP-1", "connectors": ["eDP-1"], "builtin": True,
        }]
        with mock.patch.object(
            main, "query_display_layout", return_value=monitors
        ):
            self.assertTrue(main.refresh_display_layout())
        fetched = main.get_display_layout()
        self.assertEqual(fetched, monitors)
        fetched[0]["x"] = 999
        fetched[0]["connectors"].append("HDMI-1")
        again = main.get_display_layout()
        self.assertEqual(again[0]["x"], 0)
        self.assertEqual(again[0]["connectors"], ["eDP-1"])

    def test_refresh_failure_keeps_existing_cache(self):
        monitors = [{
            "x": 0, "y": 0, "width": 100, "height": 50,
            "scale": 1.0, "transform": 0, "primary": True,
            "connector": "eDP-1", "connectors": ["eDP-1"], "builtin": False,
        }]
        with mock.patch.object(
            main, "query_display_layout", return_value=monitors
        ):
            self.assertTrue(main.refresh_display_layout())
        with mock.patch.object(
            main, "query_display_layout", return_value=None
        ):
            self.assertFalse(main.refresh_display_layout())
        self.assertEqual(main.get_display_layout(), monitors)

    def test_get_returns_none_when_cache_empty(self):
        self.assertIsNone(main.get_display_layout())


if __name__ == "__main__":
    unittest.main()
