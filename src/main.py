#!/usr/bin/env python3
import configparser
import json
import math
import os
import random
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback

from gi.repository import GLib
from evdev import UInput, InputDevice, ecodes as e

from device_select import is_supported_touchscreen
from gesture import CoordinateMapper, GestureConfig, GestureStateMachine
from netlink import NetlinkSocket
from util import asynchronous, send_ev

if "--debug" not in sys.argv:
    def debug_log(*_args, **_kwargs):
        pass
    def print_event(*_args, **_kwargs):
        pass
else:
    from evdev.evtest import print_event
    debug_log = print

TIMEOUT = 500
THRESHOLD = 20

EVENT_HOLD = "right-click"
EVENT_RELEASE = "ignore"
EVENT_TAP = "ignore"
DELAY_MODE = False
EVENT_FILTER = True
IGNORE_CLASSES = []

try:
    config = configparser.ConfigParser()
    config.read("/etc/pardus/eta-right-click.conf")
    TIMEOUT = float(config["main"]["timeout"])
    DELAY_MODE = str(config["main"]["delaymode"]).lower() == "true"
    EVENT_FILTER = str(config["main"]["eventfilter"]).lower() == "true"
    THRESHOLD = float(config["main"]["threshold"])
    EVENT_HOLD = str(config["event"]["hold"])
    EVENT_RELEASE = str(config["event"]["release"])
    EVENT_TAP = str(config["event"]["tap"])
except Exception as err:
    debug_log(err)

IGNORE_CLASSES = []
with open(os.path.join(os.path.dirname(__file__), "ignore-classes.list"), "r") as f:
    IGNORE_CLASSES += f.read().strip().split("\n")


lock = threading.Lock()

service_enabled = True

agent_connections = []
agent_connection_lock = threading.Lock()
agent_query_lock = threading.Lock()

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

def query_agent(x, y, max_x, max_y, timeout=0.25):
    with agent_query_lock:
        with agent_connection_lock:
            connections = list(agent_connections)
        for connection in connections:
            try:
                connection.settimeout(timeout)
                request = json.dumps({
                    "name": "window",
                    "x": x,
                    "y": y,
                    "w": max_x,
                    "h": max_y,
                }) + "\n"
                connection.sendall(request.encode())
                data = b""
                while not data.endswith(b"\n"):
                    chunk = connection.recv(1024)
                    if not chunk:
                        raise ConnectionError("agent disconnected")
                    data += chunk
                    if len(data) > 4096:
                        raise ConnectionError("agent response too large")
                window = json.loads(data.decode("utf-8", errors="ignore").strip())
            except (OSError, ValueError):
                _clear_agent_connection(connection)
                continue
            if window:
                return window
        return None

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

def _socket_server():
    socket_path = "/run/etap/eta-right-click/service.sock"
    socket_dir = os.path.dirname(socket_path)
    for path in (os.path.dirname(socket_dir), socket_dir):
        os.makedirs(path, exist_ok=True)
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass
    if os.path.exists(socket_path):
        os.unlink(socket_path)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(socket_path)
    os.chmod(socket_path, 0o1777)
    server.listen(5)

    def _handler(connection, client_address):
        global service_enabled
        connection.settimeout(5)
        data = b""
        while b'\n' not in data:
            data += connection.recv(4096)
        if data == b"agent\n":
            connection.settimeout(None)
            _set_agent_connection(connection)
            return
        connection.close()

    while True:
        connection, client_address = server.accept()
        threading.Thread(target=_handler, args=(connection, client_address,)).start()


def build_coordinate_mapper(dev, env=None):
    absinfo = {}
    for code in (e.ABS_X, e.ABS_Y, e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y):
        try:
            info = dev.absinfo(code)
        except Exception:
            continue
        if info is not None:
            absinfo[code] = info
    return CoordinateMapper.from_absinfo(absinfo, env=env)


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

        if mapper is None:
            mapper = build_coordinate_mapper(dev)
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
            threading.Thread(target=subprocess.run, args=(["sh", "-c", conf[6:]],)).start()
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
            for btn in (e.BTN_RIGHT, e.BTN_LEFT):
                if btn not in keys:
                    keys.append(btn)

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
                ui.write_event(ev)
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
                if self.ui is not None:
                    self.ui.write_event(_ev)
            if self.ui is not None:
                self.ui.syn()
        self.saved_events = []

    def _listen_direct(self):
        for ev in self.dev.read_loop():
            if EVENT_FILTER and self.ui is not None:
                self.ui.write_event(ev)

    def _listen_gestures(self):
        for ev in self.dev.read_loop():
            if ev.type == e.EV_MSC:
                if EVENT_FILTER and self.ui is not None:
                    self.ui.write_event(ev)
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
    th = threading.Thread(target=nls.run)
    th.start()


def main():
    threading.Thread(target=_socket_server).start()
    GLib.idle_add(scan_devices)
    # glib loopu kapanmayı engeller ve timeout_add çalışmasını sağlar.
    main_loop = GLib.MainLoop()
    main_loop.run()


if __name__ == "__main__":
    main()
