"""A manual, focus-bound Decktil session for the running Steam application."""
from concurrent.futures import ThreadPoolExecutor
import logging

from controller import ChordEdge, valid_report
from game_focus import GameFocus
from game_profile import GameProfile, remember_template
from manual import ManualPilot

LOG = logging.getLogger("decktil-gaming")


class _Window:
    """Check the same application, window and input profile for each delivery."""
    def __init__(self, route):
        self.route = route

    def target(self, *, allow_inline=False):
        route = self.route
        if route.phase == "panel" and route.profile.valid() and route.same_window():
            return route.owner.xid
        return None

    editor = target

    def matches(self, xid):
        return xid is not None and self.target() == xid

    def native_visible(self):
        return self.route.stock_open


class _GamePanel(ManualPilot):
    def _show(self, now, **fields):
        # The game does not expose the field type. Never learn in this panel.
        super()._show(now, private=True, **fields)

    def prediction_field(self, now):
        return None


class GameOverlay:
    """Start only on a fresh chord. Never claim an application's own text dialog."""
    def __init__(self, big_picture, send, warm, output, request, *, layout=None, haptic_device=None,
                 focus=None, profile=None, worker=None):
        self.focus = GameFocus(big_picture) if focus is None else focus
        self.profile = GameProfile() if profile is None else profile
        self.worker = worker or ThreadPoolExecutor(max_workers=1, thread_name_prefix="decktil-control")
        self.output = output
        self.warm, self.request = warm, request
        self.panel = _GamePanel(_Window(self), send, self._output, warm, transient=big_picture,
                                 layout_factory=layout, haptic_device=haptic_device)
        self.panel.token = 1 << 29  # Disjoint from normal Steam panel messages.
        self.edge = ChordEdge()
        self.owner = self.phase = self.last_report_at = None
        self.stock_open = self.dismissed = False
        self.recent = None
        self.deadline = self.release_time = 0.
        self.job = None
        self.release_job = self.worker.submit(self.profile.release)
        if big_picture and profile is None:
            self.worker.submit(remember_template)

    def _output(self, xid):
        sink = self.output(xid)
        if not self.panel.transient:
            sink.paste_display = self.owner.display
        return sink

    @property
    def busy(self):
        return self.phase is not None

    def same_window(self):
        return self.owner is not None and self.focus.matches(self.owner)

    def report(self, packet, now, normal):
        """Return True when this fresh report belongs to the game handoff."""
        if not valid_report(packet):
            return False
        self.last_report_at = now
        chord = self.edge.feed(packet)
        if not self.busy:
            if not chord or not self.release_job.done():
                return False
            if getattr(normal, "current", normal).target is not None:
                return False
            owner = self.focus.capture()
            if not owner or not self.profile.can_acquire(owner.appid):
                return False
            if self.recent and self.recent[0] != owner.appid and now - self.recent[1] < .6:
                return False
            self.owner, self.phase = owner, "waiting"
            self.release_time = 0.
            self.deadline = now + 5.
            self.stock_open = bool(self.recent and self.recent[0] == owner.appid
                                   and 0 <= now - self.recent[1] < .35)
            if self.recent and not self.stock_open and now - self.recent[1] < 2:
                self.stop()
                return False
            self.panel.edge.reset()
            self.warm()
        elif self.phase == "panel":
            self.panel.report(packet, now)
            if self.panel.target is None:
                # Do not send a still-held B or X back into the game.
                self.phase, self.deadline = "releasing", now + .4
            return True
        elif self.phase == "releasing":
            if not (packet[8] & 0x60 or packet[9] & 0x20):
                self.stop()
            return True
        elif chord or (packet[8] & 0x20 and not packet[9] & 0x20):
            self.stop()
            return True
        self.panel.remember_report(packet, now)
        self.panel.edge.feed(packet)
        if not self.release_time and not (packet[8] & 0x40 or packet[9] & 0x20):
            self.release_time = now
        return True

    def stock(self, events, now):
        if events is None:
            self.recent = None
            if self.busy:
                self.stop()
            return
        for active, app in events:
            app &= 0xffffffff
            self.recent = (app, now) if active else None
            if not self.busy:
                continue
            if active:
                if self.phase != "waiting" or app != self.owner.appid:
                    self.stop()
                else:
                    self.stock_open = True
            elif self.phase == "closing":
                self.stock_open = False
                self.phase, self.deadline = "closed", now + .65
            elif self.stock_open:
                # The user dismissed the original window before our command.
                self.stop()

    def event(self, message, now):
        if message.get("op") == "ready":
            self.panel.event(message, now)
            self.focus.panel_xid = self.panel.xid
            return False
        if self.phase == "panel" and message.get("token") == self.panel.token:
            pending = self.panel.show_pending
            self.panel.event(message, now)
            if self.panel.target is None:
                self.stop(restore=pending)
        token = message.get("token")
        return self.busy or (type(token) is int and token >= (1 << 29))

    def tick(self, now):
        if not self.busy:
            return
        if self.phase == "panel":
            pending = self.panel.show_pending
            self.panel.tick(now)
            if self.panel.target is None:
                self.stop(restore=pending)
            return
        if self.phase == "releasing":
            if now >= self.deadline or not self.same_window():
                self.stop()
            return
        if now >= self.deadline:
            self.stop(restore=True)
            return
        if self.phase == "waiting":
            if not self.release_time or not self.panel.ready or now - self.release_time < .12:
                return
            if not self.same_window():
                self.stop()
                return
            if self.stock_open:
                # Only a matching Steam OSK open immediately after Steam+X
                # authorizes closing the native keyboard.
                if not self.profile.can_acquire(self.owner.appid) or not self.request("close"):
                    self.stop()
                    return
                self.phase, self.dismissed = "closing", True
                self.deadline = now + 1.5
                return
            if now - self.release_time < .5:
                return
            self.phase = "closed"
        if self.phase == "closed":
            # Closing Steam's keyboard can momentarily select Desktop before
            # the original game regains its input focus.
            if not self.same_window():
                return
            owner = self.owner
            self.phase, self.deadline = "acquiring", now + 4.
            def guard():
                return self.phase == "acquiring" and self.owner is owner and self.same_window()
            self.job = self.worker.submit(self.profile.acquire, owner.appid, guard)
        if self.phase == "acquiring" and self.job.done():
            try:
                success = self.job.result()
            except Exception:
                LOG.warning("Could not acquire the game keyboard profile", exc_info=True)
                success = False
            if not success or not self.same_window():
                self.stop(restore=True)
                return
            self.phase = "panel"
            if not self.panel.open_for(self.owner.xid, now):
                self.stop(restore=True)
            else:
                LOG.info("Decktil requested in the focused Steam application")

    def stop(self, *, restore=False):
        if not self.busy:
            return
        owner, old_phase = self.owner, self.phase
        restore = restore and self.dismissed and not self.stock_open and self.same_window()
        self.panel.stop()
        self.panel.last_report = self.panel.last_report_at = None
        self.panel.previous_forces = (0, 0)
        self.owner = self.phase = self.job = None
        self.dismissed = self.stock_open = False
        def release():
            self.profile.release()
            if restore and self.focus.matches(owner):
                self.request("open")
        if old_phase in ("panel", "acquiring", "releasing") or restore:
            self.release_job = self.worker.submit(release)

    def device_lost(self):
        self.edge.reset()
        self.last_report_at = None
        self.stop()

    def shutdown(self):
        self.stop()
        self.worker.shutdown(wait=True)
