"""Pure layout / rotation helpers shared by the service and Wayland agent.

This module has no GLib/Gio or other runtime dependencies.

Display protocol
----------------
An agent answers a request line ``{"name":"display"}`` with one JSON line of
the form::

    {"name":"display","monitors":[
        {"x":0,"y":0,"width":1152,"height":768,"scale":1.6667,
         "transform":0,"primary":true,"connectors":["eDP-1"],
         "builtin":true},
        ...
    ]}

Coordinates in ``monitors`` are logical desktop coordinates (which may be
negative for a monitor left of the primary one).  ``transform`` uses the
Meta.MonitorTransform enum (0..7: 0=normal, 1=90, 2=180, 3=270, 4..7 are the
flipped variants).  The touch panel's normalized coordinates ``(u, v)`` are
mapped through the touch monitor's transform into its logical rectangle and
then normalized against the bounding box of all logical monitors.
"""

from __future__ import annotations

__all__ = [
    "transform_normalized_point",
    "parse_display_state",
    "validate_monitor_list",
    "layout_bounds",
    "select_monitor",
    "map_touch_to_desktop_fraction",
    "map_touch_to_abs",
]

_MISSING = object()


def _clamp01(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    if result != result:  # NaN
        return 0.0
    if result <= 0.0:
        return 0.0
    if result >= 1.0:
        return 1.0
    return result


def _coerce_transform(value):
    """Normalize a transform value to 0..7, defaulting to 0 when invalid."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, float):
        if not value.is_integer():
            return 0
        value = int(value)
    try:
        result = int(value)
    except (TypeError, ValueError):
        return 0
    if 0 <= result <= 7:
        return result
    return 0


def _strict_transform(transform):
    if isinstance(transform, bool) or not isinstance(transform, int):
        return 0
    if 0 <= transform <= 7:
        return transform
    return 0


def transform_normalized_point(u, v, transform):
    """Map panel-normalized ``(u, v)`` through a Meta.MonitorTransform.

    Values are clamped to [0, 1].  For transforms >= 4 the point is
    horizontally flipped first, then rotated clockwise by ``transform & 3``.
    Non-integer or out-of-range transforms are treated as 0.
    """
    u = _clamp01(u)
    v = _clamp01(v)
    t = _strict_transform(transform)
    if t >= 4:
        u = 1.0 - u
    quadrant = t & 3
    if quadrant == 0:
        return u, v
    if quadrant == 1:
        return v, 1.0 - u
    if quadrant == 2:
        return 1.0 - u, 1.0 - v
    return 1.0 - v, u


def _prop_get(props, key, default=None):
    if isinstance(props, dict):
        value = props.get(key, _MISSING)
        if value is not _MISSING:
            return value
    return default


def _connector_from_key(key):
    if isinstance(key, str):
        return key
    if isinstance(key, (list, tuple)):
        if key and isinstance(key[0], str):
            return key[0]
        return ""
    if isinstance(key, dict):
        value = key.get("connector")
        if isinstance(value, str):
            return value
    return ""


def _hashable_key(key):
    if isinstance(key, (list, tuple)):
        try:
            return tuple(key)
        except Exception:
            return None
    try:
        hash(key)
    except TypeError:
        return None
    return key


def parse_display_state(state):
    """Convert a Gio-unpacked GetCurrentState reply into monitor dicts.

    ``state`` is ``(serial, monitors, logical_monitors, properties)`` as
    returned by ``org.gnome.Mutter.DisplayConfig.GetCurrentState``.  Entries
    without a current mode or with malformed fields are skipped.  This
    function never raises; on malformed input it returns ``[]``.
    """
    try:
        if not isinstance(state, (tuple, list)) or len(state) < 3:
            return []
        monitors_raw = state[1]
        logical_raw = state[2]
        if not isinstance(logical_raw, (list, tuple)):
            return []
        if not isinstance(monitors_raw, (list, tuple)):
            monitors_raw = []

        monitor_entries = []
        for entry in monitors_raw:
            try:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                    continue
                key = entry[0]
                modes = entry[1]
                props = entry[2] if len(entry) > 2 else {}
                connector = _connector_from_key(key)
                hashable = _hashable_key(key)
                width = None
                height = None
                if isinstance(modes, (list, tuple)):
                    for mode in modes:
                        try:
                            if not isinstance(mode, (list, tuple)) or len(mode) < 3:
                                continue
                            mode_props = mode[6] if len(mode) > 6 else {}
                            if not _prop_get(mode_props, "is-current", False):
                                continue
                            mode_width = int(mode[1])
                            mode_height = int(mode[2])
                            if mode_width <= 0 or mode_height <= 0:
                                continue
                            width = mode_width
                            height = mode_height
                            break
                        except Exception:
                            continue
                monitor_entries.append({
                    "key": hashable,
                    "connector": connector,
                    "width": width,
                    "height": height,
                    "builtin": bool(_prop_get(props, "is-builtin", False)),
                })
            except Exception:
                continue

        by_key = {}
        for info in monitor_entries:
            if info["key"] is None:
                continue
            try:
                by_key[info["key"]] = info
            except TypeError:
                continue

        result = []
        for logical in logical_raw:
            try:
                if not isinstance(logical, (list, tuple)) or len(logical) < 6:
                    continue
                x = int(logical[0])
                y = int(logical[1])
                scale = float(logical[2])
                if not (scale > 0.0):
                    continue
                transform = _coerce_transform(logical[3])
                primary = bool(logical[4])
                monitor_keys = logical[5]
                if not isinstance(monitor_keys, (list, tuple)):
                    continue

                matched = []
                connectors = []
                for monitor_key in monitor_keys:
                    lookup_key = _hashable_key(monitor_key)
                    info = None
                    if lookup_key is not None:
                        try:
                            info = by_key.get(lookup_key)
                        except TypeError:
                            info = None
                    if info is None:
                        connector_try = _connector_from_key(monitor_key)
                        if connector_try:
                            for candidate in monitor_entries:
                                if candidate["connector"] == connector_try:
                                    info = candidate
                                    break
                    if info is None:
                        connector_try = _connector_from_key(monitor_key)
                        if connector_try and connector_try not in connectors:
                            connectors.append(connector_try)
                        continue
                    matched.append(info)
                    if info["connector"] and info["connector"] not in connectors:
                        connectors.append(info["connector"])

                if not matched:
                    continue
                chosen = None
                for info in matched:
                    if info["width"] is not None and info["height"] is not None:
                        chosen = info
                        break
                if chosen is None:
                    continue
                if not connectors:
                    if chosen["connector"]:
                        connectors = [chosen["connector"]]
                    else:
                        continue

                width = int(round(chosen["width"] / scale))
                height = int(round(chosen["height"] / scale))
                if transform in (1, 3, 5, 7):
                    width, height = height, width
                if width <= 0 or height <= 0:
                    continue

                result.append({
                    "x": x,
                    "y": y,
                    "width": width,
                    "height": height,
                    "scale": scale,
                    "transform": transform,
                    "primary": primary,
                    "connector": connectors[0],
                    "connectors": connectors,
                    "builtin": bool(any(info["builtin"] for info in matched)),
                })
            except Exception:
                continue
        return result
    except Exception:
        return []


def validate_monitor_list(data):
    """Validate/normalize a monitor list or ``{"monitors": [...]}`` payload."""
    try:
        if isinstance(data, dict):
            raw = data.get("monitors")
        elif isinstance(data, (list, tuple)):
            raw = data
        else:
            return []
        if not isinstance(raw, (list, tuple)):
            return []

        result = []
        for entry in raw:
            try:
                if not isinstance(entry, dict):
                    continue
                if "x" not in entry or "y" not in entry:
                    continue
                try:
                    x = int(entry["x"])
                    y = int(entry["y"])
                except (TypeError, ValueError):
                    continue
                try:
                    width = int(entry["width"])
                    height = int(entry["height"])
                except (KeyError, TypeError, ValueError):
                    continue
                if width <= 0 or height <= 0:
                    continue

                try:
                    scale = float(entry.get("scale", 1.0))
                except (TypeError, ValueError):
                    scale = 1.0
                if not (scale > 0.0):
                    scale = 1.0

                transform = _coerce_transform(entry.get("transform", 0))
                primary = bool(entry.get("primary", False))

                connectors_raw = entry.get("connectors")
                if isinstance(connectors_raw, str):
                    connectors = [connectors_raw] if connectors_raw else []
                elif isinstance(connectors_raw, (list, tuple)):
                    connectors = [
                        item for item in connectors_raw
                        if isinstance(item, str) and item
                    ]
                else:
                    connectors = []
                if not connectors:
                    single = entry.get("connector")
                    if isinstance(single, str) and single:
                        connectors = [single]
                if not connectors:
                    continue

                result.append({
                    "x": x,
                    "y": y,
                    "width": width,
                    "height": height,
                    "scale": scale,
                    "transform": transform,
                    "primary": primary,
                    "connector": connectors[0],
                    "connectors": connectors,
                    "builtin": bool(entry.get("builtin", False)),
                })
            except Exception:
                continue
        return result
    except Exception:
        return []


def layout_bounds(monitors):
    """Return ``(x0, y0, width, height)`` of the union bounding box."""
    try:
        if not isinstance(monitors, (list, tuple)) or not monitors:
            return None
        xs = []
        ys = []
        for monitor in monitors:
            if not isinstance(monitor, dict):
                continue
            try:
                x = int(monitor["x"])
                y = int(monitor["y"])
                width = int(monitor["width"])
                height = int(monitor["height"])
            except (KeyError, TypeError, ValueError):
                continue
            if width <= 0 or height <= 0:
                continue
            xs.append((x, x + width))
            ys.append((y, y + height))
        if not xs or not ys:
            return None
        x0 = min(start for start, _end in xs)
        x1 = max(end for _start, end in xs)
        y0 = min(start for start, _end in ys)
        y1 = max(end for _start, end in ys)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1 - x0, y1 - y0
    except Exception:
        return None


def select_monitor(monitors, connector=None):
    """Pick the monitor for the touch panel.

    Preference: matching connector, then primary, then the first monitor.
    """
    try:
        if not isinstance(monitors, (list, tuple)):
            return None
        valid = [monitor for monitor in monitors if isinstance(monitor, dict)]
        if not valid:
            return None
        if connector:
            for monitor in valid:
                connectors = monitor.get("connectors")
                if isinstance(connectors, (list, tuple)):
                    if connector in connectors:
                        return monitor
                elif monitor.get("connector") == connector:
                    return monitor
        for monitor in valid:
            if monitor.get("primary"):
                return monitor
        return valid[0]
    except Exception:
        return None


def map_touch_to_desktop_fraction(u, v, monitors, connector=None):
    """Map touch-normalized ``(u, v)`` to desktop bounding-box fraction."""
    clamp_u = _clamp01(u)
    clamp_v = _clamp01(v)
    monitor = select_monitor(monitors, connector=connector)
    bounds = layout_bounds(monitors)
    if monitor is None or bounds is None:
        return clamp_u, clamp_v
    try:
        mu, mv = transform_normalized_point(
            clamp_u, clamp_v, monitor.get("transform", 0)
        )
        mx = int(monitor["x"])
        my = int(monitor["y"])
        mw = int(monitor["width"])
        mh = int(monitor["height"])
    except (KeyError, TypeError, ValueError):
        return clamp_u, clamp_v
    if mw <= 0 or mh <= 0:
        return clamp_u, clamp_v
    x0, y0, bound_width, bound_height = bounds
    logical_x = mx + mu * mw
    logical_y = my + mv * mh
    fx = (logical_x - x0) / bound_width
    fy = (logical_y - y0) / bound_height
    return _clamp01(fx), _clamp01(fy)


def map_touch_to_abs(u, v, monitors, res_x, res_y, connector=None):
    """Map touch-normalized ``(u, v)`` to virtual absolute device values."""
    try:
        res_x = int(res_x)
        res_y = int(res_y)
    except (TypeError, ValueError):
        return 0, 0
    if res_x < 0:
        res_x = 0
    if res_y < 0:
        res_y = 0
    fx, fy = map_touch_to_desktop_fraction(
        u, v, monitors, connector=connector
    )
    x = int(round(fx * res_x))
    y = int(round(fy * res_y))
    x = max(0, min(res_x, x))
    y = max(0, min(res_y, y))
    return x, y
