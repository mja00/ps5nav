"""The screen table: how each console screen is recognised and where its focus is.

To teach ps5nav a new screen, add an entry to SCREENS: a test on the frame (first
match wins), optionally a focus finder and "labels" bands to re-read (a list of
1280x720 boxes, or a function of the frame returning one).
"""
import re

from PIL import ImageStat

from .frame import Frame
from .ocr import ocr_model, region_text
from .util import center

ERROR_CODE = re.compile(r"\b[A-Z]{2,3}-\d{5,6}-\d\b")

def _picker_focus(f):
    # "Options" sits under the focused user's name.
    opts = f.find("Options", (0, f.h * 0.6, f.w, f.h * 0.8))
    if not opts:
        return None
    ox = center(opts[0])[0]
    names = [b for b in f.blocks if f.h * 0.61 < center(b)[1] < f.h * 0.71 and abs(center(b)[0] - ox) < 120]
    return max(names, key=lambda b: len(b["text"])) if names else None


def _home_focus(f):
    # Focused tile: label just under the tile row (game name, "Welcome", "Game Library"...).
    # The top bar puts its label ("Search", "Settings", user name) under the focused icon.
    # Only the band reads count ("label" blocks, see SCREENS["home"]["labels"]): the
    # full-frame read of a game's art backdrop can hallucinate text at the same height.
    def band(y0, y1):
        return [b for b in f.blocks if b["type"] == "label" and y0 * f.h / 720 <= center(b)[1] <= y1 * f.h / 720
                and sum(c.isalpha() for c in b["text"]) >= 3]
    # The top-bar band is usually empty, and the model then sometimes invents text (dates,
    # LaTeX) at its lower edge. Real labels ("Search", "Settings", the user) are plain words
    # centred at y ~75.
    top = [b for b in band(64, 86) if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{2,30}", b["text"])]
    if top:
        return top[0]
    row = band(160, 200)
    return max(row, key=lambda b: len(b["text"])) if row else None


def _tab_active(f):
    """The active home top tab (Games/Media) as a block, or None.

    The tabs sit at the top-left; the active one is drawn bright white, the other dim grey
    (the cursor, separately, wears an outline box). OCR gives both, so pick the brighter
    label box. The brightness gap (white vs grey glyphs) is wide; verified on live frames.
    """
    tabs = [b for b in f.blocks if b["text"].strip().lower() in ("games", "media")
            and center(b)[1] < f.h * 0.13 and center(b)[0] < f.w * 0.45]
    if not tabs:
        return None
    px = f.img.load()

    def bright(b):
        x0, y0, x1, y1 = (int(v) for v in b["box"])
        xs = range(max(0, x0), min(f.w, x1), 2)
        ys = range(max(0, y0), min(f.h, y1), 2)
        n = len(xs) * len(ys) or 1
        return sum(px[x, y] for x in xs for y in ys) / n

    return max(tabs, key=bright)


def _dock_label(f):
    # The focused dock icon's name sits above it ("Home", "Power", a game); read from the
    # band over the ring found in pixels (SCREENS["control_center"]["labels"]).
    lab = [b for b in f.blocks if b["type"] == "label"]
    return lab[0] if lab else None


def _dock_label_band(f):
    x = f.dock_focus_x()
    return [] if x is None else [(x - 90, 618, x + 90, 650)]


def _cc_focus(f):
    return _dock_label(f) or f.focused_row(region=(0, f.h * 0.4, f.w, f.h * 0.85))


SCREENS = {
    # name: test (first match wins, order matters), optional focus finder
    "control_center": {"test": lambda f: f.dock_visible(), "focus": _cc_focus,
                       "labels": _dock_label_band},
    "press_ps": {"test": lambda f: f.has("ps button") and f.has("controller")},
    "picker": {"test": lambda f: f.has("using this controller"), "focus": _picker_focus},
    "crash_report": {"test": lambda f: f.has("error has occurred") or f.has("report this")},
    # System error dialogs carry a code like WV-109144-9 / CE-108255-1 and an OK button.
    "error_dialog": {"test": lambda f: bool(ERROR_CODE.search(f.text)), "focus": lambda f: ERROR_CODE.search(f.text).group(0)},
    "power": {"test": lambda f: f.has("rest mode") and f.has("turn off")},
    "closing": {"test": lambda f: f.has("closing")},
    "game_menu": {"test": lambda f: f.has("close game") and f.has("resume")},
    "guide": {"test": lambda f: f.has("guide and tips") and (f.has("user's guide") or f.has("health and safety"))},
    "settings": {"test": lambda f: bool(f.find("Settings", (0, 0, f.w * 0.3, f.h * 0.2)))
                 and f.count("network", "system", "storage", "sound", "users and accounts", "accessib", "guide") >= 3},
    # "labels": bands (1280x720 units) of captions the model treats as part of the art and
    # skips; read_frame re-reads them binarised. Home: top-bar label, tile label.
    # Before game_hub: a focused tile whose panel failed to load also says "Can't load".
    "home": {"test": lambda f: bool(f.find("Games", (0, 0, f.w * 0.2, f.h * 0.12))) and bool(f.find("Media", (0, 0, f.w * 0.3, f.h * 0.12))),
             "labels": [(760, 58, 1280, 94), (232, 160, 1180, 200)], "badge": (236, 163, 292, 189),
             "focus": _home_focus},
    "game_hub": {"test": lambda f: f.has("compare trophies") or (f.has("can't load") and f.has("try again"))},
    # Browser views (the User's Guide is WebKit): footer "Reload  L3/R3 Zoom".
    "webview": {"test": lambda f: f.has("reload") and f.has("zoom")},
    # Any page with a heading top-left; the model tags it "title" or "header".
    "settings_page": {"test": lambda f: any(b["type"] in ("title", "header") and center(b)[1] < f.h * 0.15
                                            and center(b)[0] < f.w * 0.3 for b in f.blocks)},
}


def badge(img, box):
    """PS4/PS5 platform badge in box (1280x720 units), from pixels; None if absent.

    The model misreads the stylised logo (P/14, 314, P/FS). The badge's shape is fixed:
    PS5 = white box (white rows above and below the glyphs), PS4 = black box (black rows
    above and below, grey glyphs between). A plain label has text in those rows.
    """
    sx, sy = img.width / 1280, img.height / 720
    x0, x1 = (box[0] + 6) * sx, (box[2] - 8) * sx

    def rows(y0, y1):
        return ImageStat.Stat(img.crop((int(x0), int(y0 * sy), int(x1), int(y1 * sy)))).mean[0]

    above, glyphs, below = rows(165, 171), rows(172, 179), rows(179, 186)
    if above > 230 and below > 230:
        return "PS5"
    if above < 12 and below < 12 and glyphs > 30:
        return "PS4"
    return None


def read_frame(data, path, img):
    """Full-frame model read, plus the screen's label bands read as binarised crops."""
    pre = Frame(data, path, img, [])
    if pre.screen == "control_center":
        # Recognised from pixels alone. Reading the whole frame also reads the dimmed page
        # underneath (10-20 s); only the cards row (y 230-612) matters.
        blocks = ocr_model(data, crop=(0, int(230 * pre.h / 720), pre.w, int(612 * pre.h / 720)))
    else:
        blocks = ocr_model(data)
    frame = Frame(data, path, img, blocks)
    spec = SCREENS.get(frame.screen, {})
    bands = spec.get("labels")
    if callable(bands):
        bands = bands(frame)
    if not bands:
        return frame
    sx, sy = frame.w / 1280, frame.h / 720
    # Tile labels may start with a PS4/PS5 badge; binarised it reads as noise ("PIE").
    platform = badge(img, spec["badge"]) if spec.get("badge") else None
    for x0, y0, x1, y1 in bands:
        if platform and y0 <= spec["badge"][1] <= y1:
            x0 = spec["badge"][2] + 2   # label text starts after the badge
        blocks = blocks + [dict(b, type="label") for b in region_text(data, (x0 * sx, y0 * sy, x1 * sx, y1 * sy))]
    frame = Frame(data, path, img, blocks)
    frame.platform = platform
    return frame


def classify(f):
    for name, spec in SCREENS.items():
        if spec["test"](f):
            return name
    return "unknown"


