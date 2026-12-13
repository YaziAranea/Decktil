"""Identify ordinary focused X11 text fields without reading their contents."""
import subprocess

import dbus
from field_return import ACCESSIBLE, accessibility_calls, focused_entry


def editor(xid):
    """Only offer ephemeral predictions for one identifiable, non-secret field."""
    if type(xid) is not int or not 0 < xid <= 0xffffffff:
        return None
    try:
        pid = int(subprocess.check_output(["xdotool", "getwindowpid", str(xid)],
                                          stderr=subprocess.DEVNULL, timeout=.12))
        if pid <= 0:
            return None
        with accessibility_calls(.09, only_running=True) as call:
            if call is None:
                return None
            # focused_entry requires one showing, editable, focused ENTRY or
            # TEXT node in the same process; PASSWORD_TEXT is excluded.
            entry = focused_entry(call, pid)
            if entry is None:
                return None
            attrs = call(entry, ACCESSIBLE, "GetAttributes")
            if str(attrs.get("text-input-type", "")).lower() not in ("", "text", "search"):
                return None
            if any(str(attrs.get(k, "")).lower() in ("true", "1", "password")
                   for k in ("password", "protected", "sensitive", "input-type", "type")):
                return None
            return (xid, pid, *entry)
    except (dbus.DBusException, OSError, subprocess.SubprocessError, TypeError, ValueError, IndexError):
        return None
