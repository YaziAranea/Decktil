"""Identify ordinary focused X11 text fields without reading their contents."""
from collections.abc import Mapping
import subprocess

import dbus
from field_return import ACCESSIBLE, accessibility_calls, focused_entry


def ordinary_field(attributes):
    """All type hints must agree that this is an ordinary text editor."""
    if not isinstance(attributes, Mapping):
        return False
    allowed = ("", "text", "search", "textarea")
    for key, value in attributes.items():
        key, value = str(key).strip().lower(), str(value).strip().lower()
        if key in ("text-input-type", "input-type", "type") and value not in allowed:
            return False
        if key in ("password", "protected", "sensitive") and value not in ("0", "false", "no"):
            return False
        # Autocomplete can identify a login, payment, or one-time-code
        # field even when the widget advertises itself as plain text.
        if key in ("autocomplete", "html-autocomplete") and value not in ("", "on"):
            return False
    return True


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
            if not ordinary_field(attrs):
                return None
            return (xid, pid, *entry)
    except (dbus.DBusException, OSError, subprocess.SubprocessError, TypeError, ValueError, IndexError):
        return None
