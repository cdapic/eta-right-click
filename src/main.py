#!/usr/bin/env python3
import fcntl
import json
import math
import os
import random
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
from types import SimpleNamespace

from gi.repository import Gio, GLib
try:
    from gi.repository import GLibUnix
except (ImportError, ValueError):
    GLibUnix = None
from evdev import UInput, InputDevice, ecodes as e

sys.dont_write_bytecode = True
from config import load_config
from device_select import is_supported_touchscreen
from gesture import CoordinateMapper, GestureConfig, GestureStateMachine
from netlink import NetlinkSocket
from util import asynchronous, send_ev
import layout

if "--debug" not in sys.argv:
    def debug_log(*_args, **_kwargs):
        pass
    def print_event(*_args, **_kwargs):
        pass
else:
    from evdev.evtest import print_event
    debug_log = print

_config = load_config()
TIMEOUT = _config["timeout"]
THRESHOLD = _config["threshold"]
DELAY_MODE = _config["delay_mode"]
EVENT_FILTER = _config["event_filter"]
EVENT_HOLD = _config["hold"]
EVENT_RELEASE = _config["release"]
EVENT_TAP = _config["tap"]

IGNORE_CLASSES = []
try:
    with open(
        os.path.join(os.path.dirname(__file__), "ignore-classes.list"), "r"
    ) as f:
        IGNORE_CLASSES = [line.strip() for line in f.read().splitlines() if line.strip()]
except OSError as err:
    debug_log(err)


lock = threading.Lock()

SERVICE_SOCKET_PATH = "/run/etap/eta-right-click/service.sock"
SERVICE_LOCK_PATH = "/run/etap/eta-right-click/service.lock"
MAX_CLIENT_MESSAGE = 64
CLIENT_MESSAGE_TIMEOUT = 5

_service_instance_lock_fd = None
_service_socket_identity = None

agent_connections = []
agent_connection_lock = threading.Lock()
agent_query_lock = threading.Lock()

_display_monitors = None
_display_lock = threading.Lock()
_display_connector = os.environ.get("ETA_OUTPUT") or None

devices = set()
devices_lock = threading.Lock()
discovery_lock = threading.Lock()


def is_device_active(fd_path):
    if not fd_path:
        return False
    with devices_lock:
        return fd_path in devices


def add_device_path(fd_path):
    if not fd_path:
        return False
    with devices_lock:
        if fd_path in devices:
            return False
        devices.add(fd_path)
        return True


def remove_device_path(fd_path):
    if not fd_path:
        return False
    with devices_lock:
        if fd_path in devices:
            devices.remove(fd_path)
            return True
        return False


def _set_agent_connection(connection):
    with agent_connection_lock:
        agent_connections.append(connection)

def _clear_agent_connection(connection):
    with agent_connection_lock:
        if connection in agent_connections:
            agent_connections.remove(connection)
    try:
        connection.close()
    except OSError:
        pass

def _agent_request(payload, timeout=0.25, accept=None):
    with agent_query_lock:
        with agent_connection_lock:
            connections = list(agent_connections)
        for connection in connections:
            try:
                connection.settimeout(timeout)
                request = json.dumps(payload) + "\n"
                connection.sendall(request.encode())
                data = b""
                while not data.endswith(b"\n"):
                    chunk = connection.recv(1024)
                    if not chunk:
                        raise ConnectionError("agent disconnected")
                    data += chunk
                    if len(data) > 4096:
                        raise ConnectionError("agent response too large")
                reply = json.loads(data.decode("utf-8", errors="ignore").strip())
            except (OSError, ValueError):
                _clear_agent_connection(connection)
                continue
            if accept is None:
                if reply:
                    return reply
                continue
            try:
                result = accept(reply)
            except Exception:
                result = None
            if result is not None:
                return result
        return None


def query_agent(x, y, max_x, max_y, timeout=0.25):
    return _agent_request({
        "name": "window",
        "x": x,
        "y": y,
        "w": max_x,
        "h": max_y,
    }, timeout=timeout)


def _parse_display_reply(data):
    if not isinstance(data, dict):
        return None
    if data.get("name") != "display":
        return None
    return layout.validate_monitor_list(data)


def query_display_layout(timeout=0.5):
    return _agent_request(
        {"name": "display"},
        timeout=timeout,
        accept=_parse_display_reply,
    )


def refresh_display_layout():
    global _display_monitors
    monitors = query_display_layout()
    if monitors is None:
        return False
    with _display_lock:
        _display_monitors = monitors
    return True


def get_display_layout():
    with _display_lock:
        if _display_monitors is None:
            return None
        return [
            dict(monitor, connectors=list(monitor.get("connectors", [])))
            for monitor in _display_monitors
            if isinstance(monitor, dict)
        ]


def _display_layout_loop():
    while True:
        time.sleep(2.0)
        try:
            with agent_connection_lock:
                has_agents = bool(agent_connections)
            if has_agents:
                refresh_display_layout()
        except Exception:
            continue

def is_ignored_window(dev, x=None, y=None, max_x=None, max_y=None):
    if x is None or y is None:
        x, y = dev.pos[0], dev.pos[1]
    if max_x is None:
        max_x = dev.abs_max[0]
    if max_y is None:
        max_y = dev.abs_max[1]

    window = query_agent(int(x), int(y), int(max_x), int(max_y))
    debug_log("window", window)
    if not isinstance(window, dict):
        return False
    wm_class = window.get("class") or []
    if isinstance(wm_class, str):
        wm_class = wm_class.split("|")
    classes = [str(item).strip().lower() for item in wm_class if item]
    return any(item in IGNORE_CLASSES for item in classes)

def _peer_uid(connection):
    try:
        credentials = connection.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, 12
        )
        _pid, uid, _gid = struct.unpack("3i", credentials)
        return uid
    except (OSError, AttributeError, struct.error):
        return None


def _active_local_session_uids():
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        reply = bus.call_sync(
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            "ListSessions",
            None,
            GLib.VariantType.new("(a(susso))"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        sessions = reply.unpack()[0]
        uids = set()
        for session in sessions:
            _session_id, uid, _user, seat, _path = session[:5]
            if seat:
                uids.add(int(uid))
        return uids
    except Exception:
        return set()


def _close_connection(connection):
    try:
        connection.close()
    except OSError:
        pass


def _handle_agent_connection(connection, allowed_uids=None, uid_getter=None):
    uid = (uid_getter or _peer_uid)(connection)
    if uid is None:
        _close_connection(connection)
        return False
    if uid != 0:
        if allowed_uids is None:
            allowed_uids = _active_local_session_uids()
        if uid not in allowed_uids:
            _close_connection(connection)
            return False

    try:
        connection.settimeout(CLIENT_MESSAGE_TIMEOUT)
        data = b""
        while b"\n" not in data:
            if len(data) >= MAX_CLIENT_MESSAGE:
                _close_connection(connection)
                return False
            chunk = connection.recv(MAX_CLIENT_MESSAGE - len(data))
            if not chunk:
                _close_connection(connection)
                return False
            data += chunk
    except (OSError, ValueError):
        _close_connection(connection)
        return False

    if data != b"agent\n":
        _close_connection(connection)
        return False

    connection.settimeout(None)
    _set_agent_connection(connection)
    return True


def _ensure_socket_dir(socket_path):
    socket_dir = os.path.dirname(socket_path)
    if not socket_dir:
        return
    parent = os.path.dirname(socket_dir)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
        try:
            os.chmod(parent, 0o755)
        except OSError:
            pass
    os.makedirs(socket_dir, exist_ok=True)
    try:
        os.chmod(socket_dir, 0o755)
    except OSError:
        pass


def _acquire_instance_lock(lock_path):
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as err:
        debug_log(f"Failed to open instance lock {lock_path}: {err}")
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.fchmod(fd, 0o644)
    except OSError:
        os.close(fd)
        return None
    return fd


def _bind_service_socket(socket_path=None):
    global _service_socket_identity
    if socket_path is None:
        socket_path = SERVICE_SOCKET_PATH
    _ensure_socket_dir(socket_path)
    if os.path.exists(socket_path):
        os.unlink(socket_path)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(socket_path)
        stat_result = os.stat(socket_path)
        _service_socket_identity = (stat_result.st_dev, stat_result.st_ino)
        os.chmod(socket_path, 0o666)
        server.listen(5)
    except OSError:
        _close_connection(server)
        _cleanup_service_socket(socket_path)
        raise
    return server


def _cleanup_service_socket(socket_path=None):
    global _service_socket_identity
    if socket_path is None:
        socket_path = SERVICE_SOCKET_PATH
    identity = _service_socket_identity
    if identity is None:
        return False
    _service_socket_identity = None
    try:
        stat_result = os.stat(socket_path)
    except OSError:
        return False
    if (stat_result.st_dev, stat_result.st_ino) != identity:
        return False
    try:
        os.unlink(socket_path)
        return True
    except OSError:
        return False


def _start_service_socket():
    global _service_instance_lock_fd
    _ensure_socket_dir(SERVICE_SOCKET_PATH)
    lock_fd = _acquire_instance_lock(SERVICE_LOCK_PATH)
    if lock_fd is None:
        return None
    _service_instance_lock_fd = lock_fd
    try:
        return _bind_service_socket(SERVICE_SOCKET_PATH)
    except OSError:
        if _service_instance_lock_fd == lock_fd:
            _service_instance_lock_fd = None
        try:
            os.close(lock_fd)
        except OSError:
            pass
        raise


def _service_accept_loop(server):
    try:
        while True:
            connection, _client_address = server.accept()
            threading.Thread(
                target=_handle_agent_connection,
                args=(connection,),
                daemon=True,
            ).start()
    finally:
        _close_connection(server)
        _cleanup_service_socket()


def _socket_server():
    try:
        server = _start_service_socket()
    except OSError as err:
        print(f"eta-right-click: failed to start service socket: {err}", flush=True)
        return False
    if server is None:
        print("eta-right-click: service already running", flush=True)
        return False
    _service_accept_loop(server)
    return True


def build_coordinate_mapper(dev, env=None, layout_provider=None):
    absinfo = {}
    for code in (e.ABS_X, e.ABS_Y, e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y):
        try:
            info = dev.absinfo(code)
        except Exception:
            continue
        if info is not None:
            absinfo[code] = info
    if env is None:
        env = os.environ
        output_connector = _display_connector
    else:
        output_connector = env.get("ETA_OUTPUT") or None
    return CoordinateMapper.from_absinfo(
        absinfo,
        env=env,
        layout_provider=layout_provider,
        output_connector=output_connector,
    )


class Device:

    def __init__(self, dev, fd_path=None, mapper=None, state_machine=None, ignore_window=None):
        self.dev = dev
        self.ui = None
        self.fd_path = fd_path
        self.pos_begin = [-1, -1]
        self.pos = [-1, -1]
        self.cur_event = []
        self.saved_events = []
        self.exit_handler = None
        self.lock = False
        self.num_of_touch = 0
        self.ev_time = time.time()
        self.event_id = 0

        self._grabbed = False
        self._closed = False
        self._exit_scheduled = False
        self._state_lock = threading.RLock()
        self._cleanup_lock = threading.Lock()
        self._timeout_source_id = None
        self._press_time = None
        self._raw_xy = [None, None]
        self._raw_slot = 0
        self._slot_xy = {}

        if mapper is None:
            mapper = build_coordinate_mapper(
                dev, layout_provider=get_display_layout
            )
        self.mapper = mapper
        self.abs_max = [self.mapper.x_range[1], self.mapper.y_range[1]]

        if state_machine is None:
            state_machine = GestureStateMachine(
                self.mapper,
                GestureConfig(threshold=float(THRESHOLD), tap=EVENT_TAP),
                ignore_window=ignore_window or self._query_ignored_window,
            )
        self.machine = state_machine

    def _query_ignored_window(self, raw_x, raw_y):
        mapped = self.mapper.map_point((raw_x, raw_y))
        if mapped is not None:
            return is_ignored_window(
                self,
                x=mapped[0],
                y=mapped[1],
                max_x=self.mapper.width,
                max_y=self.mapper.height,
            )
        xmin, xmax = self.mapper.x_range
        ymin, ymax = self.mapper.y_range
        if xmax > xmin:
            x = raw_x - xmin
            max_x = xmax - xmin
        else:
            x = raw_x
            max_x = xmax
        if ymax > ymin:
            y = raw_y - ymin
            max_y = ymax - ymin
        else:
            y = raw_y
            max_y = ymax
        if max_x <= 0:
            max_x = 1
        if max_y <= 0:
            max_y = 1
        return is_ignored_window(self, x=x, y=y, max_x=max_x, max_y=max_y)

    def do_event_config(self, conf):
        debug_log(conf)
        if conf == "ignore":
            return True
        if conf == "right-click":
            self.do_click(e.BTN_RIGHT)
        elif conf == "left-click":
            self.do_click(e.BTN_LEFT)
        elif conf.startswith("exec::"):
            threading.Thread(
                target=subprocess.run, args=(["sh", "-c", conf[6:]],), daemon=True
            ).start()
        return False

    def _ungrab_locked(self):
        if not self._grabbed:
            return
        try:
            self.dev.ungrab()
        except Exception as err:
            debug_log(f"Device ungrab failed: {err}")
        finally:
            self._grabbed = False

    def _close_ui_locked(self):
        ui = self.ui
        self.ui = None
        if ui is None:
            return
        try:
            ui.close()
        except Exception as err:
            debug_log(f"Failed to close UInput: {err}")

    def reset_handler(self):
        with self._state_lock:
            if self._closed:
                return
            cap = self.dev.capabilities()
            cap = {
                key: list(value) if isinstance(value, (list, tuple)) else value
                for key, value in cap.items()
            }
            cap.pop(e.EV_SYN, None)
            cap.pop(0, None)
            keys = cap.get(e.EV_KEY)
            if keys is None:
                keys = []
                cap[e.EV_KEY] = keys

            old_ui = self.ui
            self._ungrab_locked()
            if old_ui is not None:
                self.ui = None
                try:
                    old_ui.close()
                except Exception as err:
                    debug_log(f"Failed to close UInput: {err}")

            new_ui = UInput(
                cap,
                name=f"Amogus device ({self.dev.name})",
                phys="",
                vendor=0x31,
                product=0x31,
            )
            self.ui = new_ui
            if EVENT_FILTER:
                self.dev.grab()
                self._grabbed = True

    def cleanup(self):
        with self._cleanup_lock:
            with self._state_lock:
                already_closed = self._closed
                if not already_closed:
                    self._closed = True
                    self._cancel_hold_timer_locked()
                    self._ungrab_locked()
                    self._close_ui_locked()
            if not already_closed:
                try:
                    self.dev.close()
                except Exception as err:
                    debug_log(f"Failed to close input device: {err}")
        removed = remove_device_path(self.fd_path)
        if removed:
            debug_log(f"Device removed {self.fd_path}")

    def _cleanup_and_notify(self):
        self.cleanup()
        with self._state_lock:
            if self._exit_scheduled:
                return
            self._exit_scheduled = True
            handler = self.exit_handler
        if handler is None:
            return
        try:
            GLib.idle_add(_invoke_exit_handler, handler, self)
        except Exception:
            _invoke_exit_handler(handler, self)

    def _cancel_hold_timer_locked(self):
        source_id = self._timeout_source_id
        self._timeout_source_id = None
        if source_id is None:
            return
        try:
            GLib.source_remove(source_id)
        except Exception:
            pass

    def _schedule_hold_timer_locked(self, generation):
        self._cancel_hold_timer_locked()
        self._press_time = time.time()
        try:
            timeout_ms = int(TIMEOUT)
            if timeout_ms < 0:
                timeout_ms = 0
            self._timeout_source_id = GLib.timeout_add(
                timeout_ms, self._on_hold_timeout, generation
            )
        except Exception as err:
            debug_log(f"Failed to schedule hold timer: {err}")

    def _on_hold_timeout(self, generation):
        try:
            with self._state_lock:
                self._timeout_source_id = None
                if self._closed:
                    return False
                output = self.machine.on_hold_timeout(generation)
                self._apply_output_locked(output)
        except Exception:
            debug_log(f"Hold timeout failed {traceback.format_exc()}")
        return False

    @asynchronous
    def do_click(self, btn):
        if self.pos[0] < 0 or self.pos[1] < 0:
            return
        mapped = self.mapper.map_point(self.pos)
        if mapped is None:
            return
        x, y = mapped
        delay = random.random()*0.02 + 0.02
        send_ev(e.EV_ABS, e.ABS_X, x)
        send_ev(e.EV_ABS, e.ABS_Y, y)
        send_ev(0, 0, 0)

        send_ev(e.EV_KEY, btn, 1)
        send_ev(0, 0, 0)
        time.sleep(delay)
        send_ev(e.EV_KEY, btn, 0)
        send_ev(0, 0, 0)

    def _note_raw_event(self, ev):
        with self._state_lock:
            if ev.type != e.EV_ABS:
                return
            code = ev.code
            if code == e.ABS_X:
                self._raw_xy[0] = ev.value
            elif code == e.ABS_Y:
                self._raw_xy[1] = ev.value
            elif code == e.ABS_MT_SLOT:
                self._raw_slot = ev.value
            elif code == e.ABS_MT_POSITION_X:
                slot_xy = self._slot_xy.get(self._raw_slot)
                if slot_xy is None:
                    slot_xy = [None, None]
                    self._slot_xy[self._raw_slot] = slot_xy
                slot_xy[0] = ev.value
            elif code == e.ABS_MT_POSITION_Y:
                slot_xy = self._slot_xy.get(self._raw_slot)
                if slot_xy is None:
                    slot_xy = [None, None]
                    self._slot_xy[self._raw_slot] = slot_xy
                slot_xy[1] = ev.value

    def _transform_passthrough_event(self, ev):
        if ev.type != e.EV_ABS:
            return ev
        code = ev.code
        if code not in (
            e.ABS_X,
            e.ABS_Y,
            e.ABS_MT_POSITION_X,
            e.ABS_MT_POSITION_Y,
        ):
            return ev
        monitors = get_display_layout()
        if not monitors:
            return ev
        if code in (e.ABS_X, e.ABS_Y):
            raw_x, raw_y = self._raw_xy
        else:
            slot_xy = self._slot_xy.get(self._raw_slot)
            if slot_xy is None:
                return ev
            raw_x, raw_y = slot_xy
        if raw_x is None or raw_y is None:
            return ev
        xmin, xmax = self.mapper.x_range
        ymin, ymax = self.mapper.y_range
        if xmax <= xmin or ymax <= ymin:
            return ev
        u = (float(raw_x) - xmin) / (xmax - xmin)
        v = (float(raw_y) - ymin) / (ymax - ymin)
        u = max(0.0, min(1.0, u))
        v = max(0.0, min(1.0, v))
        connector = getattr(self.mapper, "output_connector", None)
        fx, fy = layout.map_touch_to_desktop_fraction(
            u, v, monitors, connector=connector
        )
        if code in (e.ABS_X, e.ABS_MT_POSITION_X):
            value = int(round(xmin + fx * (xmax - xmin)))
            value = max(xmin, min(xmax, value))
        else:
            value = int(round(ymin + fy * (ymax - ymin)))
            value = max(ymin, min(ymax, value))
        return SimpleNamespace(type=ev.type, code=ev.code, value=value)

    def _write_ui_event(self, ui, ev):
        with self._state_lock:
            self._note_raw_event(ev)
            try:
                out = self._transform_passthrough_event(ev)
            except Exception as err:
                debug_log(f"Touch transform failed: {err}")
                out = ev
            ui.write_event(out)

    def _replay_frames_locked(self, frames):
        if not EVENT_FILTER:
            return
        ui = self.ui
        if ui is None:
            return
        last_ts = None
        for frame in frames:
            if DELAY_MODE and frame.timestamp is not None:
                if last_ts is not None:
                    delay = frame.timestamp - last_ts
                    if delay > 0:
                        time.sleep(delay)
                last_ts = frame.timestamp
            for ev in frame.events:
                self._write_ui_event(ui, ev)
            ui.syn()

    def _handle_action_locked(self, action):
        if action == "hold":
            self.lock = True
            debug_log('event::hold')
            self.do_event_config(EVENT_HOLD)
        elif action == "release":
            self.lock = False
            debug_log('event::release')
            held_for = None
            if self._press_time is not None:
                held_for = time.time() - self._press_time
            self.do_event_config(EVENT_RELEASE)
            if held_for is not None and held_for > 10:
                debug_log("reset")
                self.reset_handler()
        elif action == "tap":
            debug_log("event::tap")
            self.do_event_config(EVENT_TAP)

    def _apply_output_locked(self, output):
        if output.cancel_timer:
            self._cancel_hold_timer_locked()
        if output.frames:
            self._replay_frames_locked(output.frames)
        if output.start_timer is not None:
            self._schedule_hold_timer_locked(output.start_timer)
        position = output.position if output.position is not None else self.machine.position
        if position is not None:
            self.pos = [int(position[0]), int(position[1])]
        for action in output.actions:
            self._handle_action_locked(action)

    def release_click_handler(self):
        debug_log('event::release')
        self.do_event_config(EVENT_RELEASE)

    def right_click_handler(self, eid):
        if self.event_id != eid:
            return
        self.lock = True
        debug_log('event::hold')
        self.do_event_config(EVENT_HOLD)

    def tap_handler(self):
        debug_log("event::tap")
        if self.do_event_config(EVENT_TAP):
            self.do_event("tap")

    def do_event(self, name=''):
        # Kept for compatibility with older callers; frames are now replayed
        # directly by the gesture state machine output.
        if not EVENT_FILTER:
            return
        t = 0
        for _evs, _time in self.saved_events:
            if DELAY_MODE:
                if t > 0:
                    time.sleep(_time - t)
                t = _time
            for _ev in _evs:
                self._note_raw_event(_ev)
                if self.ui is not None:
                    self._write_ui_event(self.ui, _ev)
            if self.ui is not None:
                self.ui.syn()
        self.saved_events = []

    def _listen_direct(self):
        for ev in self.dev.read_loop():
            self._note_raw_event(ev)
            if EVENT_FILTER and self.ui is not None:
                self._write_ui_event(self.ui, ev)

    def _listen_gestures(self):
        for ev in self.dev.read_loop():
            self._note_raw_event(ev)
            if ev.type == e.EV_MSC:
                if EVENT_FILTER and self.ui is not None:
                    self._write_ui_event(self.ui, ev)
                continue
            with self._state_lock:
                if self._closed:
                    break
                output = self.machine.feed_event(ev, timestamp=time.time())
                self._apply_output_locked(output)

    @asynchronous
    def listen(self):
        try:
            self.reset_handler()
            if EVENT_HOLD == "ignore" and EVENT_RELEASE == "ignore" and EVENT_TAP == "ignore":
                self._listen_direct()
            else:
                self._listen_gestures()
        except Exception:
            debug_log(f"Device event read failed {traceback.format_exc()}")
        finally:
            self._cleanup_and_notify()


def _invoke_exit_handler(handler, dev):
    try:
        handler(dev)
    except Exception as err:
        debug_log(f"Exit handler failed: {err}")
    return False


def exit_handler(dev):
    dev.cleanup()


def check_device(name):
    if not name.startswith("event"):
        return
    fd = "/dev/input/" + name
    with discovery_lock:
        if is_device_active(fd):
            return
        debug_log("Available:", name)
        try:
            dev = InputDevice(fd)
        except Exception as err:
            debug_log(f"Failed to open {fd}: {err}")
            return
        try:
            cap = dev.capabilities(absinfo=False)
            dev_name = dev.name
        except Exception as err:
            debug_log(f"Failed to read capabilities for {fd}: {err}")
            try:
                dev.close()
            except Exception:
                pass
            return
        if not is_supported_touchscreen(cap, dev_name):
            try:
                dev.close()
            except Exception:
                pass
            return
        debug_log("Track:", name, dev_name)
        try:
            d = Device(dev, fd_path=fd)
            d.exit_handler = exit_handler
        except Exception as err:
            debug_log(f"Failed to create device for {fd}: {err}")
            try:
                dev.close()
            except Exception:
                pass
            return
        if not add_device_path(fd):
            # Another thread already owns this path (e.g. eventN reuse race).
            # Only close the device we just opened; never call cleanup() here,
            # because that would remove the already-active path from devices.
            try:
                dev.close()
            except Exception as err:
                debug_log(f"Failed to close duplicate device {fd}: {err}")
            return
        try:
            d.listen()
        except Exception as err:
            debug_log(f"Failed to start device thread for {fd}: {err}")
            d._cleanup_and_notify()

def nls_action(event):
    if "ACTION" in event:
        if event["ACTION"] != "add":
            return
    if "DEVNAME" not in event:
        return
    if not event["DEVNAME"].startswith("/dev/input/"):
        return

    check_device(event["DEVNAME"].split("/")[-1])
    debug_log("====")
    debug_log(event)

def scan_devices():
    # Device listesi oluşturmak için dizini taradık
    for f in os.listdir("/dev/input"):
        check_device(f)
    nls = NetlinkSocket()
    nls.action = nls_action
    th = threading.Thread(target=nls.run, daemon=True)
    th.start()


def main():
    try:
        server = _start_service_socket()
    except OSError as err:
        print(f"eta-right-click: failed to start service socket: {err}", flush=True)
        return 1
    if server is None:
        print("eta-right-click: service already running", flush=True)
        return 0
    threading.Thread(
        target=_service_accept_loop, args=(server,), daemon=True
    ).start()
    threading.Thread(target=_display_layout_loop, daemon=True).start()
    GLib.idle_add(scan_devices)
    # glib loopu kapanmayı engeller ve timeout_add çalışmasını sağlar.
    main_loop = GLib.MainLoop()

    def _quit(*_args):
        main_loop.quit()
        return False

    signal_add = (
        GLibUnix.signal_add if GLibUnix is not None else GLib.unix_signal_add
    )
    signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _quit)
    signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _quit)
    try:
        main_loop.run()
    finally:
        _cleanup_service_socket()
    return 0


if __name__ == "__main__":
    main()
