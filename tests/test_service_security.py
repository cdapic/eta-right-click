import os
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import main


class FakePeerConnection:
    def __init__(self, credentials=None, error=None):
        self.credentials = credentials
        self.error = error
        self.getsockopt_calls = []

    def getsockopt(self, level, option, size):
        self.getsockopt_calls.append((level, option, size))
        if self.error is not None:
            raise self.error
        return self.credentials


class PeerUidTests(unittest.TestCase):
    def test_peer_uid_parses_peercred(self):
        conn = FakePeerConnection(struct.pack("3i", 4242, 1000, 1000))
        self.assertEqual(main._peer_uid(conn), 1000)
        self.assertEqual(
            conn.getsockopt_calls,
            [(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)],
        )

    def test_peer_uid_returns_none_on_getsockopt_failure(self):
        conn = FakePeerConnection(error=OSError("unsupported"))
        self.assertIsNone(main._peer_uid(conn))

    def test_peer_uid_returns_none_on_invalid_payload(self):
        conn = FakePeerConnection(b"short")
        self.assertIsNone(main._peer_uid(conn))


class SessionQueryTests(unittest.TestCase):
    def _patch_gio(self, bus):
        fake_gio = SimpleNamespace(
            BusType=SimpleNamespace(SYSTEM=object()),
            DBusCallFlags=SimpleNamespace(NONE=0),
            bus_get_sync=mock.Mock(return_value=bus),
        )
        return mock.patch.object(main, "Gio", fake_gio)

    def test_list_sessions_filters_empty_seat(self):
        bus = mock.Mock()
        bus.call_sync.return_value = SimpleNamespace(
            unpack=lambda: (
                (
                    ("s1", 1000, "alice", "seat0", "/org/freedesktop/login1/session/1"),
                    ("s2", 1001, "bob", "", "/org/freedesktop/login1/session/2"),
                    ("s3", 1002, "carol", "seat1", "/org/freedesktop/login1/session/3"),
                ),
            )
        )
        with self._patch_gio(bus):
            self.assertEqual(main._active_local_session_uids(), {1000, 1002})

        args, _kwargs = bus.call_sync.call_args
        self.assertEqual(args[0], "org.freedesktop.login1")
        self.assertEqual(args[1], "/org/freedesktop/login1")
        self.assertEqual(args[2], "org.freedesktop.login1.Manager")
        self.assertEqual(args[3], "ListSessions")
        self.assertEqual(args[7], 1000)

    def test_list_sessions_error_returns_empty_set(self):
        bus = mock.Mock()
        bus.call_sync.side_effect = RuntimeError("dbus unavailable")
        with self._patch_gio(bus):
            self.assertEqual(main._active_local_session_uids(), set())

    def test_bus_connection_error_returns_empty_set(self):
        fake_gio = SimpleNamespace(
            BusType=SimpleNamespace(SYSTEM=object()),
            DBusCallFlags=SimpleNamespace(NONE=0),
            bus_get_sync=mock.Mock(side_effect=OSError("no bus")),
        )
        with mock.patch.object(main, "Gio", fake_gio):
            self.assertEqual(main._active_local_session_uids(), set())


class HandleAgentConnectionTests(unittest.TestCase):
    def _socketpair(self):
        server, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        return server, client

    def _assert_closed(self, peer):
        try:
            self.assertEqual(peer.recv(16), b"")
        except ConnectionResetError:
            pass

    def test_root_uid_allowed_and_registers_agent(self):
        conn, peer = self._socketpair()
        peer.sendall(b"agent\n")
        with mock.patch.object(main, "_set_agent_connection") as set_agent:
            result = main._handle_agent_connection(
                conn, allowed_uids=set(), uid_getter=lambda _c: 0
            )
        self.assertTrue(result)
        set_agent.assert_called_once_with(conn)

    def test_active_session_uid_allowed(self):
        conn, peer = self._socketpair()
        peer.sendall(b"agent\n")
        with mock.patch.object(main, "_set_agent_connection") as set_agent:
            result = main._handle_agent_connection(
                conn, allowed_uids={1000}, uid_getter=lambda _c: 1000
            )
        self.assertTrue(result)
        set_agent.assert_called_once_with(conn)

    def test_unauthorized_uid_rejected_without_reading(self):
        conn, peer = self._socketpair()
        peer.sendall(b"agent\n")
        with mock.patch.object(main, "_set_agent_connection") as set_agent:
            result = main._handle_agent_connection(
                conn, allowed_uids={1000}, uid_getter=lambda _c: 2000
            )
        self.assertFalse(result)
        set_agent.assert_not_called()
        self._assert_closed(peer)

    def test_peercred_failure_rejected(self):
        conn, peer = self._socketpair()
        peer.sendall(b"agent\n")
        with mock.patch.object(main, "_set_agent_connection") as set_agent:
            result = main._handle_agent_connection(
                conn, allowed_uids={1000}, uid_getter=lambda _c: None
            )
        self.assertFalse(result)
        set_agent.assert_not_called()
        self._assert_closed(peer)

    def test_invalid_messages_closed_and_not_registered(self):
        payloads = [
            b"enable\n",
            b"disable\n",
            b"garbage\n",
            b"agent\njunk",
            b"A" * main.MAX_CLIENT_MESSAGE,
            b"A" * 200 + b"\n",
        ]
        for payload in payloads:
            with self.subTest(payload=payload[:20]):
                server, peer = socket.socketpair(
                    socket.AF_UNIX, socket.SOCK_STREAM
                )
                try:
                    with mock.patch.object(
                        main, "_set_agent_connection"
                    ) as set_agent:
                        # Feed the payload on the peer side; handler runs inline.
                        peer.sendall(payload)
                        result = main._handle_agent_connection(
                            server, allowed_uids={0}, uid_getter=lambda _c: 0
                        )
                    self.assertFalse(result)
                    set_agent.assert_not_called()
                    self._assert_closed(peer)
                finally:
                    peer.close()
                    server.close()

    def test_eof_closes_without_registering(self):
        conn, peer = self._socketpair()
        peer.close()
        with mock.patch.object(main, "_set_agent_connection") as set_agent:
            result = main._handle_agent_connection(
                conn, allowed_uids=set(), uid_getter=lambda _c: 0
            )
        self.assertFalse(result)
        set_agent.assert_not_called()


class InstanceLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock_path = os.path.join(self.tmp.name, "service.lock")

    def test_second_acquire_fails_until_release(self):
        fd1 = main._acquire_instance_lock(self.lock_path)
        self.assertIsNotNone(fd1)
        try:
            self.assertEqual(
                stat.S_IMODE(os.stat(self.lock_path).st_mode), 0o644
            )
            self.assertIsNone(main._acquire_instance_lock(self.lock_path))
        finally:
            os.close(fd1)

        fd2 = main._acquire_instance_lock(self.lock_path)
        self.assertIsNotNone(fd2)
        os.close(fd2)
        self.assertTrue(os.path.exists(self.lock_path))


class ServiceSocketLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.socket_path = os.path.join(self.tmp.name, "service.sock")
        self.servers = []
        original_identity = main._service_socket_identity
        self.addCleanup(
            lambda: setattr(main, "_service_socket_identity", original_identity)
        )

    def tearDown(self):
        for server in self.servers:
            try:
                server.close()
            except OSError:
                pass
        main._cleanup_service_socket(self.socket_path)
        main._service_socket_identity = None

    def _bind(self):
        server = main._bind_service_socket(self.socket_path)
        self.servers.append(server)
        return server

    def test_bind_sets_permissions_and_cleanup_unlinks_own_socket(self):
        self._bind()
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket_path).st_mode))
        self.assertEqual(
            stat.S_IMODE(os.stat(self.socket_path).st_mode), 0o666
        )
        self.assertEqual(
            stat.S_IMODE(os.stat(self.tmp.name).st_mode), 0o755
        )
        self.assertTrue(main._cleanup_service_socket(self.socket_path))
        self.assertFalse(os.path.exists(self.socket_path))

    def test_cleanup_does_not_unlink_replaced_path(self):
        self._bind()
        os.unlink(self.socket_path)
        with open(self.socket_path, "w", encoding="utf-8") as f:
            f.write("new file")
        self.assertFalse(main._cleanup_service_socket(self.socket_path))
        self.assertTrue(os.path.exists(self.socket_path))
        with open(self.socket_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "new file")

    def test_cleanup_without_ownership_is_noop(self):
        main._service_socket_identity = None
        with open(self.socket_path, "w", encoding="utf-8") as f:
            f.write("keep")
        self.assertFalse(main._cleanup_service_socket(self.socket_path))
        self.assertTrue(os.path.exists(self.socket_path))


if __name__ == "__main__":
    unittest.main()


class BackgroundThreadDaemonTests(unittest.TestCase):
    """All long-running threads must be daemons so SIGTERM exit is immediate."""

    def test_netlink_thread_is_daemon(self):
        seen = []

        class FakeNetlink:
            def __init__(self):
                self.action = None

            def run(self):
                seen.append(threading.current_thread().daemon)

        with mock.patch.object(main, "NetlinkSocket", FakeNetlink), \
                mock.patch.object(main.os, "listdir", return_value=[]):
            main.scan_devices()
            deadline = time.time() + 2
            while not seen and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(seen, [True])

    def test_exec_action_thread_is_daemon(self):
        seen = []
        device = main.Device.__new__(main.Device)

        def fake_run(*_args, **_kwargs):
            seen.append(threading.current_thread().daemon)

        with mock.patch.object(main.subprocess, "run", side_effect=fake_run):
            device.do_event_config("exec::true")
            deadline = time.time() + 2
            while not seen and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(seen, [True])
