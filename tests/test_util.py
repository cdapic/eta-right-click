import os
import struct
import sys
import unittest
from unittest import mock

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import util


class FakeSocket:
    def __init__(self, connect_error=None, send_error=None):
        self.connect_error = connect_error
        self.send_error = send_error
        self.connected = False
        self.connect_calls = 0
        self.sent = []
        self.closed = False

    def connect(self, _path):
        self.connect_calls += 1
        if self.connect_error is not None:
            raise self.connect_error
        self.connected = True

    def sendall(self, data):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(data)

    def close(self):
        self.closed = True


class SendEvTests(unittest.TestCase):
    def setUp(self):
        util._sock = None

    def tearDown(self):
        if util._sock is not None:
            try:
                util._sock.close()
            except Exception:
                pass
        util._sock = None

    def test_connect_failure_retries_on_next_call(self):
        bad = FakeSocket(connect_error=OSError("not running"))
        good = FakeSocket()
        with mock.patch.object(util.socket, "socket", side_effect=[bad, good]):
            util.send_ev(3, 0, 0)
            self.assertIsNone(util._sock)
            self.assertTrue(bad.closed)

            util.send_ev(3, 0, 0)
            self.assertIs(util._sock, good)
            self.assertEqual(len(good.sent), 1)
            self.assertEqual(len(good.sent[0]), 12)
            self.assertEqual(struct.unpack("iii", good.sent[0]), (3, 0, 0))

    def test_send_failure_drops_socket_and_reconnects(self):
        broken = FakeSocket()
        replacement = FakeSocket()
        with mock.patch.object(util.socket, "socket", side_effect=[broken, replacement]):
            util.send_ev(3, 0, 0)
            self.assertIs(util._sock, broken)
            broken.send_error = BrokenPipeError("closed")
            util.send_ev(3, 0, 0)
            self.assertIsNone(util._sock)
            self.assertTrue(broken.closed)

            util.send_ev(3, 0, 1)
            self.assertIs(util._sock, replacement)
            self.assertEqual(struct.unpack("iii", replacement.sent[0]), (3, 0, 1))

    def test_protocol_is_twelve_bytes(self):
        good = FakeSocket()
        with mock.patch.object(util.socket, "socket", return_value=good):
            util.send_ev(3, 53, 123)
        self.assertEqual(good.sent, [struct.pack("iii", 3, 53, 123)])
        self.assertEqual(len(good.sent[0]), 12)


if __name__ == "__main__":
    unittest.main()
