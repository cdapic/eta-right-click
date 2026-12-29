import importlib.util
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import config


def load_gui_module():
    gui_path = os.path.join(SRC, "gui", "main.py")
    spec = importlib.util.spec_from_file_location("eta_gui_main", gui_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ConfigLoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "eta-right-click.conf")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_missing_file_uses_defaults(self):
        self.assertEqual(config.load_config(self.path), {
            "timeout": 700.0,
            "threshold": 20.0,
            "delay_mode": False,
            "event_filter": True,
            "hold": "right-click",
            "release": "ignore",
            "tap": "ignore",
        })

    def test_invalid_syntax_uses_defaults(self):
        self.write("this is not ini\n")
        self.assertEqual(config.load_config(self.path), {
            "timeout": 700.0,
            "threshold": 20.0,
            "delay_mode": False,
            "event_filter": True,
            "hold": "right-click",
            "release": "ignore",
            "tap": "ignore",
        })

    def test_missing_event_section_keeps_main_values(self):
        self.write("[main]\ntimeout=900\nthreshold=35\n")
        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 900.0)
        self.assertEqual(loaded["threshold"], 35.0)
        self.assertEqual(loaded["hold"], "right-click")
        self.assertEqual(loaded["release"], "ignore")
        self.assertEqual(loaded["tap"], "ignore")

    def test_invalid_timeout_falls_back_but_threshold_kept(self):
        self.write("[main]\ntimeout=abc\nthreshold=42\n")
        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 700.0)
        self.assertEqual(loaded["threshold"], 42.0)

    def test_non_finite_numbers_fall_back(self):
        self.write("[main]\ntimeout=nan\nthreshold=inf\n")
        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 700.0)
        self.assertEqual(loaded["threshold"], 20.0)

    def test_invalid_booleans_fall_back_individually(self):
        self.write(
            "[main]\ndelaymode=maybe\neventfilter=false\n"
            "[event]\nhold=left-click\nrelease=\ntap=exec::true\n"
        )
        loaded = config.load_config(self.path)
        self.assertFalse(loaded["delay_mode"])
        self.assertFalse(loaded["event_filter"])
        self.assertEqual(loaded["hold"], "left-click")
        self.assertEqual(loaded["release"], "ignore")
        self.assertEqual(loaded["tap"], "exec::true")

    def test_partial_custom_values(self):
        self.write(
            "[main]\ntimeout=850.5\nthreshold=12\ndelaymode=True\n"
            "[event]\nhold=ignore\nrelease=right-click\ntap=left-click\n"
        )
        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 850.5)
        self.assertEqual(loaded["threshold"], 12.0)
        self.assertTrue(loaded["delay_mode"])
        self.assertTrue(loaded["event_filter"])
        self.assertEqual(loaded["hold"], "ignore")
        self.assertEqual(loaded["release"], "right-click")
        self.assertEqual(loaded["tap"], "left-click")

    def test_tap_value_is_loaded(self):
        self.write("[event]\ntap=left-click\n")
        self.assertEqual(config.load_config(self.path)["tap"], "left-click")


class GuiSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "eta-right-click.conf")
        self.gui = load_gui_module()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)

    def read(self):
        with open(self.path, "r", encoding="utf-8") as f:
            return f.read()

    def test_gui_disables_bytecode_writing(self):
        self.assertTrue(sys.dont_write_bytecode)

    def test_save_preserves_unknown_sections_keys_and_tap(self):
        self.write(
            "[main]\n"
            "timeout=700\n"
            "threshold=20\n"
            "delaymode=false\n"
            "eventfilter=true\n"
            "custom_key=keep-me\n"
            "\n"
            "[event]\n"
            "hold=right-click\n"
            "release=ignore\n"
            "tap=left-click\n"
            "custom_event=stay\n"
            "\n"
            "[extra]\n"
            "answer=42\n"
        )
        tap = config.load_config(self.path)["tap"]
        self.gui.save_config_values(self.path, {
            "timeout": 1200,
            "threshold": 30,
            "delay": True,
            "filter": False,
            "hold": "right-click",
            "release": "ignore",
            "tap": tap,
        })

        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 1200.0)
        self.assertEqual(loaded["threshold"], 30.0)
        self.assertTrue(loaded["delay_mode"])
        self.assertFalse(loaded["event_filter"])
        self.assertEqual(loaded["hold"], "right-click")
        self.assertEqual(loaded["release"], "ignore")
        self.assertEqual(loaded["tap"], "left-click")

        text = self.read()
        self.assertIn("custom_key = keep-me", text)
        self.assertIn("custom_event = stay", text)
        self.assertIn("[extra]", text)
        self.assertIn("answer = 42", text)

    def test_save_without_tap_in_settings_keeps_existing_tap(self):
        self.write("[main]\ntimeout=700\n[event]\ntap=right-click\n")
        self.gui.save_config_values(self.path, {
            "timeout": 800,
            "threshold": 20,
            "delay": False,
            "filter": True,
            "hold": "right-click",
            "release": "ignore",
        })
        self.assertEqual(config.load_config(self.path)["tap"], "right-click")

    def test_save_creates_file_with_0644_and_no_temp_leftovers(self):
        self.gui.save_config_values(self.path, {
            "timeout": 900,
            "threshold": 25,
            "delay": False,
            "filter": True,
            "hold": "right-click",
            "release": "ignore",
            "tap": "ignore",
        })
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o644)
        self.assertEqual(os.listdir(self.tmp.name), ["eta-right-click.conf"])
        loaded = config.load_config(self.path)
        self.assertEqual(loaded["timeout"], 900.0)
        self.assertEqual(loaded["threshold"], 25.0)


if __name__ == "__main__":
    unittest.main()
