#!/usr/bin/env python3
"""GNOME Wayland agent for eta-right-click.

Queries window classes through the ETA Right Click GNOME Shell extension and
exposes the display layout via org.gnome.Mutter.DisplayConfig.
"""

import sys

sys.dont_write_bytecode = True

import json
import os
import socket
import time

from gi.repository import Gio, GLib

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.isfile(os.path.join(_SRC_DIR, "layout.py")):
    _DEV_SRC_DIR = os.path.join(_SRC_DIR, "src")
    if os.path.isfile(os.path.join(_DEV_SRC_DIR, "layout.py")):
        _SRC_DIR = _DEV_SRC_DIR
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
import layout

SERVICE_SOCKET = "/run/etap/eta-right-click/service.sock"
EXT_BUS = "org.eta.RightClick"
EXT_PATH = "/org/eta/RightClick/WindowLookup"
EXT_IFACE = "org.eta.RightClick.WindowLookup"
DISPLAY_IFACE = "org.gnome.Mutter.DisplayConfig"
DISPLAY_OBJECT = "/org/gnome/Mutter/DisplayConfig"
RECONNECT_DELAY = 1
MAX_MESSAGE_SIZE = 4096

_DISPLAY_STATE_SIGNATURE = (
    "(ua((ssss)a(siiddada{sv})a{sv})"
    "a(iiduba(ssss)a{sv})a{sv})"
)


def _session_bus():
    return Gio.bus_get_sync(Gio.BusType.SESSION, None)


def lookup_window(fx, fy, timeout_ms=250):
    """Look up the window at normalized desktop coordinates."""
    try:
        try:
            fx = float(fx)
            fy = float(fy)
        except (TypeError, ValueError):
            return None
        if fx != fx or fy != fy:
            return None
        fx = max(0.0, min(1.0, fx))
        fy = max(0.0, min(1.0, fy))

        bus = _session_bus()
        if bus is None:
            return None
        reply = bus.call_sync(
            EXT_BUS,
            EXT_PATH,
            EXT_IFACE,
            "LookupWindowAt",
            GLib.Variant("(dd)", (fx, fy)),
            GLib.VariantType.new("(s)"),
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        )
        payload = reply.unpack()[0]
        if not isinstance(payload, str) or not payload:
            return None
        data = json.loads(payload)
        if not isinstance(data, dict) or not data.get("found"):
            return None

        classes_raw = data.get("classes", [])
        if isinstance(classes_raw, str):
            classes_raw = [classes_raw]
        if not isinstance(classes_raw, (list, tuple)):
            return None
        classes = [
            str(item) for item in classes_raw
            if item is not None and str(item)
        ]
        return {
            "class": classes,
            "x": int(data["x"]),
            "y": int(data["y"]),
            "w": int(data["w"]),
            "h": int(data["h"]),
        }
    except Exception:
        return None


def get_display_layout(timeout_ms=1000):
    """Return the current Mutter display layout in service format."""
    try:
        bus = _session_bus()
        if bus is None:
            return None
        reply = bus.call_sync(
            DISPLAY_IFACE,
            DISPLAY_OBJECT,
            DISPLAY_IFACE,
            "GetCurrentState",
            None,
            GLib.VariantType.new(_DISPLAY_STATE_SIGNATURE),
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        )
        state = reply.unpack()
        monitors = layout.parse_display_state(state)
        return {"name": "display", "monitors": monitors}
    except Exception:
        return None


def _coerce_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def handle_request(request, window_lookup=None, display_layout=None):
    """Dispatch one decoded agent request dict to a response dict or None."""
    if not isinstance(request, dict):
        return None
    if window_lookup is None:
        window_lookup = lookup_window
    if display_layout is None:
        display_layout = get_display_layout

    name = request.get("name")
    if name == "window":
        x = _coerce_int(request.get("x"))
        y = _coerce_int(request.get("y"))
        w = _coerce_int(request.get("w"))
        h = _coerce_int(request.get("h"))
        if x is None or y is None or w is None or h is None:
            return None
        if w <= 0 or h <= 0:
            return None
        fx = max(0.0, min(1.0, x / w))
        fy = max(0.0, min(1.0, y / h))
        try:
            result = window_lookup(fx, fy)
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        try:
            rx = int(result["x"])
            ry = int(result["y"])
            rw = int(result["w"])
            rh = int(result["h"])
        except (KeyError, TypeError, ValueError):
            return None
        classes_raw = result.get("class", [])
        if isinstance(classes_raw, str):
            classes_raw = [classes_raw]
        if not isinstance(classes_raw, (list, tuple)):
            return None
        classes = [
            str(item) for item in classes_raw
            if item is not None and str(item)
        ]
        return {
            "class": classes,
            "x": rx,
            "y": ry,
            "w": rw,
            "h": rh,
        }
    if name == "display":
        try:
            result = display_layout()
        except Exception:
            return None
        if isinstance(result, dict):
            return result
        return None
    return None


def _serve_connection(sock, handler=None):
    """Answer JSON-line requests on a connected agent socket."""
    if handler is None:
        handler = handle_request
    buffer = b""
    while True:
        try:
            data = sock.recv(1024)
        except OSError:
            return
        if not data:
            return
        buffer += data

        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                request = json.loads(line.decode("utf-8", errors="ignore"))
            except (TypeError, ValueError):
                response = None
            else:
                try:
                    response = handler(request)
                except Exception:
                    response = None
            try:
                sock.sendall(
                    (json.dumps(response) + "\n").encode("utf-8")
                )
            except OSError:
                return

        if len(buffer) > MAX_MESSAGE_SIZE:
            return


def serve():
    """Keep the agent connected to the service, reconnecting on failure."""
    while True:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect(SERVICE_SOCKET)
                sock.sendall(b"agent\n")
                _serve_connection(sock)
        except Exception:
            pass
        time.sleep(RECONNECT_DELAY)


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args == ["--probe"]:
        print(json.dumps({
            "window": lookup_window(0.5, 0.5),
            "display": get_display_layout(),
        }))
        return 0
    if not args:
        serve()
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
