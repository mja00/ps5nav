"""Closed-loop walking: press, wait for the picture to settle, OCR, check the effect."""
import io
import socket
import time

from PIL import Image

from .config import CONFIG
from .ocr import grab_hdmi, ocrd_start
from .pad import Pad
from .screens import _dock_label, _home_focus, _picker_focus, _tab_active, read_frame
from .util import center, log, similar


class Nav:
    def __init__(self, settle=0.8, lock_wait=0.0):
        if not ocrd_start():
            raise RuntimeError("ocrd unavailable (journalctl --user -u ps5ocr)")
        self.pad = Pad(lock_wait)
        self.settle_s = settle
        self.n = 0
        self.last = None      # (gray image, Frame) of the last OCR'd capture
        CONFIG.shots_dir.mkdir(parents=True, exist_ok=True)

    # -- capture

    def _capture(self):
        data = grab_hdmi()
        return data, Image.open(io.BytesIO(data)).convert("L")

    def shot(self, settle=True):
        """Capture once the picture stops moving, OCR it (reused if unchanged), classify."""
        data, img = self._capture()
        if settle:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                time.sleep(0.35)
                data2, img2 = self._capture()
                if similar(img, img2, tol=1.0):
                    break
                data, img = data2, img2
        if self.last and similar(self.last[0], img, tol=0.6):
            return self.last[1]
        self.n += 1
        path = CONFIG.shots_dir / ("nav_%s_%03d.jpg" % (time.strftime("%H%M%S"), self.n))
        path.write_bytes(data)
        t = time.monotonic()
        frame = read_frame(data, str(path), img)
        self.last = (img, frame)
        log("screen %-14s focus %-32r %s %.1fs" % (frame.screen, (frame.focus() or "")[:32], path.name,
                                                    time.monotonic() - t))
        return frame

    def wait(self, pred, timeout, what):
        deadline = time.monotonic() + timeout
        while True:
            f = self.shot()
            if pred(f):
                return f
            if time.monotonic() > deadline:
                raise RuntimeError("timed out waiting for %s; at %s (%s): %s" % (what, f.screen, f.path, f.text[:200]))
            time.sleep(0.5)

    # -- acting

    def act(self, button, expect, what, timeout=5.0, n=1, retry=True):
        """Press, wait for expect(frame); with no effect re-plug the pad once and redo it.

        retry=False where "no effect" is an expected answer (pushing against a list end).
        """
        for attempt in ((1, 2) if retry else (2,)):
            for _ in range(n):
                self.pad.press(button)
                time.sleep(0.25)
            time.sleep(self.settle_s)
            try:
                return self.wait(expect, timeout, what)
            except RuntimeError:
                if attempt == 2:
                    raise
                log("no %s after %s; re-plugging the pad and retrying (%s)" % (what, button, self.pad.replug()))

    def changed(self, before):
        """expect(): the screen or its focus moved."""
        return lambda f: f.screen != before.screen or f.focus() != before.focus()

    def select_row(self, f, label, region=None, max_moves=25):
        """Move the list focus onto the row containing label (menus may wrap)."""
        label_l = label.lower()
        seen_dir = None
        for _ in range(max_moves):
            cur = f.focused_row(region)
            for _ in range(3):
                # The outline fades in after a move; never steer from a frame without one.
                if cur:
                    break
                time.sleep(0.4)
                f = self.shot()
                cur = f.focused_row(region)
            if cur and label_l in cur["text"].lower():
                return f
            goal = f.find(label, region)
            if goal and cur:
                direction = "down" if center(goal[0])[1] > center(cur)[1] else "up"
            elif goal:
                direction = "down"
            else:
                # Not on screen: keep scrolling one way, flip once if that stalls.
                direction = seen_dir or "down"
            seen_dir = direction
            log("row %r -> %r: %s" % (cur and cur["text"][:30], label, direction))
            before = f
            try:
                f = self.act(direction, lambda g: g.focused_row(region) is not None
                             and g.focused_row(region) != before.focused_row(region), "focus move", timeout=3)
            except RuntimeError:
                if seen_dir == "down":
                    seen_dir = "up"
                    continue
                raise
        raise RuntimeError("could not focus %r (%s)" % (label, f.path))

    def open_row(self, f, label, region=None):
        f = self.select_row(f, label, region)
        title_before = self.title(f)
        return self.act("cross", lambda g: self.title(g) != title_before or g.screen != f.screen, "page for %r" % label)

    @staticmethod
    def title(f):
        """Page heading: top-left text."""
        t = [b for b in f.blocks if center(b)[1] < f.h * 0.15 and b["box"][0] < f.w * 0.3]
        return min(t, key=lambda b: b["box"][1])["text"] if t else None

    # -- places

    def to_home(self, user):
        for _ in range(12):
            f = self.shot()
            if f.screen == "home":
                if _home_focus(f) is None:
                    # The focused tile's label fades in after the screen itself settles.
                    try:
                        f = self.wait(lambda g: g.screen == "home" and _home_focus(g) is not None, 4, "home focus")
                    except RuntimeError:
                        pass
                return f
            log("home: at %s" % f.screen)
            if f.screen == "press_ps":
                self.pad.press("ps")
                time.sleep(2.5)
            elif f.screen == "picker":
                self.pick_user(f, user)
            elif f.screen in ("crash_report", "error_dialog"):
                self.act("circle", lambda g: g.screen != f.screen, "dismissed %s" % f.screen)
            elif f.screen == "control_center":
                self.cc_home()
            elif f.screen in ("power", "game_menu"):
                self.act("circle", lambda g: g.screen != f.screen, "menu closed")
            elif f.screen == "closing":
                time.sleep(3)
            else:
                # PS on any screen (system pages, webviews, games) raises the control center;
                # its dock's Home icon is the one route home that works everywhere.
                self.act("ps", lambda g: g.screen == "control_center", "control center")
        raise RuntimeError("could not reach home")

    def cc_home(self):
        """Control center -> dock -> Home icon -> Cross. The dock wraps (Home <-> Power),
        so every step reads the label over the focused icon; never press blind here."""
        f = self.shot()
        if not _dock_label(f):
            f = self.act("down", lambda g: _dock_label(g) is not None, "dock focus")
        for _ in range(16):
            lab = _dock_label(f)
            if lab and lab["text"].strip().lower() == "home":
                self.pad.press("cross")
                return self.wait(lambda g: g.screen == "home", 10, "home from the dock")
            # Home is the leftmost icon and the dock wraps, so from the right half go right.
            way = "right" if lab and center(lab)[0] > f.w * 0.55 else "left"
            f = self.act(way, lambda g: _dock_label(g) is not None and _dock_label(g) != lab, "dock move", timeout=3)
        raise RuntimeError("no Home icon in the dock (%s)" % f.path)

    def pick_user(self, f, user):
        for _ in range(6):
            cur = _picker_focus(f)
            if cur and user.lower() in cur["text"].lower():
                break
            mine = [b for b in f.find(user) if center(b)[1] > f.h * 0.55]
            if not mine:
                raise RuntimeError("user %r not on the picker (%s)" % (user, f.path))
            direction = "right" if not cur or center(mine[0])[0] > center(cur)[0] else "left"
            f = self.act(direction, lambda g: _picker_focus(g) != cur, "picker focus")
        log("picker: Cross on %s" % user)
        self.pad.press("cross")
        f = self.wait(lambda g: g.screen == "home", 40, "home after login")
        # The console has dropped the pad right after a login; prove it still listens.
        time.sleep(2)
        return f

    def to_settings(self, user):
        f = self.shot()
        if f.screen in ("settings", "settings_page", "guide"):
            while f.screen != "settings":
                f = self.act("circle", lambda g: g.screen != f.screen or self.title(g) != self.title(f), "back")
            return f
        f = self.to_home(user)
        f = self.act("triangle", lambda g: _home_focus(g) is not None and center(_home_focus(g))[1] < g.h * 0.13,
                     "top-bar focus")
        for _ in range(6):
            foc = _home_focus(f)
            if foc and "settings" in foc["text"].lower():
                break
            f = self.act("right", lambda g: _home_focus(g) != foc, "top-bar move")
        return self.act("cross", lambda g: g.screen == "settings", "Settings")

    def to_settings_path(self, parts, user):
        f = self.to_settings(user)
        for part in parts:
            f = self.open_row(f, part, region=(0, f.h * 0.12, f.w, f.h))
        return f

    def to_guide(self, user, open_it=False):
        f = self.shot()
        if f.screen != "guide":
            f = self.to_settings(user)
            f = self.open_row(f, "Guide & Tips")
            if f.screen != "guide":
                f = self.wait(lambda g: g.screen == "guide", 8, "Guide page")
        left = (0, f.h * 0.15, f.w * 0.33, f.h)
        right = (f.w * 0.33, f.h * 0.15, f.w, f.h)
        cur = f.focused_row()
        if not cur or "user" not in cur["text"].lower():
            if not (cur and center(cur)[0] > f.w * 0.33):
                # Focus is in the left pane: pick the "Guide and Tips" section, step right.
                f = self.select_row(f, "Guide and Tips", left)
                f = self.act("right", lambda g: g.focused_row(right) is not None, "right-pane focus")
            f = self.select_row(f, "User's Guide", right)
        if open_it:
            log("guide: Cross on User's Guide")
            self.pad.press("cross")
            f = self.wait(lambda g: g.screen == "webview", 15, "User's Guide webview")
            try:
                # The page paints white first; loaded = text inside the page area, not just the footer.
                f = self.wait(lambda g: any(center(b)[1] < g.h * 0.85 for b in g.blocks if g.screen == "webview"),
                              30, "User's Guide page content")
            except RuntimeError as exc:
                log("guide: %s" % exc)
        return f

    def to_game(self, user, name, launch=False, port=None):
        f = self.to_home(user)
        f = self._select_tab(f, "Games")   # games live under the Games tab; switch if on Media
        wanted = [name.lower()] + [a.lower() for a in CONFIG.game_aliases.get(name.lower(), ())]
        f = self._walk_tiles(f, wanted, launch, "game %r" % name, start=("play game",))
        if launch and port:
            f = self._wait_launch(port)
        return f

    def to_app(self, user, name, launch=False, port=None, tab=None, aliases=(),
               reopen_retries=0, restart_every=0, wait_s=90):
        """Focus (and optionally launch) a home tile, first switching to `tab` (e.g. Media).

        Media apps show a "Start"/"Play"/"Open" button rather than "Play Game". For a flaky
        WebKit exploit host (the jailbreak autoloader), reopen_retries closes the app (Circle)
        and relaunches it from the tile until `port` opens -- a fresh run each time. Every
        restart_every consecutive failures (>0), reboot the console instead of just reopening,
        since a fresh boot often clears a wedged exploit state.
        """
        wanted = [name.lower()] + [a.lower() for a in aliases]
        start = ("play game", "start", "play", "open", "resume")
        tries = (reopen_retries + 1) if (launch and port) else 1
        for attempt in range(tries):
            f = self.to_home(user)
            if tab:
                f = self._select_tab(f, tab)
            f = self._walk_tiles(f, wanted, launch, "app %r" % name, start=start)
            if not (launch and port):
                return f
            if not CONFIG.console_ip:
                raise RuntimeError("console_ip is not set; needed to wait for port %d" % port)
            if self._wait_loader(port, wait_s):
                log("%s:%d open" % (CONFIG.console_ip, port))
                return self.shot()
            if attempt < tries - 1:
                fails = attempt + 1
                if restart_every and fails % restart_every == 0:
                    log("port %d not up after %d tries; restarting the console" % (port, fails))
                    self._restart_console(user)
                else:
                    log("port %d not up; closing %r and reopening (retry %d/%d)"
                        % (port, name, fails, reopen_retries))
                    self._close_app()
        raise RuntimeError("%s:%d did not open (%d reopen%s)"
                           % (CONFIG.console_ip, port, reopen_retries, "" if reopen_retries == 1 else "s"))

    def _wait_launch(self, port, wait_s=90):
        if not CONFIG.console_ip:
            raise RuntimeError("console_ip is not set; needed to wait for port %d" % port)
        if not wait_port(CONFIG.console_ip, port, wait_s):
            raise RuntimeError("%s:%d did not open within %d s" % (CONFIG.console_ip, port, wait_s))
        log("%s:%d open" % (CONFIG.console_ip, port))
        return self.shot()

    def _wait_loader(self, port, timeout, static_s=8.0):
        """Wait for the loader `port`, bailing out early when the exploit has clearly finished.

        The exploit host's log scrolls continuously while it runs, then freezes -- either it
        succeeds (and the port opens) or it fails (showing a static "Something failed" banner
        that is too small/low-contrast for reliable OCR). So poll the port fast, and watch raw
        HDMI frames (no OCR): once the page stops changing for static_s with the port still
        shut, the run is done and failed -- reopen at once instead of sitting out the timeout.
        """
        deadline = time.monotonic() + timeout
        start = time.monotonic()
        try:
            _, last = self._capture()
        except (RuntimeError, OSError):
            last = None
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            if _port_open(CONFIG.console_ip, port):
                return True
            time.sleep(2)
            try:
                _, img = self._capture()
            except (RuntimeError, OSError):
                continue
            if last is None or not similar(img, last, tol=1.5):
                last, last_change = img, time.monotonic()
            elif time.monotonic() - start > 10 and time.monotonic() - last_change > static_s:
                log("exploit page went static with the port still shut; reopening")
                return False
        return False

    def _close_app(self):
        """Close a running webview/homebrew app: Circle exits it to home.

        A pad reconnect ("Controller Disconnected") delays -- not drops -- the press, so
        press once and wait patiently for home rather than re-pressing.
        """
        return self.act("circle", lambda g: g.screen == "home", "app closed to home", timeout=20)

    def _restart_console(self, user):
        """Restart the console: control center -> Power dock icon -> Restart PS5, then wait
        for it to reboot back to a usable home. A fresh boot clears a wedged exploit run.

        Reaching Power is deterministic (the dock wraps, so from Home one Left lands on the
        rightmost Power icon) rather than matching its OCR'd label, which flakes. Two gates
        guard against ever hitting Turn Off: the power menu must actually appear, and the
        focused row must read "restart" before Cross -- otherwise it aborts without pressing.
        """
        self.to_home(user)   # reach a known state first (handles press-PS, picker, apps, webviews)
        f = self.act("ps", lambda g: g.screen == "control_center", "control center")
        f = self.act("down", lambda g: _dock_label(g) is not None, "dock focus")
        for _ in range(12):   # ensure we're on Home (leftmost) so the wrap reaches Power
            lab = _dock_label(f)
            if lab and "home" in lab["text"].lower():
                break
            before = f
            f = self.act("left", lambda g: _dock_label(g) != _dock_label(before), "dock to home", timeout=3)
        self.pad.press("left")   # dock wraps: Home -> rightmost -> Power
        time.sleep(self.settle_s)
        # Open the power menu with a SINGLE Cross, then wait -- NEVER let act re-press on a
        # transition misread: a second Cross lands on the menu's default "Enter Rest Mode"
        # (that bug put the console into rest mode). If it doesn't open, abort with no re-press.
        self.pad.press("cross")
        try:
            f = self.wait(lambda g: g.screen == "power", 6, "power menu")
        except RuntimeError:
            raise RuntimeError("restart: power menu did not open after one Cross; aborted (no re-press)")
        # Move focus onto Restart, recognised by its expanded description ("restart your PS5"):
        # the focus outline is unreliable here, but only the focused row shows its description,
        # which OCRs cleanly. Restart is the bottom item, so press Down until it appears.
        for _ in range(4):
            if "restart your" in f.low:
                break
            before = f
            f = self.act("down", lambda g: g.low != before.low, "power menu down", timeout=4)
        # Hard gate: the focused description MUST be Restart's and never Turn Off's, or abort
        # without pressing Cross -- a wrong press here powers the console off.
        if "restart your" not in f.low or "turn off your" in f.low or "unplug" in f.low:
            self.act("circle", lambda g: g.screen != "power", "cancel power menu")
            raise RuntimeError("restart: could not confirm Restart focused (text: %s); aborted"
                               % f.low[:120])
        log("restart: confirming Restart PS5")
        self.pad.press("cross")
        # The console goes down, then comes back to press-PS / picker / home. HDMI may drop
        # (no signal) mid-reboot, so tolerate capture errors while polling.
        deadline = time.monotonic() + 240
        time.sleep(20)
        while time.monotonic() < deadline:
            try:
                g = self.shot()
                if g.screen in ("press_ps", "picker", "home"):
                    log("restart: back up at %s" % g.screen)
                    return self.to_home(user)
            except (RuntimeError, OSError) as exc:
                log("restart: waiting (%s)" % str(exc)[:60])
            time.sleep(6)
        raise RuntimeError("console did not come back within 240 s after restart")

    def _select_tab(self, f, tab):
        """Switch the home top tabs (Games <-> Media) and return the home frame on that tab.

        Mechanics (verified live): the tabs sit at the top-left in a fixed order (Games,
        Media). Up from the tile row moves the cursor onto a tab; left/right toggles the
        cursor between the two (the view does NOT change on hover); Cross activates the
        cursor's tab -- which turns bright white and drops focus onto its first tile. The
        active tab is detectable by brightness (_tab_active); the cursor is a dim outline.
        """
        want = tab.lower()
        foc = _home_focus(f)
        if foc and center(foc)[1] < f.h * 0.13:   # top-bar icons focused: drop to the tiles
            f = self.act("down", lambda g: (_home_focus(g) or {"box": [0, 0, 0, 0]})["box"][1] > g.h * 0.2, "tile row")
        act = _tab_active(f)
        if act and want in act["text"].lower():
            return f   # already on that tab
        # Up to the tab row, left to Games (leftmost), then right onto Media if wanted.
        self.pad.press("up")
        time.sleep(self.settle_s)
        self.pad.press("left")
        time.sleep(0.4)
        if want != "games":
            self.pad.press("right")
            time.sleep(0.4)
        self.pad.press("cross")   # activate: the wanted tab turns bright and focuses its first tile
        # Confirm via the active (bright) tab. The dim tab label is sometimes dropped by OCR,
        # and shot() would keep returning that one cached frame, so force a fresh read each try.
        # If the tabs stay unread, proceed anyway: _walk_tiles only finds the app on the right
        # tab, so a failed switch surfaces there rather than stalling here.
        for _ in range(6):
            self.last = None
            g = self.shot()
            act = _tab_active(g)
            if act and want in act["text"].lower():
                log("tab: %r active" % tab)
                return g
            time.sleep(1.0)
        log("tab: %r not confirmed via OCR; continuing (walk will verify)" % tab)
        return g

    def _walk_tiles(self, f, wanted, launch, label, start=("play game",)):
        """Walk the home tile row to the tile matching any of `wanted`, optionally launch it.

        Launch is Cross on the focused tile; port-waiting and any reopen-retry are the
        caller's job (see to_game / to_app).
        """
        foc = _home_focus(f)
        if foc and center(foc)[1] < f.h * 0.13:   # top bar focused: drop back to the tiles
            f = self.act("down", lambda g: (_home_focus(g) or {"box": [0, 0, 0, 0]})["box"][1] > g.h * 0.2, "tile row")
        way, ends, seen = "right", 0, []
        for _ in range(60):
            foc = _home_focus(f)
            text = foc["text"] if foc else ""
            seen.append(text)
            if any(w in text.lower() for w in wanted):
                break
            before = f
            try:
                f = self.act(way, lambda g: _home_focus(g) != foc or not similar(g.img, before.img, 2.0),
                             "tile move", timeout=3, retry=way == "right")
                # Game/App Library closes the row on the right.
                end_text = (_home_focus(f) or {}).get("text", "").lower()
                at_end = "game library" in end_text or "app library" in end_text
            except RuntimeError:
                at_end = True   # no move: the leftmost tile
            if at_end:
                ends += 1
                if ends == 2:
                    raise RuntimeError("%s not in the tile row (saw %s)" % (label, [s for s in seen if s]))
                way = "left" if way == "right" else "right"
        else:
            raise RuntimeError("%s not found" % label)
        log("tile: %r focused" % text)
        if launch:
            # Prefer confirming the launch button ("Play Game"/"Start"/...), but it animates
            # in ~1s after focus and the Media "Start" pill is low-contrast (OCR misses it),
            # so fall back to the matched tile still being focused before giving up.
            if start and not any(f.has(s) for s in start):
                time.sleep(1.0)
                f = self.shot()
            foc = _home_focus(f)
            on_tile = bool(foc and any(w in foc["text"].lower() for w in wanted))
            if not (on_tile or (start and any(f.has(s) for s in start))):
                raise RuntimeError("%s focused but no start button (%s)" % (label, f.path))
            log("tile: Cross on %s" % label)
            self.pad.press("cross")
            time.sleep(5)
            f = self.shot()
        return f

    def close_game(self):
        f = self.shot()
        if f.screen != "control_center":
            f = self.act("ps", lambda g: g.screen == "control_center", "control center")
        # The running game's dock card reads "Switcher" when focused.
        f = self.act("down", lambda g: True, "dock focus")
        for _ in range(8):
            if f.has("switcher"):
                break
            f = self.act("right", lambda g: g.text != f.text, "dock move")
        f = self.act("cross", lambda g: g.text != f.text, "switcher card")
        f = self.act("options", lambda g: g.screen == "game_menu", "game menu")
        f = self.select_row(f, "Close Game")
        self.pad.press("cross")
        return self.wait(lambda g: g.screen not in ("closing", "game_menu"), 30, "game closed")


def _port_open(ip, port):
    try:
        socket.create_connection((ip, port), timeout=1.5).close()
        return True
    except OSError:
        return False


def wait_port(ip, port, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open(ip, port):
            return True
        time.sleep(2)
    return False


