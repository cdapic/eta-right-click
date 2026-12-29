#!/bin/sh
[ "${XDG_SESSION_TYPE:-}" = "wayland" ] || exit 0

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PYTHONDONTWRITEBYTECODE=1

if command -v flock >/dev/null 2>&1 && [ -n "${XDG_RUNTIME_DIR:-}" ]; then
    exec flock -n "$XDG_RUNTIME_DIR/eta-right-click-agent.lock" \
        /usr/bin/python3 "$APP_DIR/agent/gnome_wayland.py"
fi

exec /usr/bin/python3 "$APP_DIR/agent/gnome_wayland.py"
