"""Pure Python gesture state machine and coordinate mapping for eta-right-click.

This module intentionally has no dependency on GLib, UInput, sockets or real
input devices.  It consumes evdev-style event objects (anything with ``type``,
``code`` and ``value`` attributes) and returns frames to replay plus abstract
actions/timer requests.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from evdev import ecodes as e

import layout

DEFAULT_OUTPUT_WIDTH = 3840
DEFAULT_OUTPUT_HEIGHT = 2160

ENV_RES_X = "ETA_CLICK_RES_X"
ENV_RES_Y = "ETA_CLICK_RES_Y"


def _parse_positive_int(raw, default):
    if raw is None:
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return value


def resolve_output_resolution(env=None):
    """Read ETA_CLICK_RES_X/Y with the same fallback rules as src/click.c."""
    if env is None:
        env = os.environ
    width = _parse_positive_int(env.get(ENV_RES_X), DEFAULT_OUTPUT_WIDTH)
    height = _parse_positive_int(env.get(ENV_RES_Y), DEFAULT_OUTPUT_HEIGHT)
    return width, height


def map_axis(value, source_min, source_max, output_max):
    """Map one absolute axis value from [source_min, source_max] to [0, output_max].

    Degenerate source ranges (max <= min) return 0 instead of dividing by zero.
    Out-of-range input is clamped to the virtual output range.
    """
    try:
        value = float(value)
        source_min = float(source_min)
        source_max = float(source_max)
        output_max = int(output_max)
    except (TypeError, ValueError):
        return 0
    if output_max <= 0:
        return 0
    if source_max <= source_min:
        return 0
    if value <= source_min:
        return 0
    if value >= source_max:
        return output_max
    scaled = int(((value - source_min) * output_max) / (source_max - source_min))
    return max(0, min(output_max, scaled))


def _range_from_absinfo(info):
    if info is None:
        return None
    try:
        amin = info.min
        amax = info.max
    except AttributeError:
        try:
            amin, amax = info[0], info[1]
        except (TypeError, IndexError, KeyError):
            return None
    if amin is None or amax is None:
        return None
    try:
        return int(amin), int(amax)
    except (TypeError, ValueError):
        return None


class CoordinateMapper:
    """Per-axis normalization from raw device coordinates to virtual output."""

    def __init__(
        self,
        x_range=None,
        y_range=None,
        width=None,
        height=None,
        env=None,
        layout_provider=None,
        output_connector=None,
    ):
        if width is None or height is None:
            res_x, res_y = resolve_output_resolution(env)
            if width is None:
                width = res_x
            if height is None:
                height = res_y
        try:
            width = int(width)
        except (TypeError, ValueError):
            width = DEFAULT_OUTPUT_WIDTH
        try:
            height = int(height)
        except (TypeError, ValueError):
            height = DEFAULT_OUTPUT_HEIGHT
        if width <= 0:
            width = DEFAULT_OUTPUT_WIDTH
        if height <= 0:
            height = DEFAULT_OUTPUT_HEIGHT
        self.width = width
        self.height = height
        self.x_range = tuple(x_range) if x_range is not None else (0, width)
        self.y_range = tuple(y_range) if y_range is not None else (0, height)
        self.layout_provider = layout_provider
        self.output_connector = output_connector

    @classmethod
    def from_absinfo(
        cls,
        absinfo,
        env=None,
        layout_provider=None,
        output_connector=None,
    ):
        """Build a mapper from an ``{ABS_code: AbsInfo}`` mapping.

        ABS_X/ABS_Y ranges are preferred; if absent the corresponding
        ABS_MT_POSITION_X/Y ranges are used as a fallback.
        """
        def pick(codes, default):
            if absinfo is not None:
                for code in codes:
                    try:
                        info = absinfo.get(code)
                    except AttributeError:
                        try:
                            info = absinfo[code]
                        except (KeyError, TypeError, IndexError):
                            info = None
                    rng = _range_from_absinfo(info)
                    if rng is not None:
                        return rng
            return default

        width, height = resolve_output_resolution(env)
        x_range = pick((e.ABS_X, e.ABS_MT_POSITION_X), (0, width))
        y_range = pick((e.ABS_Y, e.ABS_MT_POSITION_Y), (0, height))
        return cls(
            x_range,
            y_range,
            width,
            height,
            layout_provider=layout_provider,
            output_connector=output_connector,
        )

    def map_x(self, value):
        return map_axis(value, self.x_range[0], self.x_range[1], self.width)

    def map_y(self, value):
        return map_axis(value, self.y_range[0], self.y_range[1], self.height)

    def _normalized_axis(self, value, axis_range):
        try:
            raw = float(value)
            minimum = float(axis_range[0])
            maximum = float(axis_range[1])
        except (TypeError, ValueError, IndexError):
            return None
        if maximum <= minimum:
            return 0.0
        fraction = (raw - minimum) / (maximum - minimum)
        if fraction != fraction:
            return 0.0
        if fraction <= 0.0:
            return 0.0
        if fraction >= 1.0:
            return 1.0
        return fraction

    def _map_point_with_layout(self, x, y):
        try:
            monitors = self.layout_provider()
        except Exception:
            return None
        if not monitors:
            return None
        u = self._normalized_axis(x, self.x_range)
        v = self._normalized_axis(y, self.y_range)
        if u is None or v is None:
            return None
        try:
            mapped = layout.map_touch_to_abs(
                u,
                v,
                monitors,
                self.width,
                self.height,
                connector=self.output_connector,
            )
            return int(mapped[0]), int(mapped[1])
        except Exception:
            return None

    def map_point(self, pos):
        if pos is None:
            return None
        try:
            x = pos[0]
            y = pos[1]
        except (TypeError, IndexError):
            return None
        if x is None or y is None:
            return None
        if self.layout_provider is not None:
            mapped = self._map_point_with_layout(x, y)
            if mapped is not None:
                return mapped
        return self.map_x(x), self.map_y(y)

    def distance(self, pos_a, pos_b):
        mapped_a = self.map_point(pos_a)
        mapped_b = self.map_point(pos_b)
        if mapped_a is None or mapped_b is None:
            return 0.0
        return math.hypot(mapped_a[0] - mapped_b[0], mapped_a[1] - mapped_b[1])


@dataclass(frozen=True)
class GestureConfig:
    threshold: float = 20.0
    # "ignore" means replay the original touch; any other value is an action
    # executed by main.py (right-click / left-click / exec::...) and the cached
    # touch is not replayed.
    tap: str = "ignore"


@dataclass
class Frame:
    events: tuple
    timestamp: Optional[float] = None


@dataclass
class GestureOutput:
    frames: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    start_timer: Optional[int] = None
    cancel_timer: bool = False
    position: Optional[tuple] = None


class GestureStateMachine:
    IDLE = "idle"
    PENDING = "pending"
    PASSTHROUGH = "passthrough"
    LOCKED = "locked"

    def __init__(self, mapper=None, config=None, ignore_window=None, threshold=None, tap=None):
        self.mapper = mapper if mapper is not None else CoordinateMapper()
        if config is None:
            config = GestureConfig(
                threshold=20.0 if threshold is None else threshold,
                tap="ignore" if tap is None else tap,
            )
        self.config = config
        self._ignore_window = ignore_window

        self.state = self.IDLE
        self.generation = 0
        self.position = None

        self._frame_events = []
        self._current_slot = 0
        self._slot_tracking = {}
        self._slot_xy = {}
        self._abs_xy = [None, None]
        self._mt_detected = False
        self._legacy_down = {e.BTN_TOUCH: False, e.BTN_LEFT: False}

        self._primary_slot = None
        self._primary_tid = None
        self._start_pos = None
        self._pending_frames = []

    # ------------------------------------------------------------------
    # Public event/timer interface
    # ------------------------------------------------------------------
    def feed_event(self, event, timestamp=None):
        """Feed one evdev-style event; frames are processed on SYN_REPORT."""
        if event.type == e.EV_SYN and event.code == e.SYN_REPORT:
            events = self._frame_events
            self._frame_events = []
            return self._process_frame(events, timestamp)
        self._frame_events.append(event)
        return GestureOutput()

    def on_hold_timeout(self, generation):
        """Handle a long-press timer firing for *generation*."""
        if self.state != self.PENDING or generation != self.generation:
            return GestureOutput()
        if self._active_count() != 1 or not self._primary_is_active():
            return GestureOutput()
        self.state = self.LOCKED
        self._pending_frames = []
        self._clear_primary()
        self.generation += 1
        return GestureOutput(actions=["hold"], position=self.position)

    # ------------------------------------------------------------------
    # Frame processing
    # ------------------------------------------------------------------
    def _process_frame(self, events, timestamp):
        output = GestureOutput()
        if not events:
            return output
        frame = Frame(events=tuple(events), timestamp=timestamp)
        self._apply_protocol_events(events)
        active_count = self._active_count()

        if self.state == self.IDLE:
            self._process_idle(frame, active_count, output)
        elif self.state == self.PENDING:
            self._process_pending(frame, active_count, output)
        elif self.state == self.PASSTHROUGH:
            self._process_passthrough(frame, active_count, output)
        elif self.state == self.LOCKED:
            self._process_locked(frame, active_count, output)
        return output

    def _process_idle(self, frame, active_count, output):
        output.position = self.position
        if active_count == 0:
            output.frames.append(frame)
            return
        if active_count > 1:
            self.state = self.PASSTHROUGH
            self.generation += 1
            output.cancel_timer = True
            output.frames.append(frame)
            return

        pos = self._resolve_single_position()
        if pos is not None:
            self.position = pos
        output.position = self.position

        if self._is_ignored(pos):
            self.state = self.PASSTHROUGH
            self.generation += 1
            output.cancel_timer = True
            output.frames.append(frame)
            return

        self._pending_frames = [frame]
        self._start_pos = pos
        self._set_primary()
        self.state = self.PENDING
        self.generation += 1
        output.start_timer = self.generation
        output.cancel_timer = True

    def _process_pending(self, frame, active_count, output):
        if active_count == 0:
            pos = self._resolve_primary_position()
            if pos is not None:
                self.position = pos
            output.position = self.position
            distance = self._distance_from_start()
            frames = self._pending_frames + [frame]
            self._pending_frames = []
            self._clear_primary()
            self.generation += 1
            output.cancel_timer = True
            self.state = self.IDLE
            if distance > float(self.config.threshold):
                # Released after moving beyond the threshold: treat as move,
                # not as a tap / right click.
                output.frames.extend(frames)
            else:
                output.actions.append("tap")
                if self.config.tap == "ignore":
                    output.frames.extend(frames)
            return

        if active_count > 1 or not self._primary_is_active():
            output.frames.extend(self._pending_frames)
            output.frames.append(frame)
            self._pending_frames = []
            self._clear_primary()
            self.generation += 1
            output.cancel_timer = True
            self.state = self.PASSTHROUGH
            output.position = self.position
            return

        pos = self._resolve_primary_position()
        if pos is not None:
            self.position = pos
            if self._start_pos is None:
                self._start_pos = pos
        output.position = self.position
        distance = self._distance_from_start()
        if distance > float(self.config.threshold):
            output.frames.extend(self._pending_frames)
            output.frames.append(frame)
            self._pending_frames = []
            self._clear_primary()
            self.generation += 1
            output.cancel_timer = True
            self.state = self.PASSTHROUGH
            return

        self._pending_frames.append(frame)

    def _process_passthrough(self, frame, active_count, output):
        output.frames.append(frame)
        output.position = self.position
        if active_count == 0:
            self.generation += 1
            self.state = self.IDLE

    def _process_locked(self, frame, active_count, output):
        output.position = self.position
        if active_count == 0:
            self.state = self.IDLE
            self.generation += 1
            output.actions.append("release")

    # ------------------------------------------------------------------
    # Protocol state tracking
    # ------------------------------------------------------------------
    def _apply_protocol_events(self, events):
        has_tracking_update = any(
            ev.type == e.EV_ABS and ev.code == e.ABS_MT_TRACKING_ID for ev in events
        )
        for ev in events:
            if ev.type == e.EV_ABS:
                code = ev.code
                value = ev.value
                if code == e.ABS_MT_SLOT:
                    self._current_slot = int(value)
                elif code == e.ABS_MT_TRACKING_ID:
                    self._mt_detected = True
                    slot = self._current_slot
                    if value >= 0:
                        self._slot_tracking[slot] = int(value)
                    else:
                        self._slot_tracking.pop(slot, None)
                elif code == e.ABS_MT_POSITION_X:
                    slot = self._current_slot
                    xy = self._slot_xy.setdefault(slot, [None, None])
                    xy[0] = int(value)
                elif code == e.ABS_MT_POSITION_Y:
                    slot = self._current_slot
                    xy = self._slot_xy.setdefault(slot, [None, None])
                    xy[1] = int(value)
                elif code == e.ABS_X:
                    self._abs_xy[0] = int(value)
                elif code == e.ABS_Y:
                    self._abs_xy[1] = int(value)
            elif ev.type == e.EV_KEY:
                if ev.code in (e.BTN_TOUCH, e.BTN_LEFT):
                    self._legacy_down[ev.code] = bool(ev.value)
                    if ev.code == e.BTN_TOUCH and ev.value == 0 and not has_tracking_update:
                        # Some hybrid devices report touch release only via
                        # BTN_TOUCH=0 without ABS_MT_TRACKING_ID=-1.  Treat it
                        # as a full release of all active MT slots; slot
                        # coordinates are kept for tap/move position.  When
                        # the frame carries tracking-id updates, let those
                        # release slots normally instead.
                        self._slot_tracking.clear()

    def _active_slots(self):
        return {
            slot: tid
            for slot, tid in self._slot_tracking.items()
            if tid is not None and tid >= 0
        }

    def _legacy_active(self):
        return any(self._legacy_down.values())

    def _active_count(self):
        if self._mt_detected:
            return len(self._active_slots())
        return 1 if self._legacy_active() else 0

    def _slot_position(self, slot):
        xy = self._slot_xy.get(slot)
        if xy is not None and xy[0] is not None and xy[1] is not None:
            return xy[0], xy[1]
        return None

    def _abs_position(self):
        if self._abs_xy[0] is not None and self._abs_xy[1] is not None:
            return self._abs_xy[0], self._abs_xy[1]
        return None

    def _position_for_slot(self, slot):
        # MT coordinates take precedence over ABS_X/ABS_Y, including stale
        # ABS values that arrive in the same frame as BTN_TOUCH.
        pos = self._slot_position(slot)
        if pos is not None:
            return pos
        return self._abs_position()

    def _resolve_single_position(self):
        if self._mt_detected:
            active = self._active_slots()
            slot = min(active) if active else self._current_slot
            return self._position_for_slot(slot)
        return self._position_for_slot(self._current_slot)

    def _resolve_primary_position(self):
        if self._mt_detected and self._primary_slot is not None:
            return self._position_for_slot(self._primary_slot)
        return self._position_for_slot(self._current_slot)

    def _set_primary(self):
        self._primary_slot = None
        self._primary_tid = None
        if not self._mt_detected:
            return
        active = self._active_slots()
        if active:
            slot = min(active)
            self._primary_slot = slot
            self._primary_tid = active[slot]

    def _primary_is_active(self):
        if self._mt_detected:
            if self._primary_slot is None:
                return False
            return self._active_slots().get(self._primary_slot) == self._primary_tid
        return self._legacy_active()

    def _clear_primary(self):
        self._primary_slot = None
        self._primary_tid = None
        self._start_pos = None

    def _distance_from_start(self):
        if self._start_pos is None or self.position is None:
            return 0.0
        return self.mapper.distance(self._start_pos, self.position)

    def _is_ignored(self, pos):
        if self._ignore_window is None or pos is None:
            return False
        try:
            return bool(self._ignore_window(pos[0], pos[1]))
        except Exception:
            return False
