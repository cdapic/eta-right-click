import configparser
import math

CONFIG_PATH = "/etc/pardus/eta-right-click.conf"

DEFAULT_CONFIG = {
    "timeout": 700.0,
    "threshold": 20.0,
    "delay_mode": False,
    "event_filter": True,
    "hold": "right-click",
    "release": "ignore",
    "tap": "ignore",
}


def _read_parser(path):
    parser = configparser.ConfigParser(interpolation=None)
    if path is None:
        return parser
    try:
        with open(path, "r", encoding="utf-8") as config_file:
            parser.read_file(config_file)
    except (OSError, UnicodeError, configparser.Error):
        return configparser.ConfigParser(interpolation=None)
    return parser


def _get_float(parser, section, option, default):
    try:
        raw = parser.get(section, option)
        value = float(raw)
    except (configparser.Error, ValueError, TypeError):
        return default
    if not math.isfinite(value):
        return default
    return value


def _get_bool(parser, section, option, default):
    try:
        raw = parser.get(section, option).strip().lower()
    except configparser.Error:
        return default
    if raw == "true":
        return True
    if raw == "false":
        return False
    return default


def _get_string(parser, section, option, default):
    try:
        value = parser.get(section, option).strip()
    except configparser.Error:
        return default
    if not value:
        return default
    return value


def load_config(path=CONFIG_PATH):
    parser = _read_parser(path)
    defaults = DEFAULT_CONFIG
    return {
        "timeout": _get_float(parser, "main", "timeout", defaults["timeout"]),
        "threshold": _get_float(parser, "main", "threshold", defaults["threshold"]),
        "delay_mode": _get_bool(
            parser, "main", "delaymode", defaults["delay_mode"]
        ),
        "event_filter": _get_bool(
            parser, "main", "eventfilter", defaults["event_filter"]
        ),
        "hold": _get_string(parser, "event", "hold", defaults["hold"]),
        "release": _get_string(parser, "event", "release", defaults["release"]),
        "tap": _get_string(parser, "event", "tap", defaults["tap"]),
    }
