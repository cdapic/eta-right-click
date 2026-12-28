import os
import sys
import unittest
from unittest import mock

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from evdev import ecodes as e

from gesture import (
    CoordinateMapper,
    Frame,
    GestureConfig,
    GestureOutput,
    GestureStateMachine,
    map_axis,
    resolve_output_resolution,
)


class Ev:
    __slots__ = ("type", "code", "value")

    def __init__(self, ev_type, code, value):
        self.type = ev_type
        self.code = code
        self.value = value


def ev_abs(code, value):
    return Ev(e.EV_ABS, code, value)


def ev_key(code, value):
    return Ev(e.EV_KEY, code, value)


def syn_report():
    return Ev(e.EV_SYN, e.SYN_REPORT, 0)


def make_mapper():
    return CoordinateMapper((0, 3839), (0, 2159), 3840, 2160)


def make_machine(tap="ignore", threshold=20, ignore_window=None, mapper=None):
    return GestureStateMachine(
        mapper or make_mapper(),
        GestureConfig(threshold=threshold, tap=tap),
        ignore_window=ignore_window,
    )


def feed_frame(machine, events):
    out = GestureOutput()
    for ev in events:
        out = machine.feed_event(ev)
    out = machine.feed_event(syn_report())
    return out


def flatten_events(frames):
    return [ev for frame in frames for ev in frame.events]


def type_b_press(slot=0, tid=0, x=1000, y=500, btn_touch=1, with_slot=True):
    events = []
    if with_slot:
        events.append(ev_abs(e.ABS_MT_SLOT, slot))
    events.extend([
        ev_abs(e.ABS_MT_TRACKING_ID, tid),
        ev_abs(e.ABS_MT_POSITION_X, x),
        ev_abs(e.ABS_MT_POSITION_Y, y),
    ])
    if btn_touch is not None:
        events.append(ev_key(e.BTN_TOUCH, btn_touch))
    return events


def type_b_move(slot=0, x=1000, y=500, with_slot=True):
    events = []
    if with_slot:
        events.append(ev_abs(e.ABS_MT_SLOT, slot))
    events.append(ev_abs(e.ABS_MT_POSITION_X, x))
    events.append(ev_abs(e.ABS_MT_POSITION_Y, y))
    return events


def type_b_release(slot=0, with_slot=True):
    events = []
    if with_slot:
        events.append(ev_abs(e.ABS_MT_SLOT, slot))
    events.append(ev_abs(e.ABS_MT_TRACKING_ID, -1))
    events.append(ev_key(e.BTN_TOUCH, 0))
    return events


class TypeBGestureTests(unittest.TestCase):
    def test_type_b_single_finger_with_slot_holds_and_tracking_id_zero(self):
        machine = make_machine()
        out = feed_frame(machine, type_b_press(slot=0, tid=0, x=1000, y=500))
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        self.assertEqual(out.frames, [])
        self.assertIsNotNone(out.start_timer)
        generation = out.start_timer

        # Every frame contains ABS_MT_SLOT 0; this must not be treated as
        # multi-touch or cancel the pending long press.
        out = feed_frame(machine, type_b_move(slot=0, x=1005, y=500))
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        self.assertEqual(out.frames, [])
        self.assertEqual(out.actions, [])
        self.assertFalse(out.cancel_timer)

        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, ["hold"])
        self.assertEqual(out.frames, [])
        self.assertEqual(machine.state, GestureStateMachine.LOCKED)
        # The long press must trigger at most once.
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, [])
        self.assertEqual(out.frames, [])

        out = feed_frame(machine, type_b_release(slot=0))
        self.assertEqual(out.actions, ["release"])
        self.assertEqual(out.frames, [])
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

    def test_type_b_tap_replays_cached_press_and_release_without_hold(self):
        machine = make_machine()
        press_events = type_b_press()
        release_events = type_b_release()
        out = feed_frame(machine, press_events)
        self.assertIsNotNone(out.start_timer)
        self.assertEqual(out.frames, [])
        generation = out.start_timer

        out = feed_frame(machine, release_events)
        self.assertEqual(out.actions, ["tap"])
        self.assertEqual(out.frames and len(out.frames), 2)
        self.assertEqual(
            flatten_events(out.frames),
            press_events + release_events,
        )
        self.assertTrue(out.cancel_timer)
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

        # Stale timer callback after tap must do nothing.
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, [])
        self.assertEqual(out.frames, [])

    def test_move_over_threshold_cancels_hold_and_passes_through(self):
        machine = make_machine(threshold=20)
        press_events = type_b_press(x=1000, y=500)
        move_events = type_b_move(x=1030, y=500)
        out = feed_frame(machine, press_events)
        generation = out.start_timer

        out = feed_frame(machine, move_events)
        self.assertEqual(out.actions, [])
        self.assertTrue(out.cancel_timer)
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)
        self.assertEqual(flatten_events(out.frames), press_events + move_events)

        # Timer callback from before the move is stale.
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, [])
        self.assertEqual(out.frames, [])

        next_move = type_b_move(x=1100, y=500)
        out = feed_frame(machine, next_move)
        self.assertEqual(flatten_events(out.frames), next_move)
        self.assertEqual(out.actions, [])

        release_events = type_b_release()
        out = feed_frame(machine, release_events)
        self.assertEqual(flatten_events(out.frames), release_events)
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

    def test_small_move_within_threshold_still_allows_hold(self):
        machine = make_machine(threshold=20)
        out = feed_frame(machine, type_b_press(x=1000, y=500))
        generation = out.start_timer
        out = feed_frame(machine, type_b_move(x=1010, y=500))
        self.assertEqual(out.frames, [])
        self.assertFalse(out.cancel_timer)
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, ["hold"])

    def test_release_after_move_over_threshold_is_not_tap(self):
        machine = make_machine(threshold=20)
        feed_frame(machine, type_b_press(x=1000, y=500))
        release_events = type_b_move(x=1050, y=500) + type_b_release()
        out = feed_frame(machine, release_events)
        self.assertEqual(out.actions, [])
        self.assertEqual(len(out.frames), 2)
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

    def test_second_finger_cancels_hold_and_no_right_click_until_all_released(self):
        machine = make_machine()
        press_events = type_b_press(slot=0, tid=0, x=100, y=100)
        out = feed_frame(machine, press_events)
        old_generation = out.start_timer
        self.assertIsNotNone(old_generation)

        second_events = type_b_press(slot=1, tid=5, x=300, y=300, btn_touch=None)
        out = feed_frame(machine, second_events)
        self.assertEqual(out.actions, [])
        self.assertTrue(out.cancel_timer)
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)
        self.assertEqual(flatten_events(out.frames), press_events + second_events)

        out = machine.on_hold_timeout(old_generation)
        self.assertEqual(out.actions, [])
        self.assertEqual(out.frames, [])

        move_events = type_b_move(slot=0, x=110, y=100)
        out = feed_frame(machine, move_events)
        self.assertEqual(flatten_events(out.frames), move_events)
        self.assertEqual(out.actions, [])

        release_slot1 = type_b_release(slot=1)
        out = feed_frame(machine, release_slot1)
        self.assertEqual(flatten_events(out.frames), release_slot1)
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)

        release_slot0 = type_b_release(slot=0)
        out = feed_frame(machine, release_slot0)
        self.assertEqual(flatten_events(out.frames), release_slot0)
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

        # A new complete gesture after all fingers are lifted can hold again.
        out = feed_frame(machine, type_b_press(slot=0, tid=9, x=200, y=200))
        self.assertIsNotNone(out.start_timer)
        self.assertNotEqual(out.start_timer, old_generation)
        out = machine.on_hold_timeout(out.start_timer)
        self.assertEqual(out.actions, ["hold"])

    def test_multiple_tracking_ids_in_single_frame_is_multi_touch(self):
        machine = make_machine()
        events = (
            type_b_press(slot=0, tid=0, x=100, y=100, btn_touch=None)
            + type_b_press(slot=1, tid=1, x=200, y=200, btn_touch=None)
        )
        out = feed_frame(machine, events)
        self.assertIsNone(out.start_timer)
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)
        self.assertEqual(flatten_events(out.frames), events)

    def test_btn_touch_release_only_handles_pending_passthrough_and_locked(self):
        # Pending -> tap via BTN_TOUCH=0 without TRACKING_ID=-1.
        machine = make_machine()
        out = feed_frame(machine, type_b_press(slot=0, tid=0, x=100, y=100))
        old_generation = out.start_timer
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        btn_release = ev_key(e.BTN_TOUCH, 0)
        out = feed_frame(machine, [btn_release])
        self.assertEqual(out.actions, ["tap"])
        self.assertEqual(len(out.frames), 2)
        self.assertEqual(out.frames[-1].events, (btn_release,))
        self.assertEqual(machine.state, GestureStateMachine.IDLE)
        self.assertEqual(machine.on_hold_timeout(old_generation).actions, [])

        # Passthrough -> idle via BTN_TOUCH=0 without TRACKING_ID=-1.
        machine = make_machine(threshold=20)
        feed_frame(machine, type_b_press(slot=0, tid=1, x=100, y=100))
        feed_frame(machine, type_b_move(slot=0, x=200, y=100))
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)
        btn_release = ev_key(e.BTN_TOUCH, 0)
        out = feed_frame(machine, [btn_release])
        self.assertEqual(out.actions, [])
        self.assertEqual(len(out.frames), 1)
        self.assertEqual(out.frames[0].events, (btn_release,))
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

        # Locked -> release action via BTN_TOUCH=0 without TRACKING_ID=-1.
        machine = make_machine()
        out = feed_frame(machine, type_b_press(slot=0, tid=0, x=100, y=100))
        generation = out.start_timer
        self.assertEqual(machine.on_hold_timeout(generation).actions, ["hold"])
        self.assertEqual(machine.state, GestureStateMachine.LOCKED)
        btn_release = ev_key(e.BTN_TOUCH, 0)
        out = feed_frame(machine, [btn_release])
        self.assertEqual(out.actions, ["release"])
        self.assertEqual(out.frames, [])
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

        # A fresh complete gesture works after the BTN_TOUCH-only release.
        out = feed_frame(machine, type_b_press(slot=0, tid=0, x=200, y=200))
        self.assertIsNotNone(out.start_timer)
        self.assertEqual(machine.on_hold_timeout(out.start_timer).actions, ["hold"])

    def test_type_a_single_point_btn_touch_device(self):
        machine = make_machine(threshold=20)
        press = [
            ev_key(e.BTN_TOUCH, 1),
            ev_abs(e.ABS_X, 100),
            ev_abs(e.ABS_Y, 200),
        ]
        out = feed_frame(machine, press)
        self.assertIsNotNone(out.start_timer)
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        self.assertEqual(machine.position, (100, 200))

        # BTN_TOUCH only must not overwrite the coordinate.
        out = feed_frame(machine, [ev_key(e.BTN_TOUCH, 1)])
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        self.assertEqual(machine.position, (100, 200))

        release = [ev_abs(e.ABS_X, 105), ev_key(e.BTN_TOUCH, 0)]
        out = feed_frame(machine, release)
        self.assertEqual(out.actions, ["tap"])
        self.assertEqual(len(out.frames), 3)


class LockStateTests(unittest.TestCase):
    def test_locked_state_swallows_all_touch_until_all_released(self):
        machine = make_machine()
        out = feed_frame(machine, type_b_press(slot=0, tid=0, x=500, y=500))
        generation = out.start_timer
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, ["hold"])
        self.assertEqual(out.frames, [])
        self.assertEqual(machine.state, GestureStateMachine.LOCKED)

        # Move while locked: swallowed, not forwarded, no extra action.
        out = feed_frame(machine, type_b_move(x=900, y=900))
        self.assertEqual(out.frames, [])
        self.assertEqual(out.actions, [])

        # New finger while locked: swallowed.
        out = feed_frame(
            machine,
            type_b_press(slot=1, tid=4, x=300, y=300, btn_touch=None),
        )
        self.assertEqual(out.frames, [])
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.LOCKED)

        # Releasing one finger is still locked; nothing replayed.
        out = feed_frame(machine, type_b_release(slot=1))
        self.assertEqual(out.frames, [])
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.LOCKED)

        # Releasing the last finger ends lock and emits release once.
        out = feed_frame(machine, type_b_release(slot=0))
        self.assertEqual(out.frames, [])
        self.assertEqual(out.actions, ["release"])
        self.assertEqual(machine.state, GestureStateMachine.IDLE)

        # Duplicate timeout callback cannot trigger another hold.
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, [])
        self.assertEqual(out.frames, [])

        # Next complete gesture works normally.
        out = feed_frame(machine, type_b_press(slot=0, tid=8, x=100, y=100))
        new_generation = out.start_timer
        self.assertIsNotNone(new_generation)
        self.assertNotEqual(new_generation, generation)
        out = machine.on_hold_timeout(new_generation)
        self.assertEqual(out.actions, ["hold"])

    def test_tap_config_action_discards_touch_when_not_ignore(self):
        machine = make_machine(tap="right-click")
        feed_frame(machine, type_b_press())
        out = feed_frame(machine, type_b_release())
        self.assertEqual(out.actions, ["tap"])
        self.assertEqual(out.frames, [])


class IgnoredWindowTests(unittest.TestCase):
    def test_press_in_ignored_window_passes_through_immediately(self):
        calls = []

        def ignore_window(x, y):
            calls.append((x, y))
            return True

        machine = make_machine(ignore_window=ignore_window)
        press_events = type_b_press(x=1500, y=800)
        out = feed_frame(machine, press_events)
        self.assertEqual(len(out.frames), 1)
        self.assertEqual(flatten_events(out.frames), press_events)
        self.assertIsNone(out.start_timer)
        self.assertEqual(out.actions, [])
        self.assertEqual(machine.state, GestureStateMachine.PASSTHROUGH)
        self.assertEqual(calls, [(1500, 800)])

        move_events = type_b_move(x=1600, y=800)
        out = feed_frame(machine, move_events)
        self.assertEqual(flatten_events(out.frames), move_events)
        self.assertEqual(out.actions, [])

        release_events = type_b_release()
        out = feed_frame(machine, release_events)
        self.assertEqual(flatten_events(out.frames), release_events)
        self.assertEqual(machine.state, GestureStateMachine.IDLE)


class CoordinateTests(unittest.TestCase):
    def test_map_axis_normalizes_clamps_and_handles_degenerate_range(self):
        self.assertEqual(map_axis(0, 0, 1000, 3840), 0)
        self.assertEqual(map_axis(500, 0, 1000, 3840), 1920)
        self.assertEqual(map_axis(1000, 0, 1000, 3840), 3840)
        self.assertEqual(map_axis(-50, 0, 1000, 3840), 0)
        self.assertEqual(map_axis(5000, 0, 1000, 3840), 3840)
        self.assertEqual(map_axis(50, 100, 100, 3840), 0)
        self.assertEqual(map_axis(500, 0, 1000, 0), 0)
        # Non-zero source minimum.
        self.assertEqual(map_axis(150, 100, 200, 1000), 500)

    def test_output_resolution_env_and_fallbacks(self):
        self.assertEqual(
            resolve_output_resolution({"ETA_CLICK_RES_X": "1920", "ETA_CLICK_RES_Y": "1080"}),
            (1920, 1080),
        )
        for bad_x, bad_y in [
            ("abc", "def"),
            ("0", "-10"),
            ("", ""),
            ("1.5", "2.5"),
        ]:
            self.assertEqual(
                resolve_output_resolution({
                    "ETA_CLICK_RES_X": bad_x,
                    "ETA_CLICK_RES_Y": bad_y,
                }),
                (3840, 2160),
            )
        self.assertEqual(resolve_output_resolution({}), (3840, 2160))

        with mock.patch.dict(
            os.environ,
            {"ETA_CLICK_RES_X": "2560", "ETA_CLICK_RES_Y": "1440"},
            clear=False,
        ):
            self.assertEqual(resolve_output_resolution(), (2560, 1440))
        with mock.patch.dict(
            os.environ,
            {"ETA_CLICK_RES_X": "oops", "ETA_CLICK_RES_Y": "-1"},
            clear=False,
        ):
            self.assertEqual(resolve_output_resolution(), (3840, 2160))

    def test_from_absinfo_prefers_abs_x_y_ranges(self):
        class Info:
            def __init__(self, minimum, maximum):
                self.min = minimum
                self.max = maximum

        info = {
            e.ABS_X: Info(0, 1000),
            e.ABS_Y: Info(0, 2000),
            e.ABS_MT_POSITION_X: Info(0, 4095),
            e.ABS_MT_POSITION_Y: Info(0, 4095),
        }
        mapper = CoordinateMapper.from_absinfo(info, env={})
        self.assertEqual(mapper.x_range, (0, 1000))
        self.assertEqual(mapper.y_range, (0, 2000))
        self.assertEqual(mapper.width, 3840)
        self.assertEqual(mapper.height, 2160)

    def test_from_absinfo_falls_back_to_mt_ranges_when_abs_x_y_missing(self):
        class Info:
            def __init__(self, minimum, maximum):
                self.min = minimum
                self.max = maximum

        info = {
            e.ABS_MT_POSITION_X: Info(100, 1100),
            e.ABS_MT_POSITION_Y: Info(200, 700),
        }
        mapper = CoordinateMapper.from_absinfo(
            info, env={"ETA_CLICK_RES_X": "1000", "ETA_CLICK_RES_Y": "500"}
        )
        self.assertEqual(mapper.x_range, (100, 1100))
        self.assertEqual(mapper.y_range, (200, 700))
        self.assertEqual(mapper.map_point((600, 450)), (500, 250))

    def test_mt_coordinates_win_over_stale_abs_and_btn_touch(self):
        machine = make_machine()
        # BTN_TOUCH arrives after MT coordinates and stale ABS_X/Y are present.
        press_events = [
            ev_abs(e.ABS_MT_SLOT, 0),
            ev_abs(e.ABS_MT_TRACKING_ID, 0),
            ev_abs(e.ABS_MT_POSITION_X, 1000),
            ev_abs(e.ABS_MT_POSITION_Y, 500),
            ev_abs(e.ABS_X, 10),
            ev_abs(e.ABS_Y, 10),
            ev_key(e.BTN_TOUCH, 1),
        ]
        out = feed_frame(machine, press_events)
        self.assertEqual(machine.position, (1000, 500))
        self.assertEqual(out.position, (1000, 500))
        generation = out.start_timer
        self.assertIsNotNone(generation)

        # A frame with only BTN_TOUCH and stale ABS values must not replace MT.
        out = feed_frame(machine, [
            ev_abs(e.ABS_MT_SLOT, 0),
            ev_key(e.BTN_TOUCH, 1),
            ev_abs(e.ABS_X, 5),
            ev_abs(e.ABS_Y, 5),
        ])
        self.assertEqual(machine.position, (1000, 500))
        self.assertEqual(out.position, (1000, 500))

        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, ["hold"])
        self.assertEqual(out.position, (1000, 500))

    def test_btn_touch_alone_does_not_overwrite_abs_position(self):
        machine = make_machine()
        out = feed_frame(machine, [
            ev_key(e.BTN_TOUCH, 1),
            ev_abs(e.ABS_X, 300),
            ev_abs(e.ABS_Y, 400),
        ])
        self.assertEqual(machine.position, (300, 400))
        self.assertIsNotNone(out.start_timer)

        out = feed_frame(machine, [ev_key(e.BTN_TOUCH, 1)])
        self.assertEqual(machine.position, (300, 400))

    def test_stale_abs_does_not_affect_move_distance_when_mt_present(self):
        machine = make_machine(threshold=20)
        out = feed_frame(machine, [
            ev_abs(e.ABS_MT_SLOT, 0),
            ev_abs(e.ABS_MT_TRACKING_ID, 0),
            ev_abs(e.ABS_MT_POSITION_X, 1000),
            ev_abs(e.ABS_MT_POSITION_Y, 500),
            ev_abs(e.ABS_X, 100),
            ev_abs(e.ABS_Y, 100),
            ev_key(e.BTN_TOUCH, 1),
        ])
        generation = out.start_timer
        out = feed_frame(machine, [
            ev_abs(e.ABS_MT_SLOT, 0),
            ev_abs(e.ABS_MT_POSITION_X, 1010),
            ev_abs(e.ABS_MT_POSITION_Y, 500),
            ev_abs(e.ABS_X, 3000),
            ev_abs(e.ABS_Y, 2000),
        ])
        self.assertEqual(machine.state, GestureStateMachine.PENDING)
        self.assertFalse(out.cancel_timer)
        self.assertEqual(machine.position, (1010, 500))
        out = machine.on_hold_timeout(generation)
        self.assertEqual(out.actions, ["hold"])


if __name__ == "__main__":
    unittest.main()
