import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'org.eta.RightClick';
const OBJECT_PATH = '/org/eta/RightClick/WindowLookup';

const WindowLookupIface = `
<node>
  <interface name="org.eta.RightClick.WindowLookup">
    <method name="LookupWindowAt">
      <arg type="d" direction="in" name="x"/>
      <arg type="d" direction="in" name="y"/>
      <arg type="s" direction="out" name="json"/>
    </method>
  </interface>
</node>`;

function clamp(value) {
    const number = Number(value);
    if (!Number.isFinite(number))
        return 0;
    if (number <= 0)
        return 0;
    if (number >= 1)
        return 1;
    return number;
}

function emptyResult() {
    return JSON.stringify({found: false, classes: []});
}

function lookupWindowAt(xNorm, yNorm) {
    try {
        const fx = clamp(xNorm);
        const fy = clamp(yNorm);

        const display = global.display;
        const monitorCount = display.get_n_monitors();
        if (!monitorCount || monitorCount <= 0)
            return emptyResult();

        let x0 = Infinity;
        let y0 = Infinity;
        let x1 = -Infinity;
        let y1 = -Infinity;
        for (let i = 0; i < monitorCount; i++) {
            const geometry = display.get_monitor_geometry(i);
            if (!geometry)
                continue;
            x0 = Math.min(x0, geometry.x);
            y0 = Math.min(y0, geometry.y);
            x1 = Math.max(x1, geometry.x + geometry.width);
            y1 = Math.max(y1, geometry.y + geometry.height);
        }
        if (!Number.isFinite(x0) || x1 <= x0 || y1 <= y0)
            return emptyResult();

        const px = x0 + fx * (x1 - x0);
        const py = y0 + fy * (y1 - y0);

        const workspace = global.workspace_manager.get_active_workspace();
        if (!workspace)
            return emptyResult();

        let windows = workspace.list_windows();
        if (typeof display.sort_windows_by_stacking === 'function')
            windows = display.sort_windows_by_stacking(windows);

        let target = null;
        for (let i = windows.length - 1; i >= 0; i--) {
            const win = windows[i];
            if (!win || win.minimized)
                continue;
            if (typeof win.showing_on_its_workspace === 'function' &&
                !win.showing_on_its_workspace())
                continue;
            const type = typeof win.get_window_type === 'function'
                ? win.get_window_type()
                : null;
            if (type === Meta.WindowType.DESKTOP || type === Meta.WindowType.DOCK)
                continue;
            const rect = win.get_frame_rect();
            if (!rect)
                continue;
            if (px >= rect.x && px < rect.x + rect.width &&
                py >= rect.y && py < rect.y + rect.height) {
                target = win;
                break;
            }
        }

        if (!target)
            return emptyResult();

        const rect = target.get_frame_rect();
        const classes = [];
        const addClass = value => {
            if (value === null || value === undefined)
                return;
            const text = String(value).trim();
            if (text && !classes.includes(text))
                classes.push(text);
        };

        if (typeof target.get_wm_class === 'function')
            addClass(target.get_wm_class());
        if (typeof target.get_wm_class_instance === 'function')
            addClass(target.get_wm_class_instance());

        try {
            const tracker = Shell.WindowTracker.get_default();
            const app = tracker ? tracker.get_window_app(target) : null;
            if (app && typeof app.get_id === 'function') {
                const appId = app.get_id();
                if (appId) {
                    addClass(appId);
                    const text = String(appId);
                    if (text.endsWith('.desktop'))
                        addClass(text.slice(0, -'.desktop'.length));
                }
            }
        } catch (_e) {
            // Application lookup is best-effort.
        }

        return JSON.stringify({
            found: true,
            classes,
            x: Math.trunc(rect.x),
            y: Math.trunc(rect.y),
            w: Math.trunc(rect.width),
            h: Math.trunc(rect.height),
        });
    } catch (_e) {
        return emptyResult();
    }
}

export default class EtaRightClickExtension extends Extension {
    constructor(...args) {
        super(...args);
        this._impl = null;
        this._nameId = null;
    }

    enable() {
        if (this._impl) {
            return;
        }
        const impl = Gio.DBusExportedObject.wrapJSObject(
            WindowLookupIface,
            {LookupWindowAt: lookupWindowAt});
        impl.export(Gio.DBus.session, OBJECT_PATH);
        this._impl = impl;
        this._nameId = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            null,
            null,
            null);
    }

    disable() {
        if (this._nameId !== null && this._nameId !== undefined) {
            Gio.bus_unown_name(this._nameId);
            this._nameId = null;
        }
        if (this._impl) {
            const impl = this._impl;
            this._impl = null;
            try {
                impl.unexport();
            } catch (_e) {
                // Ignore teardown errors.
            }
        }
    }
}
