"""The KDE desktop overlay must never be selected just because DISPLAY is set."""
from contextlib import redirect_stderr
from io import StringIO
import unittest

from panel import panel_options


class DesktopPanelOptions(unittest.TestCase):
    session = {"DISPLAY": ":73", "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "KDE"}

    def test_explicit_kde_x11_with_alternate_desktop_ids(self):
        for desktop in ["KDE", "KDE:Plasma"]:
            with self.subTest(desktop=desktop):
                args = panel_options(["--x11"], dict(self.session, XDG_CURRENT_DESKTOP=desktop))
                self.assertTrue(args.x11)
                self.assertFalse(args.big_picture)

    def test_xwayland_gamescope_or_missing_display_cannot_start_x11_panel(self):
        for change in ({"XDG_SESSION_TYPE": "wayland"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"},
                       {"DISPLAY": ""}, {"XDG_CURRENT_DESKTOP": "other"}, {"XDG_SESSION_TYPE": ""}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                panel_options(["--x11"], {**self.session, **change})

    def test_existing_panel_modes_are_distinct(self):
        args = panel_options(["--big-picture"], dict(self.session, XDG_SESSION_TYPE="wayland"))
        self.assertTrue(args.big_picture)
        self.assertFalse(args.x11)
        args = panel_options([], {"DISPLAY": ":71", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
        self.assertFalse(args.big_picture or args.x11)
        with self.assertRaises(SystemExit):
            panel_options([], self.session)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            panel_options(["--x11", "--big-picture"], self.session)
