import importlib.util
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

AGENT_PATH = os.path.join(ROOT, "agent", "gnome_wayland.py")
_spec = importlib.util.spec_from_file_location(
    "gnome_wayland_agent", AGENT_PATH
)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)


class HandleRequestTests(unittest.TestCase):
    def test_window_request_normalizes_and_passes_fractions(self):
        calls = []

        def fake_lookup(fx, fy):
            calls.append((fx, fy))
            return {
                "class": ["org.gnome.Nautilus", "Nautilus"],
                "x": 20,
                "y": 40,
                "w": 800,
                "h": 600,
            }

        result = agent.handle_request(
            {"name": "window", "x": 960, "y": 540, "w": 3840, "h": 2160},
            window_lookup=fake_lookup,
        )
        self.assertEqual(calls, [(0.25, 0.25)])
        self.assertEqual(result, {
            "class": ["org.gnome.Nautilus", "Nautilus"],
            "x": 20,
            "y": 40,
            "w": 800,
            "h": 600,
        })

    def test_window_request_clamps_fractions(self):
        for x, w, expected_fx in (
            (-100, 100, 0.0),
            (200, 100, 1.0),
            (0, 100, 0.0),
            (50, 100, 0.5),
        ):
            with self.subTest(x=x, w=w):
                seen = []
                result = agent.handle_request(
                    {"name": "window", "x": x, "y": 0, "w": w, "h": 100},
                    window_lookup=lambda fx, fy: (
                        seen.append((fx, fy)) or
                        {"class": ["a"], "x": 1, "y": 2, "w": 3, "h": 4}
                    ),
                )
                self.assertIsNotNone(result)
                self.assertEqual(seen[0][0], expected_fx)
                self.assertEqual(seen[0][1], 0.0)

    def test_window_request_invalid_fields_return_none(self):
        lookup = mock.Mock(return_value={
            "class": ["a"], "x": 0, "y": 0, "w": 1, "h": 1,
        })
        for request in (
            {"name": "window", "x": 0, "y": 0, "w": 0, "h": 100},
            {"name": "window", "x": 0, "y": 0, "w": 100, "h": -1},
            {"name": "window", "x": "bad", "y": 0, "w": 100, "h": 100},
            {"name": "window", "x": 0, "y": 0, "w": 100},
            {"name": "window", "x": 0, "y": 0, "w": 100, "h": None},
            {"name": "window", "w": 100, "h": 100},
        ):
            with self.subTest(request=request):
                self.assertIsNone(agent.handle_request(
                    request, window_lookup=lookup
                ))
        lookup.assert_not_called()

    def test_window_lookup_none_or_exception_returns_none(self):
        request = {"name": "window", "x": 0, "y": 0, "w": 100, "h": 100}
        self.assertIsNone(agent.handle_request(
            request, window_lookup=lambda fx, fy: None
        ))

        def raise_lookup(fx, fy):
            raise RuntimeError("boom")

        self.assertIsNone(agent.handle_request(
            request, window_lookup=raise_lookup
        ))

    def test_window_lookup_bad_result_return_none(self):
        request = {"name": "window", "x": 0, "y": 0, "w": 100, "h": 100}
        for result in (
            "not-a-dict",
            {"class": ["a"], "x": 0, "y": 0, "w": 1},
            {"class": ["a"], "x": "bad", "y": 0, "w": 1, "h": 1},
        ):
            with self.subTest(result=result):
                self.assertIsNone(agent.handle_request(
                    request, window_lookup=lambda fx, fy, r=result: r
                ))

    def test_display_request_returns_monitors(self):
        layout = {"name": "display", "monitors": [
            {"x": 0, "y": 0, "width": 1920, "height": 1080},
        ]}
        self.assertEqual(
            agent.handle_request(
                {"name": "display"},
                display_layout=lambda: layout,
            ),
            layout,
        )
        self.assertIsNone(agent.handle_request(
            {"name": "display"}, display_layout=lambda: None
        ))
        self.assertIsNone(agent.handle_request(
            {"name": "display"}, display_layout=lambda: "bad"
        ))

        def raise_display():
            raise RuntimeError("boom")

        self.assertIsNone(agent.handle_request(
            {"name": "display"}, display_layout=raise_display
        ))

    def test_unknown_or_non_dict_returns_none(self):
        for request in (
            None,
            [],
            "window",
            42,
            {"name": "unknown"},
            {},
        ):
            with self.subTest(request=request):
                self.assertIsNone(agent.handle_request(request))


class ServeConnectionTests(unittest.TestCase):
    def _run_server(self, handler=None):
        server, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        errors = []

        def run():
            try:
                agent._serve_connection(server, handler=handler)
            except Exception as err:
                errors.append(err)
            finally:
                server.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, peer, errors

    def _read_line(self, sock):
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(1024)
            if not chunk:
                break
            data += chunk
        return data

    def test_window_request_roundtrip_and_multiline(self):
        def handler(request):
            return {
                "class": ["org.gnome.Nautilus"],
                "x": request["x"],
                "y": request["y"],
                "w": request["w"],
                "h": request["h"],
            }

        thread, peer, errors = self._run_server(handler)
        try:
            peer.sendall(
                b'{"name":"window","x":960,"y":540,"w":3840,"h":2160}\n'
                b'{"name":"window","x":1,"y":2,"w":3,"h":4}\n'
            )
            first = json.loads(self._read_line(peer))
            second = json.loads(self._read_line(peer))
            self.assertEqual(first, {
                "class": ["org.gnome.Nautilus"],
                "x": 960, "y": 540, "w": 3840, "h": 2160,
            })
            self.assertEqual(second, {
                "class": ["org.gnome.Nautilus"],
                "x": 1, "y": 2, "w": 3, "h": 4,
            })
            peer.shutdown(socket.SHUT_WR)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
        finally:
            peer.close()

    def test_invalid_json_replies_null_and_continues(self):
        thread, peer, errors = self._run_server(
            lambda request: {"class": [], "x": 0, "y": 0, "w": 1, "h": 1}
        )
        try:
            peer.sendall(b"not json\n")
            self.assertEqual(self._read_line(peer), b"null\n")
            peer.sendall(b'{"name":"window","x":0,"y":0,"w":1,"h":1}\n')
            reply = json.loads(self._read_line(peer))
            self.assertEqual(reply["class"], [])
            peer.shutdown(socket.SHUT_WR)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
        finally:
            peer.close()

    def test_handler_exception_replies_null_and_continues(self):
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return {"ok": True}

        thread, peer, errors = self._run_server(handler)
        try:
            peer.sendall(b'{"name":"window"}\n{"name":"x"}\n')
            self.assertEqual(self._read_line(peer), b"null\n")
            self.assertEqual(json.loads(self._read_line(peer)), {"ok": True})
            peer.shutdown(socket.SHUT_WR)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
        finally:
            peer.close()

    def test_eof_exits_cleanly(self):
        thread, peer, errors = self._run_server(lambda request: None)
        peer.close()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_oversized_buffer_exits(self):
        thread, peer, errors = self._run_server(lambda request: None)
        try:
            peer.sendall(b"x" * (agent.MAX_MESSAGE_SIZE + 1))
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
        finally:
            peer.close()


if __name__ == "__main__":
    unittest.main()
