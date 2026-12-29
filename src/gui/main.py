#!/usr/bin/env python3
import locale
import os
import sys
import configparser
import subprocess
import tempfile
from locale import gettext as _

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
sys.dont_write_bytecode = True
import config

try:
    import gi

    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk
except (ImportError, ValueError):
    gi = None
    Gtk = None

CONFIG_PATH = config.CONFIG_PATH

# Translation Constants:
APPNAME = "eta-right-click"
TRANSLATIONS_PATH = "/usr/share/locale"

# Translation functions:
locale.bindtextdomain(APPNAME, TRANSLATIONS_PATH)
locale.textdomain(APPNAME)


def apply_settings(parser, settings):
    """Apply settings to parser while preserving unrelated sections/keys."""
    if not parser.has_section("main"):
        parser.add_section("main")
    if not parser.has_section("event"):
        parser.add_section("event")

    parser.set("main", "timeout", str(int(settings["timeout"])))
    parser.set("main", "threshold", str(int(settings["threshold"])))
    parser.set("main", "delaymode", str(bool(settings["delay"])))
    parser.set("main", "eventfilter", str(bool(settings["filter"])))
    parser.set("event", "hold", settings["hold"])
    parser.set("event", "release", settings["release"])
    tap = settings.get("tap")
    if tap is None:
        tap = parser.get("event", "tap", fallback=None) or "ignore"
    parser.set("event", "tap", tap)
    return parser


def save_config_values(path, settings):
    """Atomically update known keys in path, preserving unknown content."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with open(path, "r", encoding="utf-8") as config_file:
            parser.read_file(config_file)
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError, configparser.Error):
        parser = configparser.ConfigParser(interpolation=None)

    apply_settings(parser, settings)

    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(
        prefix=".eta-right-click.", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            parser.write(tmp_file)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


_WindowBase = Gtk.Window if Gtk is not None else object


class SettingsWindow(_WindowBase):

    def __init__(self):
        super().__init__(title=_("ETA Right Click Settings"))
        self.set_border_width(20)
        self.set_resizable(False)
        self.connect("destroy", Gtk.main_quit)

        self.timeout = 700
        self.threshold = 20
        self.hold = "right-click"
        self.release = "ignore"
        self.tap = "ignore"
        self.delay = False
        self.filter = True
        self._load_config()

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add(vbox)

        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        vbox.pack_start(grid, False, False, 0)

        timeout_label = Gtk.Label(label=_("Timeout (ms):"))
        timeout_label.set_xalign(0)
        grid.attach(timeout_label, 0, 0, 1, 1)

        self.timeout_spin = Gtk.SpinButton.new_with_range(100, 3000, 10)
        self.timeout_spin.set_value(self.timeout)
        grid.attach(self.timeout_spin, 1, 0, 1, 1)

        threshold_label = Gtk.Label(label=_("Threshold (px):"))
        threshold_label.set_xalign(0)
        grid.attach(threshold_label, 0, 1, 1, 1)

        self.threshold_spin = Gtk.SpinButton.new_with_range(0, 200, 1)
        self.threshold_spin.set_value(self.threshold)
        grid.attach(self.threshold_spin, 1, 1, 1, 1)

        event_frame = Gtk.Frame(label=_("Right Click Event"))
        event_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=8)
        event_frame.add(event_vbox)
        vbox.pack_start(event_frame, False, False, 0)

        self.radio_hold = Gtk.RadioButton.new_with_label_from_widget(
            None, _("On hold (while pressing)")
        )
        event_vbox.pack_start(self.radio_hold, False, False, 0)

        self.radio_release = Gtk.RadioButton.new_from_widget(self.radio_hold)
        self.radio_release.set_label(_("On release (when lifting finger)"))
        event_vbox.pack_start(self.radio_release, False, False, 0)

        self.radio_ignore = Gtk.RadioButton.new_from_widget(self.radio_hold)
        self.radio_ignore.set_label(_("Disable"))
        event_vbox.pack_start(self.radio_ignore, False, False, 0)

        if self.hold == "right-click":
            self.radio_hold.set_active(True)
        elif self.release == "right-click":
            self.radio_release.set_active(True)
        else:
            self.radio_ignore.set_active(True)

        self.delay_btn = Gtk.CheckButton(label=_("Keep Delay"))
        self.delay_btn.set_active(self.delay)
        vbox.pack_start(self.delay_btn, False, False, 0)

        self.filter_btn = Gtk.CheckButton(label=_("Enable Event Filter"))
        self.filter_btn.set_active(self.filter)
        vbox.pack_start(self.filter_btn, False, False, 0)

        btn_box = Gtk.Box(spacing=8)
        vbox.pack_start(btn_box, False, False, 0)

        save_btn = Gtk.Button(label=_("Save"))
        save_btn.connect("clicked", self._on_save)
        btn_box.pack_end(save_btn, False, False, 0)

        close_btn = Gtk.Button(label=_("Close"))
        close_btn.connect("clicked", lambda _: Gtk.main_quit())
        btn_box.pack_end(close_btn, False, False, 0)

        reset_btn = Gtk.Button(label=_("Reset"))
        reset_btn.connect("clicked", self._on_reset)
        btn_box.pack_end(reset_btn, False, False, 0)

        self.status_label = Gtk.Label(label="")
        self.status_label.set_xalign(0)
        vbox.pack_start(self.status_label, False, False, 0)

    def _load_config(self):
        loaded = config.load_config(CONFIG_PATH)
        self.timeout = int(loaded["timeout"])
        self.threshold = int(loaded["threshold"])
        self.hold = loaded["hold"]
        self.release = loaded["release"]
        self.tap = loaded["tap"]
        self.delay = loaded["delay_mode"]
        self.filter = loaded["event_filter"]

    def _on_save(self, _btn):
        self.status_label.set_text("")
        timeout = int(self.timeout_spin.get_value())
        threshold = int(self.threshold_spin.get_value())

        hold = "ignore"
        release = "ignore"
        if self.radio_hold.get_active():
            hold = "right-click"
        if self.radio_release.get_active():
            release = "right-click"

        delay = self.delay_btn.get_active()
        filter = self.filter_btn.get_active()

        try:
            save_config_values(CONFIG_PATH, {
                "timeout": timeout,
                "threshold": threshold,
                "delay": delay,
                "filter": filter,
                "hold": hold,
                "release": release,
                "tap": self.tap,
            })
            self._restart_service()
        except Exception as e:
            dialog = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=_("Failed to save config"),
            )
            dialog.format_secondary_text(str(e))
            dialog.run()
            dialog.destroy()
            return

        self.status_label.set_text(_("Saved. Service restarting..."))

    def _on_reset(self, _btn):
        self.status_label.set_text("")
        self.timeout_spin.set_value(700)
        self.threshold_spin.set_value(20)
        self.radio_hold.set_active(True)
        self.delay_btn.set_active(False)
        self.filter_btn.set_active(True)

    def _restart_service(self):
        try:
            subprocess.Popen(
                ["systemctl", "restart", "eta-right-click.service"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass


if __name__ == "__main__":

    if os.getuid() != 0:
        subprocess.run(["pkexec", __file__], check=False)
        sys.exit(0)
    settings = SettingsWindow()
    settings.show_all()
    Gtk.main()
