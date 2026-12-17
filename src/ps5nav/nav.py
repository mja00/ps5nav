"""Closed-loop walking: press, wait for the picture to settle, OCR, check the effect."""
import io
import socket
import time

from PIL import Image

from .config import CONFIG
from .ocr import grab_hdmi, ocrd_start
from .pad import Pad
from .screens import _dock_label, _home_focus, _picker_focus, read_frame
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
        foc = _home_focus(f)
        if foc and center(foc)[1] < f.h * 0.13:   # top bar focused: drop back to the tiles
            f = self.act("down", lambda g: (_home_focus(g) or {"box": [0, 0, 0, 0]})["box"][1] > g.h * 0.2, "tile row")
        wanted = [name.lower()] + [a.lower() for a in CONFIG.game_aliases.get(name.lower(), ())]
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
                # Game Library closes the row on the right.
                at_end = "game library" in (_home_focus(f) or {}).get("text", "").lower()
            except RuntimeError:
                at_end = True   # no move: the leftmost tile
            if at_end:
                ends += 1
                if ends == 2:
                    raise RuntimeError("game %r not in the tile row (saw %s)" % (name, [s for s in seen if s]))
                way = "left" if way == "right" else "right"
        else:
            raise RuntimeError("game %r not found" % name)
        log("game: %r focused" % text)
        if launch:
            if not f.has("play game"):
                raise RuntimeError("%r focused but no Play Game button (%s)" % (text, f.path))
            log("game: Cross on %s" % name)
            self.pad.press("cross")
            if port:
                if not CONFIG.console_ip:
                    raise RuntimeError("console_ip is not set; needed to wait for port %d" % port)
                if not wait_port(CONFIG.console_ip, port, 90):
                    raise RuntimeError("%s:%d did not open within 90 s" % (CONFIG.console_ip, port))
                log("%s:%d open" % (CONFIG.console_ip, port))
            else:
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


def wait_port(ip, port, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection((ip, port), timeout=1.5).close()
            return True
        except OSError:
            time.sleep(2)
    return False


