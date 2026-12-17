"""One captured frame: OCR blocks in frame pixels, plus pixel tests for focus and the dock."""
from .util import center

JUNK = {"[non-text]", "[unreadable]", "q"}


class Frame:
    """One screen capture: OCR text blocks (pixel boxes) plus focus heuristics."""

    def __init__(self, data, path, img, blocks):
        self.data, self.path, self.img = data, path, img
        self.platform = None   # PS4/PS5 badge on the focused home tile
        self.w, self.h = img.size
        self.blocks = [b for b in blocks if b.get("text") and b["text"].strip().lower() not in JUNK]
        for b in self.blocks:
            b["text"] = " ".join(b["text"].split())
        self.text = " | ".join(b["text"] for b in self.blocks)
        self.low = self.text.lower()
        from .screens import classify   # screens builds on Frame; import late to avoid a cycle
        self.screen = classify(self)

    def has(self, *needles):
        return all(n.lower() in self.low for n in needles)

    def count(self, *needles):
        """How many needles appear: lets a screen test survive an OCR typo in one label."""
        return sum(n.lower() in self.low for n in needles)

    def find(self, needle, region=None):
        """Blocks whose text contains needle; region = (x0, y0, x1, y1) filters by box centre."""
        out = []
        for b in self.blocks:
            if needle.lower() not in b["text"].lower():
                continue
            cx, cy = center(b)
            if region and not (region[0] <= cx <= region[2] and region[1] <= cy <= region[3]):
                continue
            out.append(b)
        return out

    def _col(self, x, cy):
        # 5th-darkest pixel of a 33px column: high only when the column is bright nearly throughout.
        ys = range(max(0, cy - 16), min(self.h, cy + 17))
        return sorted(self.img.getpixel((x, y)) for y in ys)[4]

    def outline_score(self, b, reach=70):
        """Focus ring: a bright vertical edge left of the row text whose top border runs right.

        The edge alone is not enough: row icons and the right edge of a neighbouring
        pane's focus box are edges too, but have no border line heading right.
        """
        x0 = b["box"][0]
        cy = int(center(b)[1])
        xs = range(max(4, x0 - reach), max(5, x0 - 4))
        edges = sorted(((self._col(x, cy) - self._col(x - 4, cy), x) for x in xs), reverse=True)[:3]
        return max((score for score, x in edges if score > 0 and self._top_border(x, cy)), default=0)

    def _top_border(self, x, cy):
        """A bright horizontal line 8-60 px right of x, 12-45 px above the text centre."""
        px = self.img.load()
        seg = range(x + 8, min(self.w, x + 60), 2)
        if len(seg) < 10:
            return False

        def row(y):
            return sorted(px[i, y] for i in seg)[len(seg) // 2]
        return any(row(y) - max(row(y - 4), row(y + 4)) >= 12 for y in range(max(4, cy - 45), cy - 11))

    def focused_row(self, region=None):
        """The list row wearing the focus outline, or None.

        The outline pulses (edge contrast 15..120 on HDMI frames), so the row must beat
        the runner-up clearly rather than clear a fixed bar.
        """
        # Skip the page heading by position: the model tags some list rows "title" too.
        cands = [b for b in self.blocks if len(b["text"]) > 2 and center(b)[1] > self.h * 0.15]
        if region:
            cands = [b for b in cands if region[0] <= center(b)[0] <= region[2] and region[1] <= center(b)[1] <= region[3]]
        if not cands:
            return None
        scored = sorted(((self.outline_score(b), center(b)[1], i) for i, b in enumerate(cands)),
                        key=lambda s: (-s[0], s[1]))
        best, _, bi = scored[0]
        anchor = cands[bi]

        def same_row(b):
            # A focused row's name and description lines share one outline and left edge.
            return abs(b["box"][0] - anchor["box"][0]) <= 6 and abs(center(b)[1] - center(anchor)[1]) < 45

        runner = max((s for s, _, i in scored[1:] if not same_row(cands[i])), default=0)
        if best < 12 or best < 2.5 * runner + 5:
            return None
        return min((b for b in cands if same_row(b)), key=lambda b: center(b)[1])   # the name line

    def dock_focus_x(self):
        """x (1280 units) of the focused dock icon, or None: the focused icon wears a white
        ring whose top is a short bright run at y ~656-659; no other dock pixel gets that bright."""
        sx, sy = self.w / 1280, self.h / 720
        px = self.img.load()
        y = int(658 * sy)
        start = None
        for x in range(int(180 * sx), int(1110 * sx)):
            if px[x, y] > 200 and start is None:
                start = x
            elif px[x, y] <= 200 and start is not None:
                if 8 * sx <= x - start <= 40 * sx:
                    return (start + x) / 2 / sx
                start = None
        return None

    def dock_visible(self):
        """Control-center dock: a wide row of grey icons (y ~668-684) on an otherwise black band.

        Pixel test, not OCR: the dock has no text, and the control center overlays whatever
        screen was showing, so that screen's text is still readable underneath.
        """
        sy = self.h / 720
        xs = range(int(230 * self.w / 1280), int(1050 * self.w / 1280), 2)
        px = self.img.load()

        def colmax(x, y0, y1):
            return max(px[x, y] for y in range(int(y0 * sy), int(y1 * sy)))

        lit = [colmax(x, 660, 692) > 100 for x in xs]
        starts = [xs[i] for i in range(1, len(lit)) if lit[i] and not lit[i - 1]]
        dark_above = sum(colmax(x, 644, 656) < 45 for x in xs) / len(xs)
        dark_below = sum(colmax(x, 698, 716) < 45 for x in xs) / len(xs)
        return (len(starts) >= 8 and starts[-1] - starts[0] >= 600 * self.w / 1280
                and dark_above >= 0.9 and dark_below >= 0.95)

    def focus(self):
        """Best guess at what is focused on this screen, as text."""
        from .screens import SCREENS
        f = SCREENS.get(self.screen, {}).get("focus")
        b = f(self) if f else self.focused_row()
        return b["text"] if isinstance(b, dict) else b


