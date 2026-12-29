import os
import math
import sys
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import layout
from gesture import CoordinateMapper


def monitor(x=0, y=0, width=1000, height=500, transform=0,
            primary=True, connectors=None, connector=None, builtin=False):
    if connectors is None:
        connectors = [connector or "eDP-1"]
    data = {
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "scale": 1.0,
        "transform": transform,
        "primary": primary,
        "connectors": list(connectors),
        "builtin": builtin,
    }
    if connector is not None:
        data["connector"] = connector
    return data


class TransformNormalizedPointTests(unittest.TestCase):
    def test_all_eight_transforms_at_corners_center_and_interior(self):
        corners = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
        expected_corners = {
            0: [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)],
            1: [(0.0, 1.0), (0.0, 0.0), (1.0, 1.0), (1.0, 0.0)],
            2: [(1.0, 1.0), (0.0, 1.0), (1.0, 0.0), (0.0, 0.0)],
            3: [(1.0, 0.0), (1.0, 1.0), (0.0, 0.0), (0.0, 1.0)],
            4: [(1.0, 0.0), (0.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
            5: [(0.0, 0.0), (0.0, 1.0), (1.0, 0.0), (1.0, 1.0)],
            6: [(0.0, 1.0), (1.0, 1.0), (0.0, 0.0), (1.0, 0.0)],
            7: [(1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.0, 0.0)],
        }
        for transform in range(8):
            for (u, v), expected in zip(corners, expected_corners[transform]):
                with self.subTest(transform=transform, u=u, v=v):
                    self.assertEqual(
                        layout.transform_normalized_point(u, v, transform),
                        expected,
                    )
            self.assertEqual(
                layout.transform_normalized_point(0.5, 0.5, transform),
                (0.5, 0.5),
            )

        u, v = 0.25, 0.75
        expected_interior = {
            0: (0.25, 0.75),
            1: (0.75, 0.75),
            2: (0.75, 0.25),
            3: (0.25, 0.25),
            4: (0.75, 0.75),
            5: (0.75, 0.25),
            6: (0.25, 0.25),
            7: (0.25, 0.75),
        }
        for transform, expected in expected_interior.items():
            with self.subTest(transform=transform):
                self.assertEqual(
                    layout.transform_normalized_point(u, v, transform),
                    expected,
                )

    def test_clamps_input_and_rejects_invalid_transform(self):
        self.assertEqual(
            layout.transform_normalized_point(-1.0, 2.0, 0), (0.0, 1.0)
        )
        self.assertEqual(
            layout.transform_normalized_point(2.0, -3.0, 3), (1.0, 1.0)
        )
        for bad in (None, "1", 1.0, 8, -1, True):
            with self.subTest(bad=bad):
                self.assertEqual(
                    layout.transform_normalized_point(0.25, 0.75, bad),
                    (0.25, 0.75),
                )


class ParseDisplayStateTests(unittest.TestCase):
    def _fixture(self, transform=0, scale=1.6666666, builtin=True):
        mode_other = (
            "other", 1280, 720, 60.0, 1.0, [1.0], {"is-current": False}
        )
        mode_current = (
            "current", 1920, 1280, 60.0, scale, [1.0, scale],
            {"is-current": True},
        )
        key = ("eDP-1", "BOE", "0x088b", "0x00000000")
        monitors = [
            (key, [mode_other, mode_current], {"is-builtin": builtin}),
        ]
        logical = [
            (0, 0, scale, transform, True, [key], {}),
        ]
        return (0, monitors, logical, {})

    def test_parse_real_shape_scale_and_current_mode(self):
        monitors = layout.parse_display_state(self._fixture())
        self.assertEqual(len(monitors), 1)
        m = monitors[0]
        self.assertEqual(m["x"], 0)
        self.assertEqual(m["y"], 0)
        self.assertEqual(m["width"], 1152)
        self.assertEqual(m["height"], 768)
        self.assertAlmostEqual(m["scale"], 1.6666666)
        self.assertEqual(m["transform"], 0)
        self.assertTrue(m["primary"])
        self.assertEqual(m["connector"], "eDP-1")
        self.assertEqual(m["connectors"], ["eDP-1"])
        self.assertTrue(m["builtin"])

    def test_parse_swaps_dimensions_for_odd_transforms(self):
        for transform in (1, 3, 5, 7):
            with self.subTest(transform=transform):
                m = layout.parse_display_state(
                    self._fixture(transform=transform)
                )[0]
                self.assertEqual((m["width"], m["height"]), (768, 1152))
                self.assertEqual(m["transform"], transform)
        for transform in (2, 4, 6):
            with self.subTest(transform=transform):
                m = layout.parse_display_state(
                    self._fixture(transform=transform)
                )[0]
                self.assertEqual((m["width"], m["height"]), (1152, 768))

    def test_parse_skips_monitor_without_current_mode(self):
        key = ("eDP-1", "BOE", "0x088b", "0x00000000")
        monitors = [
            (key, [("only", 1920, 1280, 60.0, 1.0, [1.0], {})], {}),
        ]
        logical = [(0, 0, 1.0, 0, True, [key], {})]
        self.assertEqual(
            layout.parse_display_state((0, monitors, logical, {})), []
        )

    def test_parse_is_tolerant_of_malformed_input(self):
        cases = [
            None,
            (),
            (0, [], []),
            (0, "bad", "bad"),
            (0, [None, (), ("only",)], [None, (), (0,)]),
            (0, [((1,), [], {})], [(0, 0, 0, 0, True, [(1,)], {})]),
            (0, [((1,), [("m", 100, 100, 0, 1, [], {"is-current": True})], {})],
             [(0, 0, 1, "bad", True, [(1,)], {})]),
        ]
        for state in cases:
            with self.subTest(state=repr(state)[:40]):
                self.assertIsInstance(layout.parse_display_state(state), list)

    def test_parse_multiple_logical_monitors_with_negative_offset(self):
        key1 = ("eDP-1", "BOE", "0x088b", "0x00000000")
        key2 = ("HDMI-1", "DEL", "0x1234", "0x00000001")
        mode = ("m", 1920, 1080, 60.0, 1.0, [1.0], {"is-current": True})
        monitors = [
            (key1, [mode], {"is-builtin": True}),
            (key2, [mode], {"is-builtin": False}),
        ]
        logical = [
            (-1920, 0, 1.0, 0, False, [key2], {}),
            (0, 0, 1.0, 0, True, [key1], {}),
        ]
        parsed = layout.parse_display_state((1, monitors, logical, {}))
        self.assertEqual(len(parsed), 2)
        self.assertEqual(
            [(m["x"], m["connector"], m["primary"], m["builtin"]) for m in parsed],
            [(-1920, "HDMI-1", False, False), (0, "eDP-1", True, True)],
        )


class ValidateMonitorListTests(unittest.TestCase):
    def test_accepts_list_or_dict_and_normalizes_fields(self):
        raw = [
            {
                "x": "10",
                "y": -20,
                "width": 1000,
                "height": 500,
                "scale": -2,
                "transform": 9,
                "connectors": "eDP-1",
            },
            {
                "x": 0,
                "y": 0,
                "width": 800,
                "height": 600,
                "scale": 2,
                "transform": "3",
                "primary": 1,
                "connectors": ["HDMI-1", 5, ""],
                "builtin": 1,
            },
        ]
        for payload in (raw, {"monitors": raw}):
            with self.subTest(payload_type=type(payload).__name__):
                cleaned = layout.validate_monitor_list(payload)
                self.assertEqual(len(cleaned), 2)
                self.assertEqual(cleaned[0]["x"], 10)
                self.assertEqual(cleaned[0]["y"], -20)
                self.assertEqual(cleaned[0]["scale"], 1.0)
                self.assertEqual(cleaned[0]["transform"], 0)
                self.assertFalse(cleaned[0]["primary"])
                self.assertEqual(cleaned[0]["connectors"], ["eDP-1"])
                self.assertEqual(cleaned[0]["connector"], "eDP-1")
                self.assertFalse(cleaned[0]["builtin"])

                self.assertEqual(cleaned[1]["scale"], 2.0)
                self.assertEqual(cleaned[1]["transform"], 3)
                self.assertTrue(cleaned[1]["primary"])
                self.assertEqual(cleaned[1]["connectors"], ["HDMI-1"])
                self.assertEqual(cleaned[1]["connector"], "HDMI-1")
                self.assertTrue(cleaned[1]["builtin"])

    def test_filters_invalid_entries(self):
        raw = [
            None,
            "bad",
            {"y": 0, "width": 100, "height": 100, "connectors": ["A"]},
            {"x": "bad", "y": 0, "width": 100, "height": 100, "connectors": ["A"]},
            {"x": 0, "y": 0, "width": 0, "height": 100, "connectors": ["A"]},
            {"x": 0, "y": 0, "width": 100, "height": -1, "connectors": ["A"]},
            {"x": 0, "y": 0, "width": 100, "height": 100, "connectors": []},
            {"x": 0, "y": 0, "width": 100, "height": 100},
            {"x": 0, "y": 0, "width": 100, "height": 100, "connectors": ["A"]},
        ]
        cleaned = layout.validate_monitor_list(raw)
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["connector"], "A")

    def test_rejects_non_list_payloads(self):
        for payload in (None, "bad", 5, {"monitors": "bad"}, {"name": "x"}):
            with self.subTest(payload=payload):
                self.assertEqual(layout.validate_monitor_list(payload), [])


class LayoutBoundsAndSelectionTests(unittest.TestCase):
    def test_bounds_with_negative_coordinates(self):
        monitors = [
            monitor(x=-1280, y=-100, width=1280, height=1024, connectors=["HDMI-1"]),
            monitor(x=0, y=0, width=1920, height=1080, connectors=["eDP-1"]),
        ]
        self.assertEqual(layout.layout_bounds(monitors), (-1280, -100, 3200, 1180))

    def test_bounds_empty_or_invalid_returns_none(self):
        self.assertIsNone(layout.layout_bounds([]))
        self.assertIsNone(layout.layout_bounds(None))
        self.assertIsNone(layout.layout_bounds([{"x": 0, "y": 0, "width": 0, "height": 5}]))
        self.assertIsNone(layout.layout_bounds([None, "bad"]))

    def test_select_monitor_prefers_connector_then_primary_then_first(self):
        a = monitor(x=0, primary=False, connectors=["A"])
        b = monitor(x=100, primary=True, connectors=["B"])
        c = monitor(x=200, primary=False, connectors=["B", "C"])
        monitors = [a, b, c]
        self.assertIs(layout.select_monitor(monitors, connector="C"), c)
        self.assertIs(layout.select_monitor(monitors, connector="missing"), b)
        self.assertIs(layout.select_monitor(monitors), b)
        c["primary"] = False
        b["primary"] = False
        self.assertIs(layout.select_monitor(monitors), a)
        self.assertIsNone(layout.select_monitor([]))
        self.assertIsNone(layout.select_monitor(None))


class MapTouchTests(unittest.TestCase):
    def test_single_screen_identity(self):
        monitors = [monitor(width=1000, height=500)]
        self.assertEqual(
            layout.map_touch_to_desktop_fraction(0.25, 0.75, monitors),
            (0.25, 0.75),
        )
        self.assertEqual(
            layout.map_touch_to_desktop_fraction(-1, 2, monitors),
            (0.0, 1.0),
        )

    def test_single_screen_rotation(self):
        monitors = [monitor(width=500, height=1000, transform=1)]
        fx, fy = layout.map_touch_to_desktop_fraction(0.25, 0.5, monitors)
        # transform 1 -> mu=v=0.5, mv=1-u=0.75
        self.assertAlmostEqual(fx, 0.5)
        self.assertAlmostEqual(fy, 0.75)
        fx, fy = layout.map_touch_to_desktop_fraction(0.0, 0.0, monitors)
        self.assertEqual((fx, fy), (0.0, 1.0))

    def test_multi_screen_offset_negative_and_connector(self):
        left = monitor(x=-1280, y=0, width=1280, height=1024,
                       primary=False, connectors=["HDMI-1"])
        main = monitor(x=0, y=0, width=1920, height=1080,
                       primary=True, connectors=["eDP-1"])
        monitors = [left, main]
        # Bounds: (-1280, 0, 3200, 1080).  Default picks primary eDP-1.
        fx, fy = layout.map_touch_to_desktop_fraction(0.5, 0.5, monitors)
        self.assertAlmostEqual(fx, 0.7)
        self.assertAlmostEqual(fy, 0.5)
        fx, fy = layout.map_touch_to_desktop_fraction(
            1.0, 0.5, monitors, connector="HDMI-1"
        )
        self.assertAlmostEqual(fx, 1280 / 3200)
        self.assertAlmostEqual(fy, 512 / 1080)
        fx, fy = layout.map_touch_to_desktop_fraction(
            1.0, 0.5, monitors, connector="eDP-1"
        )
        self.assertAlmostEqual(fx, 1.0)
        self.assertAlmostEqual(fy, 0.5)

    def test_empty_or_invalid_layout_falls_back_to_clamped_input(self):
        self.assertEqual(layout.map_touch_to_desktop_fraction(0.3, 0.4, []), (0.3, 0.4))
        self.assertEqual(layout.map_touch_to_desktop_fraction(2, -1, None), (1.0, 0.0))

    def test_map_touch_to_abs_rounds_and_clamps(self):
        monitors = [monitor(width=1000, height=500)]
        self.assertEqual(
            layout.map_touch_to_abs(0.5, 0.5, monitors, 3840, 2160),
            (1920, 1080),
        )
        self.assertEqual(
            layout.map_touch_to_abs(1 / 3, 2 / 3, monitors, 1000, 1000),
            (333, 667),
        )
        self.assertEqual(
            layout.map_touch_to_abs(2.0, -1.0, monitors, 100, 200),
            (100, 0),
        )
        self.assertEqual(
            layout.map_touch_to_abs(0.5, 0.5, [], 100, 200), (50, 100)
        )


class CoordinateMapperLayoutTests(unittest.TestCase):
    def test_layout_provider_rotation_and_connector(self):
        rotated = monitor(width=500, height=1000, transform=1,
                          connectors=["eDP-1"])
        provider = lambda: [rotated]
        mapper = CoordinateMapper(
            (0, 1000), (0, 500), 3840, 2160,
            layout_provider=provider, output_connector="eDP-1",
        )
        # (0, 0) -> u=0,v=0 -> transform 1 -> (0,1).
        self.assertEqual(mapper.map_point((0, 0)), (0, 2160))
        # (1000, 500) -> (1,0) -> (1,0).
        self.assertEqual(mapper.map_point((1000, 500)), (3840, 0))
        # Center invariant.
        self.assertEqual(mapper.map_point((500, 250)), (1920, 1080))

    def test_layout_provider_multi_screen_offset(self):
        left = monitor(x=-1280, y=0, width=1280, height=1024,
                       primary=False, connectors=["HDMI-1"])
        main = monitor(x=0, y=0, width=1920, height=1080,
                       primary=True, connectors=["eDP-1"])
        mapper = CoordinateMapper(
            (0, 1000), (0, 1000), 3200, 1080,
            layout_provider=lambda: [left, main],
            output_connector="HDMI-1",
        )
        # u=0.5,v=0.5 on left: lx=-640, ly=512; bounds (-1280,0,3200,1080)
        # fx=0.2 -> 640; fy=(512/1080)*1080=512.
        self.assertEqual(mapper.map_point((500, 500)), (640, 512))

    def test_layout_provider_error_or_empty_falls_back_to_linear(self):
        def boom():
            raise RuntimeError("no layout")

        linear = CoordinateMapper((0, 1000), (0, 500), 3840, 2160)
        for provider in (boom, lambda: None, lambda: []):
            with self.subTest(provider=provider):
                mapper = CoordinateMapper(
                    (0, 1000), (0, 500), 3840, 2160,
                    layout_provider=provider,
                )
                self.assertEqual(
                    mapper.map_point((250, 125)), linear.map_point((250, 125))
                )
                self.assertEqual(mapper.map_point((250, 125)), (960, 540))

    def test_without_layout_provider_matches_legacy_linear_mapping(self):
        mapper = CoordinateMapper((0, 3839), (0, 2159), 3840, 2160)
        self.assertEqual(mapper.map_point((1920, 1080)), (1920, 1080))
        self.assertEqual(mapper.map_point((-10, 9999)), (0, 2160))
        self.assertIsNone(mapper.map_point(None))
        self.assertIsNone(mapper.map_point((None, 1)))
        self.assertIsNone(mapper.map_point((1,)))

    def test_from_absinfo_passes_layout_options_through(self):
        class Info:
            def __init__(self, minimum, maximum):
                self.min = minimum
                self.max = maximum

        from evdev import ecodes as e

        provider = lambda: [monitor(width=500, height=1000, transform=1)]
        mapper = CoordinateMapper.from_absinfo(
            {e.ABS_X: Info(0, 1000), e.ABS_Y: Info(0, 500)},
            env={"ETA_CLICK_RES_X": "1000", "ETA_CLICK_RES_Y": "500"},
            layout_provider=provider,
            output_connector="eDP-1",
        )
        self.assertIs(mapper.layout_provider, provider)
        self.assertEqual(mapper.output_connector, "eDP-1")
        self.assertEqual(mapper.map_point((0, 0)), (0, 500))
        expected_a = mapper.map_point((0, 0))
        expected_b = mapper.map_point((1000, 500))
        self.assertEqual(expected_b, (1000, 0))
        self.assertEqual(
            mapper.distance((0, 0), (1000, 500)),
            math.hypot(
                expected_a[0] - expected_b[0],
                expected_a[1] - expected_b[1],
            ),
        )

    def test_degenerate_range_normalizes_to_zero_with_layout(self):
        provider = lambda: [monitor(width=100, height=100)]
        mapper = CoordinateMapper(
            (5, 5), (5, 5), 100, 100,
            layout_provider=provider, output_connector=None,
        )
        self.assertEqual(mapper.map_point((10, 10)), (0, 0))


if __name__ == "__main__":
    unittest.main()
