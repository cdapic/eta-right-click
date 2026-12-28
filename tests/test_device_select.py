import os
import sys
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from evdev import ecodes as e

from device_select import is_supported_touchscreen


def surface_go2_event3_caps():
    return {
        e.EV_KEY: [e.BTN_TOUCH],
        e.EV_ABS: [
            e.ABS_X,
            e.ABS_Y,
            e.ABS_MT_SLOT,
            e.ABS_MT_TOUCH_MAJOR,
            e.ABS_MT_TOUCH_MINOR,
            e.ABS_MT_ORIENTATION,
            e.ABS_MT_POSITION_X,
            e.ABS_MT_POSITION_Y,
            e.ABS_MT_TRACKING_ID,
            e.ABS_MT_TOOL_X,
            e.ABS_MT_TOOL_Y,
        ],
    }


def surface_go2_event4_stylus_caps():
    return {
        e.EV_KEY: [
            e.BTN_TOOL_PEN,
            e.BTN_TOOL_RUBBER,
            e.BTN_TOUCH,
            e.BTN_STYLUS,
        ],
        e.EV_ABS: [
            e.ABS_X,
            e.ABS_Y,
            e.ABS_PRESSURE,
            e.ABS_TILT_X,
            e.ABS_TILT_Y,
            e.ABS_MISC,
        ],
    }


def surface_go2_event20_touchpad_caps():
    return {
        e.EV_KEY: [
            e.BTN_LEFT,
            e.BTN_TOOL_FINGER,
            e.BTN_TOOL_DOUBLETAP,
            e.BTN_TOOL_TRIPLETAP,
            e.BTN_TOUCH,
        ],
        e.EV_ABS: [
            e.ABS_MT_SLOT,
            e.ABS_MT_POSITION_X,
            e.ABS_MT_POSITION_Y,
            e.ABS_MT_TRACKING_ID,
        ],
    }


class DeviceSelectTests(unittest.TestCase):
    @staticmethod
    def _real_evdev_abs_caps(caps):
        """Convert EV_ABS codes to python-evdev's (code, AbsInfo) tuples."""
        real = {}
        for event_type, codes in caps.items():
            if event_type == e.EV_ABS:
                real[event_type] = [(code, (0, 0, 100, 0, 0, 0)) for code in codes]
            else:
                real[event_type] = list(codes)
        return real

    def test_real_evdev_tuple_capabilities_matching(self):
        cases = [
            (
                "event3 touchscreen",
                surface_go2_event3_caps(),
                "ELAN9038:00 04F3:2A1C",
                True,
            ),
            (
                "event4 stylus",
                surface_go2_event4_stylus_caps(),
                "ELAN9038:00 04F3:2A1C Stylus",
                False,
            ),
            (
                "event20 touchpad",
                surface_go2_event20_touchpad_caps(),
                "Microsoft Surface Keyboard Touchpad",
                False,
            ),
        ]
        for label, caps, name, expected in cases:
            with self.subTest(device=label):
                self.assertEqual(
                    is_supported_touchscreen(self._real_evdev_abs_caps(caps), name),
                    expected,
                )

    def test_real_evdev_tuple_capabilities_btn_touch_only_rejected(self):
        caps = {
            e.EV_KEY: [e.BTN_TOUCH],
            e.EV_ABS: [(e.ABS_Y, (0, 0, 100, 0, 0, 0))],
        }
        self.assertFalse(is_supported_touchscreen(caps, "Touch Y only"))

    def test_surface_go2_event3_touchscreen_matches(self):
        self.assertTrue(
            is_supported_touchscreen(
                surface_go2_event3_caps(), "ELAN9038:00 04F3:2A1C"
            )
        )

    def test_surface_go2_event4_stylus_does_not_match(self):
        self.assertFalse(
            is_supported_touchscreen(
                surface_go2_event4_stylus_caps(),
                "ELAN9038:00 04F3:2A1C Stylus",
            )
        )

    def test_surface_go2_event20_touchpad_does_not_match(self):
        self.assertFalse(
            is_supported_touchscreen(
                surface_go2_event20_touchpad_caps(),
                "Microsoft Surface Keyboard Touchpad",
            )
        )

    def test_amogus_virtual_device_does_not_match(self):
        self.assertFalse(
            is_supported_touchscreen(
                surface_go2_event3_caps(), "Amogus device (ELAN9038:00)"
            )
        )

    def test_btn_touch_without_coordinates_does_not_match(self):
        self.assertFalse(
            is_supported_touchscreen({e.EV_KEY: [e.BTN_TOUCH]}, "Touch Button")
        )
        self.assertFalse(
            is_supported_touchscreen(
                {e.EV_KEY: [e.BTN_TOUCH], e.EV_ABS: [e.ABS_Y]}, "Touch Y only"
            )
        )

    def test_mt_position_x_without_btn_touch_matches(self):
        self.assertTrue(
            is_supported_touchscreen(
                {e.EV_ABS: [e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y]},
                "MT touchscreen",
            )
        )

    def test_each_pen_stylus_button_excludes_device(self):
        for code_name in (
            "BTN_TOOL_PEN",
            "BTN_TOOL_RUBBER",
            "BTN_TOOL_BRUSH",
            "BTN_TOOL_PENCIL",
            "BTN_TOOL_AIRBRUSH",
            "BTN_STYLUS",
            "BTN_STYLUS2",
        ):
            code = getattr(e, code_name, None)
            if code is None:
                continue
            with self.subTest(code=code_name):
                caps = {
                    e.EV_KEY: [e.BTN_TOUCH, code],
                    e.EV_ABS: [e.ABS_X, e.ABS_Y],
                }
                self.assertFalse(is_supported_touchscreen(caps, "Pen device"))

    def test_keyboard_does_not_match(self):
        self.assertFalse(
            is_supported_touchscreen(
                {e.EV_KEY: [e.KEY_A, e.KEY_B]}, "AT Translated Set 2 keyboard"
            )
        )


if __name__ == "__main__":
    unittest.main()
