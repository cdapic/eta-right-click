"""Device capability filtering for eta-right-click.

Pure helpers that decide whether an evdev-like device should be grabbed and
handled by the gesture service.  The input is an evdev capabilities mapping
``{event_type: [codes...]}`` plus the device name, so this module has no
dependency on real devices, GLib or UInput.
"""

from evdev import ecodes as e


def _ecode(name):
    """Return an ecodes constant if this python-evdev/linux version has it."""
    return getattr(e, name, None)


def _codes(*names):
    return frozenset(code for code in (_ecode(name) for name in names) if code is not None)


# Pointing sticks / touchpads report these tool buttons.
_EXCLUDED_TOUCHPAD_CODES = _codes(
    "BTN_TOOL_FINGER",
    "BTN_TOOL_DOUBLETAP",
    "BTN_TOOL_TRIPLETAP",
)

# Stylus / pen / eraser devices must never be treated as touchscreens.
_EXCLUDED_PEN_CODES = _codes(
    "BTN_TOOL_PEN",
    "BTN_TOOL_RUBBER",
    "BTN_TOOL_BRUSH",
    "BTN_TOOL_PENCIL",
    "BTN_TOOL_AIRBRUSH",
    "BTN_STYLUS",
    "BTN_STYLUS2",
)

_EXCLUDED_KEY_CODES = _EXCLUDED_TOUCHPAD_CODES | _EXCLUDED_PEN_CODES


def _has_code(capabilities, event_type, code):
    if not capabilities:
        return False
    codes = capabilities.get(event_type)
    if not codes:
        return False
    try:
        items = codes.keys() if isinstance(codes, dict) else codes
        for item in items:
            if item == code:
                return True
            # With absinfo=True python-evdev reports EV_ABS entries as
            # (code, AbsInfo) tuples.  Accept tuple/list entries as well.
            if isinstance(item, (tuple, list)):
                if item and item[0] == code:
                    return True
            elif getattr(item, "code", None) == code:
                return True
    except TypeError:
        return False
    return False


def is_supported_touchscreen(capabilities, name=""):
    """Return True if the device is a touchscreen this service should manage.

    * Keep the original coordinate capability requirement: EV_ABS must expose
      ABS_X or ABS_MT_POSITION_X (a device exposing only BTN_TOUCH without
      coordinates cannot be positioned and is ignored).
    * Exclude touchpads (BTN_TOOL_FINGER / DOUBLETAP / TRIPLETAP).
    * Exclude pens, styli and erasers.
    * Exclude our own virtual devices whose name contains "Amogus".
    """
    if name and "Amogus" in name:
        return False

    if not _has_code(capabilities, e.EV_ABS, e.ABS_X) and not _has_code(
        capabilities, e.EV_ABS, e.ABS_MT_POSITION_X
    ):
        return False

    # Coordinate capability above is required, so BTN_TOUCH-only devices are
    # rejected while both ABS_X and ABS_MT_POSITION_X devices remain accepted.
    for code in _EXCLUDED_KEY_CODES:
        if _has_code(capabilities, e.EV_KEY, code):
            return False

    return True
