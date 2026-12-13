"""Recover only the obsolete controller mapping left by a closed desktop OSK."""
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import call, patch

src = Path(__file__).resolve().parents[1] / "src/profile.py"
spec = importlib.util.spec_from_file_location("steam_profile_recovery", src)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


class TemplateMigration(unittest.TestCase):
    def test_helper_mutes_all_b_activators_across_sets_and_only_for_face_buttons(self):
        layout = '''"controller_mappings" { "controller_type" "controller_neptune"
          "group" {"id" "1" "inputs" {"button_b" {"activators" {
            "Full_Press" {"bindings" {"binding" "key_press ESCAPE"}}
            "Release_Press" {"bindings" {"binding" "key_press BACKSPACE"}}
          }}}}
          "group" {"id" "2" "inputs" {"button_b" {"activators" {
            "Long_Press" {"bindings" {"binding" "xinput_button B"} "settings" {"hold_time" "30"}}
          }}}}
          "group" {"id" "3" "inputs" {"button_b" {"activators" {
            "Full_Press" {"bindings" {"binding" "key_press LEFT"}}
          }}}}
          "preset" {"id" "0" "group_source_bindings" {"1" "button_diamond active" "3" "dpad active"}}
          "preset" {"id" "1" "group_source_bindings" {"2" "button_diamond active"}}
        }'''
        expected = layout
        for action in ("key_press ESCAPE", "key_press BACKSPACE", "xinput_button B"):
            expected = expected.replace(f'"binding" "{action}"', "")
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp) / "desktop.vdf"
            desktop.write_text(layout)
            self.assertEqual(profile.inherited_template(desktop), expected)
            self.assertEqual(desktop.read_text(), layout)

    def test_enter_removes_legacy_b_bindings_and_preserves_rear_buttons(self):
        layout = '''"controller_mappings" {
          "controller_type" "controller_neptune"
          "group" {"id" "1" "inputs" {
            "button_b" {"activators" {"Full_Press" {"bindings" {"binding" "key_press ESCAPE, , "}}}}
            "button_x" {"activators" {"Full_Press" {"bindings" {"binding" "controller_action SHOW_KEYBOARD, , "}}}}
            "button_back_left" {"activators" {"Full_Press" {"bindings" {"binding" "key_press LCTRL, , "}}}}
          }}
          "preset" {"id" "0" "group_source_bindings" {"1" "button_diamond active"}}
        }'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / "desktop.vdf"
            template = root / "helper.vdf"
            digest = root / "template.sha256"
            desktop.write_text(layout)
            expected = layout.replace('"binding" "controller_action SHOW_KEYBOARD, , "', "")
            template.write_text(expected)  # The older helper still forwarded B to Steam.
            expected = expected.replace('"binding" "key_press ESCAPE, , "', "")
            keyboard = 0x80001234
            selected = profile.DESKTOP

            def activate(app):
                nonlocal selected
                self.assertEqual(app, keyboard)
                self.assertEqual(template.read_text(), expected)  # Steam reads the refreshed inode.
                selected = app

            with patch.multiple(profile, ROOT=root, KEYBOARD=keyboard, TEMPLATE=template,
                                TEMPLATE_DIGEST=digest, STATE=root / "lease"), \
                    patch.object(profile, "steam_pid", return_value=1), \
                    patch.object(profile, "running_game", return_value=False), \
                    patch.object(profile, "active_app", side_effect=lambda _: selected), \
                    patch.object(profile, "selected_path", return_value=template), \
                    patch.object(profile, "desktop_source", return_value=(0, desktop)), \
                    patch.object(profile, "force", side_effect=activate) as force:
                profile.enter()
                profile.enter()
                force.assert_called_once_with(keyboard)
            self.assertEqual(desktop.read_text(), layout)
            self.assertEqual(digest.read_text(), hashlib.sha256(expected.encode()).hexdigest())


class MultiControllerHistory(unittest.TestCase):
    def test_foreign_controller_does_not_block_deck_restoration(self):
        stock = "controller_base/desktop_neptune.vdf"
        xbox = "controller_base/desktop_xboxone.vdf"
        deck = f"Loaded Config for Local Selection Path for App ID {profile.DESKTOP}, Controller 2: {stock}"
        other = f"Loaded Config for Local Selection Path for App ID {profile.DESKTOP}, Controller 3: {xbox}"
        helper = 0x80001234

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / "deck_keyboard.vdf"
            lease = root / "lease.json"
            owned = f"Loaded Config for Local Selection Path for App ID {helper}, Controller 2: {template}"
            pin = f"OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, {helper}"
            active = f"Queueing activation for controller: 2 app: {helper}"
            for leased in (False, True):
                for order in ((other, deck), (deck, other)):
                    with self.subTest(leased=leased, order=order):
                        if leased:
                            lease.write_text('{"pid":99,"index":2}')
                        rows = [pin, owned, *order]
                        def logs(name):
                            return iter([active] if name == "controller.txt" else rows)
                        with patch.multiple(profile, ROOT=root, KEYBOARD=helper, TEMPLATE=template, STATE=lease), \
                                patch.object(profile, "steam_pid", return_value=99), \
                                patch.object(profile, "recent_log", side_effect=logs), \
                                patch.object(profile, "running_game", return_value=False), \
                                patch.object(profile, "force") as force, \
                                patch.object(profile, "wait_for", side_effect=lambda i, a, t=1.6: t != .18):
                            self.assertEqual(profile.desktop_source(), (2, root / stock))
                            self.assertEqual(profile.orphaned_index(2), 2)
                            self.assertIsNone(profile.orphaned_index(3))
                            profile.release()
                        expected = [call(profile.DESKTOP), call(0)]
                        self.assertEqual(force.call_args_list, ([call(0)] if leased else []) + expected)
                        self.assertFalse(lease.exists())

    def test_newer_foreign_layout_for_same_index_shadows_stale_neptune(self):
        stock = "controller_base/desktop_neptune.vdf"
        def row(index, path):
            return f"Loaded Config for Local Selection Path for App ID {profile.DESKTOP}, Controller {index}: {path}"
        rows = [row(2, "controller_base/desktop_xboxone.vdf"), row(2, stock), row(7, stock)]
        with patch.object(profile, "recent_log", side_effect=lambda _: iter(rows)):
            self.assertEqual(profile.desktop_source()[0], 7)
            with self.assertRaisesRegex(RuntimeError, "No current Steam Desktop Neptune layout"):
                profile.desktop_source(2)


class TransientHelper(unittest.TestCase):
    """Feed both real Steam log parsers from a private, deterministic timeline."""
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "logs").mkdir()
        self.ui = self.root / "logs/controller_ui.txt"
        self.controller = self.root / "logs/controller.txt"
        self.enterContext(patch.multiple(profile, ROOT=self.root, KEYBOARD=0x80001234,
                                         STATE=self.root / "state", TEMPLATE=self.root / "helper.vdf"))
        self.enterContext(patch.object(profile, "steam_pid", return_value=99))
        self.enterContext(patch.object(profile, "steam_start", return_value="2026-01-01 00:00:00"))
        self.enterContext(patch.object(profile, "running_game", return_value=False))
        self.enterContext(patch.object(profile, "inherited_template", return_value="layout"))
        self.enterContext(patch.object(profile.subprocess, "run", return_value=SimpleNamespace(stdout="(null)")))
        self.enterContext(patch.object(profile.time, "strftime", return_value="2026-01-01 00:00:00"))
        self.now = 10.
        self.enterContext(patch.object(profile.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(profile.time, "sleep", side_effect=self.advance))
        profile.TEMPLATE.write_text("layout")
        self.log(f"Loaded Config for Local Selection Path for App ID {profile.DESKTOP}, Controller 2: controller_base/desktop_neptune.vdf")
        self.select(profile.DESKTOP)

    def advance(self, seconds):
        self.now += seconds

    def log(self, line, path=None):
        with (path or self.ui).open("a") as stream:
            print("[2026-01-01 00:00:01]", line, file=stream)

    def select(self, app):
        self.log(f"Queueing activation for controller: 2 app: {app}", self.controller)

    def pin(self, controller=2, template="helper.vdf"):
        self.log(f"OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, {profile.KEYBOARD}")
        self.log(f"Loaded Config for Local Selection Path for App ID {profile.KEYBOARD}, Controller {controller}: {template}")
        self.select(profile.KEYBOARD)

    def stock(self):
        self.log(f"Set OSK active 1 and appid {profile.KEYBOARD}")
        self.log("OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769")
        self.log("Loaded Config for Last Resort Path for App ID 769, Controller 2: basicui_neptune.vdf")
        self.select(profile.STEAM_UI)
        self.log("Set OSK active 0 and appid 769")
        self.log("OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, 769")

    def test_helper_takes_focus_then_stock_osk_preempts_the_first_poll(self):
        def force(app):
            self.assertEqual(app, profile.KEYBOARD)
            self.pin()
            if send.call_count == 1:
                self.stock()
        with patch.object(profile, "force", side_effect=force) as send:
            profile.enter()
        self.assertEqual(send.call_count, 2)
        self.assertLess(self.now, 10.2)
        self.assertTrue(profile.valid(json.loads(profile.STATE.read_text())))

    def test_unrelated_or_old_helper_never_permits_a_second_request(self):
        for event in ("old", "other controller", "wrong path", "focus change", "rotated"):
            with self.subTest(event=event):
                self.pin()
                def force(app):
                    if event != "old":
                        if event == "rotated":
                            self.ui.rename(self.ui.with_suffix(".previous.txt"))
                        self.pin(3 if event == "other controller" else 2,
                                 "other.vdf" if event == "wrong path" else "helper.vdf")
                    if event == "focus change":
                        self.log("OnFocusWindowChanged to window type: k_EWindowTypeGamepadUI, AppID 769")
                    self.stock()
                with patch.object(profile, "force", side_effect=force) as send:
                    state = {"pid": 99, "index": 2}
                    self.assertFalse(profile.activate_keyboard(state, profile.desktop_source()[1], None, False))
                    send.assert_called_once_with(profile.KEYBOARD)

    def test_wrong_template_never_uses_the_full_activation_timeout(self):
        with patch.object(profile, "force", side_effect=lambda app: self.pin(template="other.vdf")) as send:
            state = {"pid": 99, "index": 2}
            self.assertFalse(profile.activate_keyboard(state, profile.desktop_source()[1], None, False))
        send.assert_called_once_with(profile.KEYBOARD)
        self.assertLess(self.now, 10.1)


class ProfileRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.template = self.root / "generated.vdf"
        self.template.write_text("layout")
        self.state = self.root / "state"
        self.enterContext(patch.multiple(profile, ROOT=self.root, KEYBOARD=0x80001234,
                                         STATE=self.state, TEMPLATE=self.template))
        self.enterContext(patch.object(profile.time, "monotonic", return_value=10.0))
        self.enterContext(patch.object(profile.time, "strftime", return_value="2026-01-01 00:00:00"))
        self.enterContext(patch.object(profile, "steam_pid", return_value=99))
        self.enterContext(patch.object(profile, "recent_log", return_value=[]))
        self.game = self.enterContext(patch.object(profile, "running_game", return_value=False))
        self.selected = self.enterContext(patch.object(profile, "selected_path", return_value=self.template))
        self.foreground = self.enterContext(patch.object(profile.subprocess, "run", return_value=SimpleNamespace(stdout="(null)")))
        self.force = self.enterContext(patch.object(profile, "force"))
        self.enterContext(patch.object(profile, "desktop_source", return_value=(2, self.root / "desktop.vdf")))
        self.enterContext(patch.object(profile, "inherited_template", return_value="layout"))

    def log(self, origin, extra=()):
        lines = [
            f"Set OSK active 1 and appid {origin}",
            "OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769",
            "Loaded Config for Last Resort Path for App ID 769, Controller 2: basicui_neptune.vdf",
            "Set OSK active 0 and appid 769",
            "OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, 769",
            "Loaded Config for Last Resort Path for App ID 769, Controller 2: basicui_neptune.vdf",
            *extra,
        ]
        return [f"[2026-01-01 00:00:01] {line}" for line in reversed(lines)]

    def test_unreadable_template_is_left_in_place_before_starting_activation(self):
        self.template.write_bytes(b"invalid UTF-8 \xff")
        self.enterContext(patch.object(profile, "active_app", return_value=profile.DESKTOP))
        self.enterContext(patch.object(profile, "wait_for", return_value=False))
        with self.assertRaises(UnicodeError):
            profile.enter()
        self.assertEqual(self.template.read_bytes(), b"invalid UTF-8 \xff")
        self.force.assert_not_called()

    def test_owner_change_during_template_refresh_never_sends_a_url_or_clears_a_lease(self):
        original = b"previous layout\r\n"
        self.template.write_bytes(original)
        previous = json.dumps({"pid": 99, "index": 2})
        self.state.write_text(previous)
        for change in ("game", "pid", "controller", "app", "url"):
            with self.subTest(change=change), \
                    patch.object(profile, "active_app", return_value=profile.DESKTOP) as owner, \
                    patch.object(profile, "steam_pid", return_value=99) as pid, \
                    patch.object(profile, "running_game", return_value=False) as game, \
                    patch.object(profile, "desktop_source", return_value=(2, self.root / "desktop.vdf")) as source, \
                    patch.object(profile, "forced_profile", return_value=None) as url:
                def refresh(path):
                    self.assertEqual(path, self.root / "desktop.vdf")
                    if change == "game":
                        game.return_value = True
                    elif change == "pid":
                        pid.return_value = 123
                    elif change == "controller":
                        source.return_value = (3, path)
                    elif change == "app":
                        owner.return_value = 42
                    else:
                        url.return_value = 42
                    return "updated"
                with patch.object(profile, "inherited_template", side_effect=refresh), \
                        self.assertRaisesRegex(RuntimeError, "desktop configuration"):
                    profile.enter()
                self.force.assert_not_called()
                self.assertEqual(self.template.read_bytes(), original)
                self.assertEqual(self.state.read_text(), previous)

    def test_controller_log_can_lead_template_selection_without_a_second_pin(self):
        with patch.object(profile, "active_app", return_value=profile.DESKTOP) as active, \
                patch.object(profile.time, "sleep") as sleep:
            self.force.side_effect = lambda app: setattr(active, "return_value", app)
            self.selected.side_effect = [None, self.template]
            profile.enter()
        self.force.assert_called_once_with(profile.KEYBOARD)
        self.assertTrue(self.state.is_file())
        sleep.assert_called_once_with(.02)

    def test_missing_template_confirmation_rolls_back_and_never_enables_input(self):
        self.template.write_bytes(b"old layout\r\n")
        with patch.object(profile, "active_app", return_value=profile.DESKTOP) as active, \
                patch.object(profile, "template_was_read", return_value=False), \
                patch.object(profile, "forced_profile", return_value=profile.KEYBOARD), \
                patch.object(profile.time, "sleep") as sleep:
            self.force.side_effect = lambda app: setattr(active, "return_value", app or profile.DESKTOP)
            with self.assertRaisesRegex(RuntimeError, "did not reload"):
                profile.enter()
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(self.force.call_args_list, [call(profile.KEYBOARD), call(0)])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.template.read_bytes(), b"old layout\r\n")

    def test_failed_activation_restores_previous_template_and_digest_for_retry(self):
        previous = b'"previous"\r\n'
        self.template.write_bytes(previous)
        digest_file = self.root / "template.sha256"
        previous_digest = hashlib.sha256(previous).hexdigest()
        digest_file.write_text(previous_digest)
        self.enterContext(patch.object(profile, "TEMPLATE_DIGEST", digest_file))
        self.enterContext(patch.object(profile, "active_app", return_value=profile.DESKTOP))
        self.enterContext(patch.object(profile, "wait_for", return_value=False))
        with self.assertRaisesRegex(RuntimeError, "did not activate"):
            profile.enter()
        self.assertEqual(self.template.read_bytes(), previous)
        self.assertEqual(digest_file.read_text(), previous_digest)
        self.assertFalse(self.state.exists())
        self.force.reset_mock()
        with patch.object(profile, "wait_for", return_value=True), \
                patch.object(profile, "valid", return_value=True), \
                patch.object(profile, "template_was_read", return_value=True):
            profile.enter()
        self.force.assert_called_once_with(profile.KEYBOARD)
        self.assertEqual(digest_file.read_text(), hashlib.sha256(b"layout").hexdigest())

    def test_fresh_desktop_enter_and_reassert_existing_pin(self):
        for owned in (False, True):
            with self.subTest(owned=owned):
                if owned:
                    self.state.write_text(json.dumps({"pid":99,"index":2}))
                else:
                    self.state.unlink(missing_ok=True)
                origin = profile.KEYBOARD if owned else profile.DESKTOP
                with patch.object(profile, "recent_log", side_effect=lambda _: self.log(origin)), \
                        patch.object(profile, "forced_profile", return_value=profile.KEYBOARD), \
                        patch.object(profile, "active_app", return_value=profile.STEAM_UI) as active:
                    self.force.side_effect = lambda app: setattr(active, "return_value", app)
                    profile.enter(9.5)
                self.force.assert_called_once_with(profile.KEYBOARD)
                self.force.reset_mock()
                self.assertEqual(json.loads(self.state.read_text()),{"pid":99,"index":2})

    def test_stuck_desktop_osk_releases_before_the_normal_activation_timeout(self):
        with patch.object(profile, "recent_log", side_effect=lambda _: self.log(profile.DESKTOP)), \
                patch.object(profile, "active_app", return_value=profile.STEAM_UI), \
                patch.object(profile, "wait_for", side_effect=[False, False, True]) as wait:
            with self.assertRaisesRegex(RuntimeError, "did not activate"):
                profile.enter(9.5)
        self.assertEqual(wait.call_args_list, [call(2, profile.KEYBOARD, .08), call(2, profile.KEYBOARD, .24),
                                              call(2, profile.DESKTOP, .18)])
        self.assertEqual(self.force.call_args_list, [call(profile.KEYBOARD), call(profile.KEYBOARD), call(0)])
        self.assertFalse(self.state.exists())

    def test_osk_opens_during_activation_and_closes_after_the_first_poll(self):
        # The native keyboard swallows the first URL, then closes leaving
        # 769 forced. There was no OSK timestamp when the bridge started us.
        current = profile.DESKTOP
        closed = False
        def force(app):
            nonlocal current
            self.assertEqual(app, profile.KEYBOARD)
            current = profile.KEYBOARD if closed else profile.STEAM_UI
        def logs(_):
            rows = self.log(profile.DESKTOP)
            return rows if closed else rows[3:]
        def wait(index, app, timeout):
            nonlocal closed
            if current == app:
                return True
            closed = wait_for.call_count >= 2
            return False
        self.force.side_effect = force
        with patch.object(profile, "recent_log", side_effect=logs), \
                patch.object(profile, "forced_profile", side_effect=lambda: current), \
                patch.object(profile, "active_app", side_effect=lambda _: current), \
                patch.object(profile, "wait_for", side_effect=wait) as wait_for:
            profile.enter()
        self.assertEqual(self.force.call_args_list, [call(profile.KEYBOARD)] * 2)
        self.assertEqual(wait_for.call_count, 3)
        self.assertLess(sum(c.args[2] for c in wait_for.call_args_list[:2]), .3)
        self.assertTrue(self.state.is_file())

    def test_late_osk_cannot_retry_into_a_game_foreign_window_or_other_controller(self):
        for change in ("game", "pid", "source", "focus", "foreground", "unclosed"):
            with self.subTest(change=change):
                self.force.reset_mock()
                state = {"pid": 99, "index": 2}
                source = self.root / "desktop.vdf"
                rows = self.log(profile.DESKTOP)
                if change == "focus":
                    rows = self.log(profile.DESKTOP, ["OnFocusWindowChanged to window type: k_EWindowTypeGamepadUI, AppID 769"])
                if change == "unclosed":
                    rows = rows[3:]
                self.foreground.return_value.stdout = "steam" if change == "foreground" else "(null)"
                with patch.object(profile, "active_app", return_value=profile.STEAM_UI), \
                        patch.object(profile, "recent_log", return_value=rows), \
                        patch.object(profile, "running_game", return_value=change == "game"), \
                        patch.object(profile, "steam_pid", return_value=100 if change == "pid" else 99), \
                        patch.object(profile, "desktop_source", return_value=(7 if change == "source" else 2, source)), \
                        patch.object(profile, "wait_for", return_value=False):
                    self.assertFalse(profile.activate_keyboard(state, source, None, False))
                self.force.assert_called_once_with(profile.KEYBOARD)

    def test_osk_already_released_keeps_remaining_activation_budget(self):
        def advance(index, app, timeout):
            if active.return_value == profile.STEAM_UI:
                active.return_value = profile.DESKTOP
                return False
            active.return_value = app
            return True
        with patch.object(profile, "recent_log", side_effect=lambda _: self.log(profile.DESKTOP)), \
                patch.object(profile, "forced_profile", side_effect=lambda: active.return_value), \
                patch.object(profile, "active_app", return_value=profile.STEAM_UI) as active, \
                patch.object(profile, "wait_for", side_effect=advance) as wait:
            profile.enter(9.5)
        self.assertEqual(wait.call_args_list, [call(2, profile.KEYBOARD, .08)] * 2)
        self.force.assert_called_once_with(profile.KEYBOARD)

    def test_wrong_event_editor_or_lease_does_not_take_steam_controls(self):
        self.enterContext(patch.object(profile,"active_app",return_value=769))
        for origin,extra,when in [
            (profile.KEYBOARD,[],9.5), (42,[],9.5), (profile.DESKTOP,[],1.0),
            (profile.DESKTOP,["OnFocusWindowChanged to window type: k_EWindowTypeGamepadUI, AppID 769"],9.5),
        ]:
            with self.subTest(origin=origin,extra=extra,when=when), patch.object(profile,"recent_log",return_value=self.log(origin,extra)):
                with self.assertRaisesRegex(RuntimeError,"desktop configuration"):
                    profile.enter(when)
        self.foreground.return_value.stdout = "steam"
        with patch.object(profile,"recent_log",return_value=self.log(profile.DESKTOP)), self.assertRaisesRegex(RuntimeError,"desktop configuration"):
            profile.enter(9.8)
        self.force.assert_not_called()

    def test_releasing_a_displaced_pin_restores_automatic_desktop(self):
        self.state.write_text(json.dumps({"pid":99,"index":2}))
        with patch.object(profile,"recent_log",side_effect=lambda _: self.log(profile.KEYBOARD)), patch.object(profile,"active_app",return_value=769), patch.object(profile,"wait_for",side_effect=[False, True, True]):
            profile.release()
        self.assertEqual(self.force.call_args_list,[call(0),call(profile.DESKTOP),call(0)])
        self.assertFalse(self.state.exists())

    def test_releases_own_pin_while_guide_or_game_masks_it(self):
        for current, gaming in ((443510, False), (301, True)):
            with self.subTest(current=current):
                self.state.write_text(json.dumps({"pid":99,"index":2}))
                self.game.return_value = gaming
                event = f"OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, {profile.KEYBOARD}"
                with patch.object(profile,"recent_log",return_value=[event]), patch.object(profile,"active_app",return_value=current), patch.object(profile,"wait_for",return_value=False):
                    profile.release()
                self.force.assert_called_once_with(0)
                self.force.reset_mock()
                self.assertFalse(self.state.exists())

    def test_other_url_pin_takes_precedence_over_stale_active_snapshot(self):
        self.state.write_text(json.dumps({"pid":99,"index":2}))
        events = [f"OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, {target}" for target in (12345,profile.KEYBOARD)]
        with patch.object(profile,"recent_log",return_value=events), patch.object(profile,"active_app",return_value=profile.KEYBOARD):
            profile.release()
        self.force.assert_not_called()

    def test_hidden_helper_without_lease_restores_desktop_after_automatic_handoff(self):
        for pin in (None, 0, profile.KEYBOARD):
            with self.subTest(pin=pin), patch.object(profile,"active_app",return_value=profile.KEYBOARD), patch.object(profile,"forced_profile",return_value=pin), patch.object(profile,"wait_for",return_value=True) as wait:
                self.assertEqual(profile.orphaned_index(), 2)
                profile.release()
                self.assertEqual(self.force.call_args_list, [call(profile.DESKTOP),call(0)])
                self.assertEqual(wait.call_count,2)
            self.force.reset_mock()

    def test_clearing_pin_may_leave_the_old_mapping_active(self):
        self.state.write_text(json.dumps({"pid":99,"index":2}))
        with patch.object(profile,"active_app",return_value=profile.KEYBOARD), patch.object(profile,"forced_profile",side_effect=[profile.KEYBOARD,None]), patch.object(profile,"wait_for",side_effect=[False,True,True]):
            profile.release()
        self.assertEqual(self.force.call_args_list,[call(0),call(profile.DESKTOP),call(0)])
        self.assertFalse(self.state.exists())

    def test_orphan_check_ignores_other_contexts(self):
        for active, pin, path in ((443510,None,self.template),(profile.KEYBOARD,123,self.template),(profile.KEYBOARD,None,self.root/"other.vdf")):
            with self.subTest(active=active,pin=pin,path=path), patch.object(profile,"active_app",return_value=active),patch.object(profile,"forced_profile",return_value=pin):
                self.selected.return_value = path
                self.assertIsNone(profile.orphaned_index())
                profile.release()
        self.force.assert_not_called()

    def test_never_switch_after_another_app_or_game_has_taken_focus(self):
        self.state.write_text(json.dumps({"pid":99,"index":2}))
        self.game.return_value = True
        with patch.object(profile,"active_app",return_value=769):
            with self.assertRaisesRegex(RuntimeError,"unavailable"):
                profile.enter(9.8)
            profile.release()
        self.force.assert_not_called()


if __name__ == "__main__":
    unittest.main()
