"""Small shared helpers: logging and box/image geometry."""
import sys
import time

from PIL import ImageChops, ImageStat

T0 = time.monotonic()


def log(msg):
    print("[%5.1fs] %s" % (time.monotonic() - T0, msg), file=sys.stderr, flush=True)


def center(b):
    x0, y0, x1, y1 = b["box"]
    return (x0 + x1) / 2, (y0 + y1) / 2


def similar(a, b, tol=1.5):
    """Mean absolute grey difference on 160x90 thumbnails below tol (0..255)."""
    if a is None or b is None:
        return False
    ta = a.resize((160, 90))
    tb = b.resize((160, 90))
    return ImageStat.Stat(ImageChops.difference(ta, tb)).mean[0] < tol
