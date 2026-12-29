import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from evdev import ecodes as e

import main
import layout


class Ev:
    __slots__ = ("type", "code", "value")

    def __init__(self, ev_type, code, value):
        self.type = ev_type
        self.code = code
        self.value = value


class FakeAbsInfo:
    def __init__(self, minimum, maximum):
        self.min = minimum
        self.max = maximum


def touchscreen_caps():
    return {
        e.EV_KEY: [e.BTN_TOUCH],
        e.EV_ABS: [
            e.ABS_X,
            e.ABS_Y,
            e.ABS_MT_SLOT,
            e.ABS_MT_POSITION_X,
            e.ABS_MT_POSITION_Y,
            e.ABS_MT_TRACKING_ID,
        ],
    }


def touchpad_caps():
    return {
        e.EV_KEY: [e.BTN_TOOL_FINGER, e.BTN_TOUCH],
        e.EV_ABS: [e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y],
    }


class FakeInputDevice:
    def __init__(self, caps=None, name="Fake Touchscreen"):
        self._caps = touchscreen_caps() if caps is None else caps
        self._caps_absinfo = None
        self._caps_plain = None
        self.name = name
        self.events = []
        self.read_error = None
        self.read_started = False
        self.grabbed = False
        self.grab_calls = 0
        self.ungrab_calls = 0
        self.grab_error = None
        self.cap_error = None
        self.closed = False
        self.capabilities_calls = []
        self._abs_ranges = {
            e.ABS_X: (0, 3839),
            e.ABS_Y: (0, 2159),
            e.ABS_MT_POSITION_X: (0, 3839),
            e.ABS_MT_POSITION_Y: (0, 2159),
        }

    def capabilities(self, absinfo=True):
        self.capabilities_calls.append(absinfo)
        if self.cap_error is not None:
            raise self.cap_error
        if absinfo and self._caps_absinfo is not None:
            return self._caps_absinfo
        if not absinfo and self._caps_plain is not None:
            return self._caps_plain
        return self._caps

    def absinfo(self, code):
        if code in self._abs_ranges:
            lo, hi = self._abs_ranges[code]
            return FakeAbsInfo(lo, hi)
        raise KeyError(code)

    def input_props(self):
        return [1]

    def grab(self):
        self.grab_calls += 1
        if self.grab_error is not None:
            raise self.grab_error
        self.grabbed = True

    def ungrab(self):
        self.ungrab_calls += 1
        self.grabbed = False

    def close(self):
        self.closed = True

    def read_loop(self):
        self.read_started = True
        for ev in self.events:
            yield ev
        if self.read_error is not None:
            raise self.read_error


def make_fake_uinput_class():
    class FakeUInput:
        instances = []
        fail = False

        def __init__(self, events, **kwargs):
            if FakeUInput.fail:
                raise OSError("uinput unavailable")
            self.events = events
            self.kwargs = kwargs
            self.written = []
            self.syns = 0
            self.closed = False
            FakeUInput.instances.append(self)

        def write_event(self, ev):
            self.written.append(ev)

        def syn(self):
            self.syns += 1

        def close(self):
            self.closed = True

    return FakeUInput


class FakeGLib:
    def __init__(self):
        self.idle_calls = []
        self.removed_sources = []
        self.timeouts = []
        self.next_source = 1

    def idle_add(self, func, *args, **kwargs):
        self.idle_calls.append((func, args))
        func(*args)
        return 0

    def source_remove(self, source_id):
        self.removed_sources.append(source_id)
        return True

    def timeout_add(self, timeout_ms, func, *args, **kwargs):
        source_id = self.next_source
        self.next_source += 1
        self.timeouts.append((source_id, timeout_ms, func, args))
        return source_id


class MainImportTests(unittest.TestCase):
    def test_import_does_not_start_threads_or_glib_loop(self):
        code = (
            "import sys, threading; "
            f"sys.path.insert(0, {SRC!r}); "
            "before = threading.active_count(); "
            "import main; "
            "after = threading.active_count(); "
            "assert before == after, (before, after); "
            "assert hasattr(main, 'main'); "
            "assert not hasattr(main, 'main_loop'); "
            "print('ok')"
        )
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            ["/usr/bin/python3", "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_python_sources_compile(self):
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for relpath in (
            "src/main.py",
            "src/gesture.py",
            "src/device_select.py",
            "src/util.py",
            "src/netlink.py",
        ):
            with self.subTest(path=relpath):
                result = subprocess.run(
                    ["/usr/bin/python3", "-c",
                     "import ast, sys; "
                     "ast.parse(open(sys.argv[1], encoding='utf-8').read())",
                     os.path.join(ROOT, relpath)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class DeviceLifecycleTests(unittest.TestCase):
    def setUp(self):
        main.devices.clear()
        self.FakeUInput = make_fake_uinput_class()
        self.glib = FakeGLib()

    def tearDown(self):
        main.devices.clear()

    def test_excluded_or_failed_open_does_not_occupy_device_path(self):
        path = "/dev/input/event88"
        with mock.patch.object(main, "InputDevice", side_effect=OSError("no dev")):
            main.check_device("event88")
        self.assertFalse(main.is_device_active(path))

        excluded = FakeInputDevice(caps=touchpad_caps(), name="Touchpad")
        with mock.patch.object(main, "InputDevice", return_value=excluded):
            main.check_device("event88")
        self.assertFalse(main.is_device_active(path))
        self.assertTrue(excluded.closed)
        self.assertFalse(excluded.grabbed)

        cap_bad = FakeInputDevice()
        cap_bad.cap_error = OSError("cannot read caps")
        with mock.patch.object(main, "InputDevice", return_value=cap_bad):
            main.check_device("event88")
        self.assertFalse(main.is_device_active(path))
        self.assertTrue(cap_bad.closed)

    def test_read_exception_ungrabs_closes_and_removes_path_once(self):
        path = "/dev/input/event89"
        fake = FakeInputDevice()
        fake.read_error = OSError("device removed")
        device = main.Device(fake, fd_path=path)
        exit_handler = mock.Mock()
        device.exit_handler = exit_handler
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(fake.ungrab_calls, 1)
        self.assertFalse(fake.grabbed)
        self.assertTrue(fake.closed)
        self.assertIsNotNone(self.FakeUInput.instances)
        self.assertTrue(self.FakeUInput.instances[-1].closed)
        self.assertIsNone(device.ui)
        self.assertFalse(main.is_device_active(path))
        self.assertTrue(exit_handler.called)
        self.assertEqual(main.devices, set())

        # A second cleanup/exit_handler call is safe and does not re-add.
        main.exit_handler(device)
        self.assertFalse(main.is_device_active(path))

    def test_grab_failure_closes_created_resources_and_removes_path(self):
        path = "/dev/input/event90"
        fake = FakeInputDevice()
        fake.grab_error = OSError("grab failed")
        device = main.Device(fake, fd_path=path)
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertTrue(fake.closed)
        self.assertFalse(main.is_device_active(path))
        self.assertIsNone(device.ui)
        self.assertTrue(self.FakeUInput.instances[-1].closed)
        self.assertEqual(fake.ungrab_calls, 0)

    def test_uinput_failure_cleans_up_and_removes_path(self):
        path = "/dev/input/event91"
        self.FakeUInput.fail = True
        fake = FakeInputDevice()
        device = main.Device(fake, fd_path=path)
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertTrue(fake.closed)
        self.assertFalse(main.is_device_active(path))
        self.assertIsNone(device.ui)
        self.assertEqual(fake.ungrab_calls, 0)

    def test_capabilities_failure_cleans_up_and_removes_path(self):
        path = "/dev/input/event92"
        fake = FakeInputDevice()
        fake.cap_error = OSError("capabilities failed")
        device = main.Device(fake, fd_path=path)
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertTrue(fake.closed)
        self.assertFalse(main.is_device_active(path))
        self.assertEqual(self.FakeUInput.instances, [])
        self.assertIsNone(device.ui)

    def test_same_path_can_be_reconnected_after_cleanup(self):
        path = "/dev/input/event93"
        fake = FakeInputDevice()
        fake.read_error = None  # read_loop ends normally -> cleanup
        device = main.Device(fake, fd_path=path)
        self.assertTrue(main.add_device_path(path))
        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)
        self.assertTrue(fake.closed)
        self.assertFalse(main.is_device_active(path))

        created = []

        class DummyDevice:
            def __init__(self, dev, fd_path=None, **_kwargs):
                self.dev = dev
                self.fd_path = fd_path
                self.exit_handler = None
                self.listened = False
                created.append(self)

            def listen(self):
                self.listened = True

            def cleanup(self):
                main.remove_device_path(self.fd_path)

        fake2 = FakeInputDevice()
        with mock.patch.object(main, "InputDevice", return_value=fake2), \
                mock.patch.object(main, "Device", DummyDevice):
            main.check_device("event93")
        self.assertTrue(main.is_device_active(path))
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].listened)

        # Duplicate add while active is ignored.
        with mock.patch.object(main, "InputDevice", return_value=FakeInputDevice()), \
                mock.patch.object(main, "Device", DummyDevice):
            main.check_device("event93")
        self.assertEqual(len(created), 1)

        # After cleanup the same event number can be adopted again.
        created[0].cleanup()
        self.assertFalse(main.is_device_active(path))
        with mock.patch.object(main, "InputDevice", return_value=FakeInputDevice()), \
                mock.patch.object(main, "Device", DummyDevice):
            main.check_device("event93")
        self.assertEqual(len(created), 2)
        self.assertTrue(main.is_device_active(path))

    def test_check_device_uses_absinfo_false_and_real_caps_start_device(self):
        path = "/dev/input/event97"
        real_abs = [
            (e.ABS_X, FakeAbsInfo(0, 3839)),
            (e.ABS_Y, FakeAbsInfo(0, 2159)),
            (e.ABS_MT_SLOT, FakeAbsInfo(0, 9)),
            (e.ABS_MT_POSITION_X, FakeAbsInfo(0, 3839)),
            (e.ABS_MT_POSITION_Y, FakeAbsInfo(0, 2159)),
            (e.ABS_MT_TRACKING_ID, FakeAbsInfo(-1, 65535)),
        ]
        plain_abs = [code for code, _absinfo in real_abs]
        fake = FakeInputDevice()
        fake._caps_absinfo = {
            e.EV_KEY: [e.BTN_TOUCH],
            e.EV_ABS: real_abs,
        }
        fake._caps_plain = {
            e.EV_KEY: [e.BTN_TOUCH],
            e.EV_ABS: plain_abs,
        }
        fake.read_error = OSError("device removed after start")

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib), \
                mock.patch.object(main, "InputDevice", return_value=fake):
            main.check_device("event97")
            deadline = time.time() + 2
            while time.time() < deadline:
                if fake.closed and not main.is_device_active(path):
                    break
                time.sleep(0.01)

        self.assertIn(False, fake.capabilities_calls)
        self.assertIs(fake.capabilities_calls[0], False)
        self.assertIn(True, fake.capabilities_calls)
        self.assertTrue(fake.closed)
        self.assertFalse(main.is_device_active(path))
        self.assertTrue(self.FakeUInput.instances)
        ui = self.FakeUInput.instances[-1]
        self.assertTrue(ui.closed)
        # reset_handler keeps using capabilities() with AbsInfo retained.
        ev_abs = ui.events[e.EV_ABS]
        self.assertTrue(any(
            isinstance(entry, tuple) and entry[0] == e.ABS_X
            for entry in ev_abs
        ))

    def test_add_device_path_race_does_not_cleanup_existing_active_path(self):
        path = "/dev/input/event96"
        existing_fake = FakeInputDevice()
        existing = main.Device(existing_fake, fd_path=path)
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            existing.reset_handler()
            existing_ui = existing.ui
            self.assertTrue(existing_fake.grabbed)

            opened = FakeInputDevice()
            with mock.patch.object(main, "is_device_active", return_value=False), \
                    mock.patch.object(main, "add_device_path", return_value=False), \
                    mock.patch.object(main, "InputDevice", return_value=opened):
                main.check_device("event96")

            # The newly opened device is closed, but the existing active path
            # and its device/resources are untouched.
            self.assertTrue(opened.closed)
            self.assertTrue(main.is_device_active(path))
            self.assertIn(path, main.devices)
            self.assertFalse(existing_fake.closed)
            self.assertTrue(existing_fake.grabbed)
            self.assertEqual(existing_fake.ungrab_calls, 0)
            self.assertIs(existing.ui, existing_ui)
            self.assertFalse(existing_ui.closed)

            existing.cleanup()
        self.assertFalse(main.is_device_active(path))

    def test_reset_handler_does_not_copy_input_props(self):
        # Copying INPUT_PROP_DIRECT onto the virtual clone makes udev mark it
        # ID_INPUT_TOUCHSCREEN; Mutter then maps it as a real touchscreen and
        # breaks pointer emulation / portrait mapping on GNOME Wayland.
        path = "/dev/input/event98"
        fake = FakeInputDevice()
        device = main.Device(fake, fd_path=path)
        with mock.patch.object(main, "EVENT_FILTER", False), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            device.reset_handler()
            self.assertEqual(len(self.FakeUInput.instances), 1)
            self.assertNotIn(
                "input_props", self.FakeUInput.instances[-1].kwargs
            )
            device.cleanup()
        self.assertTrue(fake.closed)

    def test_reset_handler_clone_ev_key_matches_source_touchscreen(self):
        # The clone must stay a pure touchscreen: injecting BTN_LEFT/BTN_RIGHT
        # makes libinput classify it as "pointer touch" and breaks Mutter
        # pointer emulation / window interactions.
        fake = FakeInputDevice()
        device = main.Device(fake)
        with mock.patch.object(main, "EVENT_FILTER", False), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            device.reset_handler()
            ui = self.FakeUInput.instances[-1]
            self.assertEqual(ui.events[e.EV_KEY], [e.BTN_TOUCH])
            self.assertNotIn(e.BTN_LEFT, ui.events[e.EV_KEY])
            self.assertNotIn(e.BTN_RIGHT, ui.events[e.EV_KEY])
            device.cleanup()

        caps = touchscreen_caps()
        del caps[e.EV_KEY]
        fake_no_keys = FakeInputDevice(caps=caps)
        device_no_keys = main.Device(fake_no_keys)
        with mock.patch.object(main, "EVENT_FILTER", False), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            device_no_keys.reset_handler()
            ui = self.FakeUInput.instances[-1]
            self.assertIn(e.EV_KEY, ui.events)
            self.assertEqual(ui.events[e.EV_KEY], [])
            device_no_keys.cleanup()

    def test_reset_handler_success_and_failure_state(self):
        path = "/dev/input/event94"
        fake = FakeInputDevice()
        device = main.Device(fake, fd_path=path)
        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib):
            device.reset_handler()
            self.assertTrue(fake.grabbed)
            first_ui = device.ui
            self.assertIsNotNone(first_ui)

            self.FakeUInput.fail = True
            with self.assertRaises(OSError):
                device.reset_handler()
            self.assertTrue(first_ui.closed)
            self.assertIsNone(device.ui)
            self.assertFalse(fake.grabbed)
            self.assertEqual(fake.ungrab_calls, 1)

            self.FakeUInput.fail = False
            device.cleanup()
        self.assertTrue(fake.closed)

    def test_reset_failure_during_listen_cleans_up_and_exits_thread(self):
        from types import SimpleNamespace

        path = "/dev/input/event95"
        fake = FakeInputDevice()
        fake.events = [Ev(e.EV_SYN, e.SYN_REPORT, 0)]

        class ReleaseMachine:
            position = (100, 200)

            def feed_event(self, _ev, timestamp=None):
                return SimpleNamespace(
                    frames=[],
                    actions=["release"],
                    start_timer=None,
                    cancel_timer=False,
                    position=(100, 200),
                )

            def on_hold_timeout(self, _generation):
                return SimpleNamespace(
                    frames=[],
                    actions=[],
                    start_timer=None,
                    cancel_timer=False,
                    position=None,
                )

        BaseFakeUInput = self.FakeUInput

        class SecondFailureUInput(BaseFakeUInput):
            created = 0

            def __init__(self, events, **kwargs):
                SecondFailureUInput.created += 1
                if SecondFailureUInput.created >= 2:
                    raise OSError("reset uinput failed")
                super().__init__(events, **kwargs)

        device = main.Device(
            fake,
            fd_path=path,
            state_machine=ReleaseMachine(),
        )
        device._press_time = time.time() - 11
        self.assertTrue(main.add_device_path(path))

        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "UInput", SecondFailureUInput), \
                mock.patch.object(main, "GLib", self.glib):
            thread = device.listen()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertTrue(fake.closed)
        self.assertGreaterEqual(fake.ungrab_calls, 1)
        self.assertFalse(fake.grabbed)
        self.assertFalse(main.is_device_active(path))
        self.assertIsNone(device.ui)
        self.assertEqual(SecondFailureUInput.created, 2)
        self.assertTrue(SecondFailureUInput.instances[0].closed)

    def test_event_filter_false_does_not_grab_forward_but_still_clicks(self):
        fake = FakeInputDevice()
        device = main.Device(fake)
        sent = []

        def fake_send_ev(etype, ecode, evalue):
            sent.append((etype, ecode, evalue))

        press_events = [
            Ev(e.EV_ABS, e.ABS_MT_SLOT, 0),
            Ev(e.EV_ABS, e.ABS_MT_TRACKING_ID, 0),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_X, 1920),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_Y, 1080),
            Ev(e.EV_KEY, e.BTN_TOUCH, 1),
            Ev(e.EV_SYN, e.SYN_REPORT, 0),
        ]
        with mock.patch.object(main, "EVENT_FILTER", False), \
                mock.patch.object(main, "UInput", self.FakeUInput), \
                mock.patch.object(main, "GLib", self.glib), \
                mock.patch.object(main, "send_ev", side_effect=fake_send_ev):
            device.reset_handler()
            self.assertFalse(fake.grabbed)
            self.assertIsNotNone(device.ui)

            with device._state_lock:
                for ev in press_events:
                    output = device.machine.feed_event(ev)
                    device._apply_output_locked(output)
            self.assertEqual(len(self.glib.timeouts), 1)
            source_id, timeout_ms, callback, args = self.glib.timeouts[0]
            self.assertEqual(timeout_ms, int(main.TIMEOUT))
            callback(*args)

            deadline = time.time() + 2
            while time.time() < deadline:
                if any(
                    etype == e.EV_KEY and ecode == e.BTN_RIGHT and value == 1
                    for etype, ecode, value in sent
                ) and any(
                    etype == e.EV_KEY and ecode == e.BTN_RIGHT and value == 0
                    for etype, ecode, value in sent
                ):
                    break
                time.sleep(0.01)
            self.assertTrue(any(
                etype == e.EV_KEY and ecode == e.BTN_RIGHT and value == 1
                for etype, ecode, value in sent
            ))
            self.assertTrue(any(
                etype == e.EV_KEY and ecode == e.BTN_RIGHT and value == 0
                for etype, ecode, value in sent
            ))
            # No touch filtering/forwarding happened.
            self.assertEqual(device.ui.written, [])
            self.assertEqual(device.ui.syns, 0)
            device.cleanup()


class PassthroughTransformTests(unittest.TestCase):
    LANDSCAPE = [{
        "x": 0,
        "y": 0,
        "width": 1152,
        "height": 768,
        "scale": 1.667,
        "transform": 0,
        "primary": True,
        "connectors": ["eDP-1"],
    }]
    ROTATE90 = [{
        "x": 0,
        "y": 0,
        "width": 768,
        "height": 1152,
        "scale": 1.667,
        "transform": 1,
        "primary": True,
        "connectors": ["eDP-1"],
    }]
    ROTATE270 = [{
        "x": 0,
        "y": 0,
        "width": 768,
        "height": 1152,
        "scale": 1.667,
        "transform": 3,
        "primary": True,
        "connectors": ["eDP-1"],
    }]

    def setUp(self):
        self.FakeUInput = make_fake_uinput_class()

    def make_device(self, events=None):
        fake = FakeInputDevice()
        if events is not None:
            fake.events = list(events)
        device = main.Device(fake)
        ui = self.FakeUInput({})
        device.ui = ui
        return device, fake, ui

    def sample_events(self):
        return [
            Ev(e.EV_ABS, e.ABS_X, 123),
            Ev(e.EV_ABS, e.ABS_Y, 456),
            Ev(e.EV_ABS, e.ABS_MT_SLOT, 0),
            Ev(e.EV_ABS, e.ABS_MT_TRACKING_ID, 10),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_X, 500),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_Y, 300),
            Ev(e.EV_ABS, e.ABS_MT_SLOT, 1),
            Ev(e.EV_ABS, e.ABS_MT_TRACKING_ID, 11),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_X, 3000),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_Y, 1500),
            Ev(e.EV_ABS, e.ABS_MT_SLOT, 0),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_X, 520),
            Ev(e.EV_ABS, e.ABS_MT_POSITION_Y, 320),
            Ev(e.EV_KEY, e.BTN_TOUCH, 1),
            Ev(e.EV_SYN, e.SYN_REPORT, 0),
        ]

    def expected_value(self, device, raw_x, raw_y, code, monitors):
        xmin, xmax = device.mapper.x_range
        ymin, ymax = device.mapper.y_range
        u = (raw_x - xmin) / (xmax - xmin)
        v = (raw_y - ymin) / (ymax - ymin)
        u = max(0.0, min(1.0, u))
        v = max(0.0, min(1.0, v))
        connector = getattr(device.mapper, "output_connector", None)
        fx, fy = layout.map_touch_to_desktop_fraction(
            u, v, monitors, connector=connector
        )
        if code in (e.ABS_X, e.ABS_MT_POSITION_X):
            value = int(round(xmin + fx * (xmax - xmin)))
            return max(xmin, min(xmax, value))
        value = int(round(ymin + fy * (ymax - ymin)))
        return max(ymin, min(ymax, value))

    def assert_written(self, device, written, monitors, events):
        self.assertEqual(len(written), len(events))
        raw_xy = [None, None]
        raw_slot = 0
        slots = {}
        for ev, out in zip(events, written):
            if ev.type == e.EV_ABS:
                if ev.code == e.ABS_X:
                    raw_xy[0] = ev.value
                elif ev.code == e.ABS_Y:
                    raw_xy[1] = ev.value
                elif ev.code == e.ABS_MT_SLOT:
                    raw_slot = ev.value
                elif ev.code == e.ABS_MT_POSITION_X:
                    slots.setdefault(raw_slot, [None, None])[0] = ev.value
                elif ev.code == e.ABS_MT_POSITION_Y:
                    slots.setdefault(raw_slot, [None, None])[1] = ev.value
            expected = ev.value
            if (
                monitors
                and ev.type == e.EV_ABS
                and ev.code in (
                    e.ABS_X,
                    e.ABS_Y,
                    e.ABS_MT_POSITION_X,
                    e.ABS_MT_POSITION_Y,
                )
            ):
                if ev.code in (e.ABS_X, e.ABS_Y):
                    raw_x, raw_y = raw_xy
                else:
                    pair = slots.get(raw_slot)
                    raw_x, raw_y = pair if pair is not None else (None, None)
                if raw_x is not None and raw_y is not None:
                    expected = self.expected_value(
                        device, raw_x, raw_y, ev.code, monitors
                    )
            self.assertEqual(
                (out.type, out.code, out.value),
                (ev.type, ev.code, expected),
            )

    def test_passthrough_identity_landscape(self):
        device, _, ui = self.make_device()
        events = self.sample_events()
        with mock.patch.object(
            main, "get_display_layout", return_value=self.LANDSCAPE
        ):
            for ev in events:
                device._write_ui_event(ui, ev)
        self.assert_written(device, ui.written, self.LANDSCAPE, events)
        for ev, out in zip(events, ui.written):
            self.assertEqual(
                (out.type, out.code, out.value),
                (ev.type, ev.code, ev.value),
            )

    def test_passthrough_rotation_transforms_coordinates(self):
        for monitors in (self.ROTATE90, self.ROTATE270):
            with self.subTest(transform=monitors[0]["transform"]):
                device, _, ui = self.make_device()
                events = self.sample_events()
                with mock.patch.object(
                    main, "get_display_layout", return_value=monitors
                ):
                    for ev in events:
                        device._write_ui_event(ui, ev)
                self.assert_written(device, ui.written, monitors, events)
                coordinate_events = [
                    (ev, out)
                    for ev, out in zip(events, ui.written)
                    if ev.type == e.EV_ABS
                    and ev.code in (
                        e.ABS_X,
                        e.ABS_Y,
                        e.ABS_MT_POSITION_X,
                        e.ABS_MT_POSITION_Y,
                    )
                ]
                self.assertTrue(any(
                    out.value != ev.value for ev, out in coordinate_events
                ))

    def test_passthrough_without_layout_or_on_error_writes_original(self):
        cases = [
            ("none", mock.patch.object(
                main, "get_display_layout", return_value=None
            )),
            ("empty", mock.patch.object(
                main, "get_display_layout", return_value=[]
            )),
            ("error", mock.patch.object(
                main, "get_display_layout", side_effect=RuntimeError("no layout")
            )),
        ]
        for name, patcher in cases:
            with self.subTest(case=name):
                device, _, ui = self.make_device()
                events = self.sample_events()
                with patcher:
                    for ev in events:
                        device._write_ui_event(ui, ev)
                self.assert_written(device, ui.written, None, events)
                for ev, out in zip(events, ui.written):
                    self.assertEqual(
                        (out.type, out.code, out.value),
                        (ev.type, ev.code, ev.value),
                    )

    def test_listen_direct_uses_transform_wrapper(self):
        events = self.sample_events()
        device, _, ui = self.make_device(events)
        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(
                    main, "get_display_layout", return_value=self.ROTATE90
                ):
            device._listen_direct()
        self.assert_written(device, ui.written, self.ROTATE90, events)

    def test_replay_frames_locked_uses_transform_wrapper(self):
        from types import SimpleNamespace

        events = self.sample_events()
        device, _, ui = self.make_device()
        frames = [SimpleNamespace(timestamp=None, events=tuple(events))]
        with mock.patch.object(main, "EVENT_FILTER", True), \
                mock.patch.object(main, "DELAY_MODE", False), \
                mock.patch.object(
                    main, "get_display_layout", return_value=self.ROTATE270
                ):
            device._replay_frames_locked(frames)
        self.assertEqual(ui.syns, 1)
        self.assert_written(device, ui.written, self.ROTATE270, events)


if __name__ == "__main__":
    unittest.main()
