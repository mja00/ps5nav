"""Client side of the OCR daemon (ps5nav.ocrd), plus the HDMI frame grab.

Two OCR backends (CONFIG.ocr_backend): "tesseract" runs the local tesseract binary (fast,
reliable for the Latin PS5 UI at 1080p, no daemon); "model" posts frames to the ps5ocr
daemon (slower, but reads non-Latin tiles e.g. Japanese game titles).
"""
import csv
import io
import json
import os
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

from PIL import Image

from .config import CONFIG
from .util import log

UNIT = "ps5ocr"


def grab_hdmi():
    if not CONFIG.hdmi_url:
        raise RuntimeError("hdmi_url is not set (see ps5nav.config)")
    with urllib.request.urlopen(CONFIG.hdmi_url, timeout=10) as resp:
        return resp.read()


def ocrd_up():
    try:
        with urllib.request.urlopen(CONFIG.ocr_url + "/health", timeout=2) as r:
            return json.load(r).get("ok", False)
    except (OSError, ValueError):
        return False


def ocrd_start(wait=90):
    """Start the daemon as a systemd user unit (memory-capped) unless it already answers."""
    if CONFIG.ocr_backend == "tesseract":
        return True   # no daemon needed; OCR runs in-process via the tesseract binary
    if ocrd_up():
        return True
    subprocess.run(["systemctl", "--user", "reset-failed", UNIT], capture_output=True)
    # Cgroup cap: the model is ~7 GB; a runaway load must not take the desktop down.
    subprocess.run(["systemd-run", "--user", "--unit=" + UNIT, "-p", "MemoryMax=16G", "-p", "MemorySwapMax=0",
                    "-E", "HF_HUB_OFFLINE=1", CONFIG.ocr_python, "-m", "ps5nav.ocrd"], capture_output=True)
    log("ocrd: starting the %s unit" % UNIT)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if ocrd_up():
            return True
        state = subprocess.run(["systemctl", "--user", "is-active", UNIT], capture_output=True, text=True).stdout.strip()
        if state not in ("active", "activating"):
            log("ocrd: unit %s; journalctl --user -u %s" % (state, UNIT))
            return False
        time.sleep(1)
    return False


def ocrd_stop():
    return subprocess.run(["systemctl", "--user", "stop", UNIT]).returncode


def _tesseract_blocks(img, off):
    """Run tesseract on a PIL image, return line-level blocks with boxes offset by `off`."""
    with tempfile.TemporaryDirectory() as d:
        img.save(os.path.join(d, "in.png"))
        env = dict(os.environ, TESSDATA_PREFIX=str(CONFIG.tessdata_dir))
        subprocess.run(["tesseract", os.path.join(d, "in.png"), os.path.join(d, "out"),
                        "--psm", "11", "-l", CONFIG.ocr_lang, "-c", "tessedit_create_tsv=1"],
                       env=env, capture_output=True, check=True)
        with open(os.path.join(d, "out.tsv")) as fh:
            rows = list(csv.reader(fh, delimiter="\t"))
    lines = {}
    for r in rows[1:]:
        if len(r) < 12 or r[0] != "5":   # level 5 = word
            continue
        try:
            conf = float(r[10])
        except ValueError:
            continue
        text = r[11].strip()
        if conf < 40 or not text:
            continue
        left, top, w, h = int(r[6]), int(r[7]), int(r[8]), int(r[9])
        lines.setdefault((r[2], r[3], r[4]), []).append((left, top, left + w, top + h, text))
    blocks = []
    for words in lines.values():
        words.sort(key=lambda z: z[0])
        xs0, ys0 = min(z[0] for z in words), min(z[1] for z in words)
        xs1, ys1 = max(z[2] for z in words), max(z[3] for z in words)
        blocks.append({"text": " ".join(z[4] for z in words), "type": "text",
                       "box": [xs0 + off[0], ys0 + off[1], xs1 + off[0], ys1 + off[1]]})
    return blocks


def ocr_tesseract(data, crop=None, binarize=False):
    img = Image.open(io.BytesIO(data)).convert("L")
    off = (0, 0)
    if crop:
        x0, y0, x1, y1 = (int(v) for v in crop)
        img = img.crop((x0, y0, x1, y1))
        off = (x0, y0)
    if binarize:
        img = img.point(lambda p: 255 if p > 140 else 0)
    return _tesseract_blocks(img, off)


def ocr_model(data, crop=None, binarize=False):
    if CONFIG.ocr_backend == "tesseract":
        return ocr_tesseract(data, crop, binarize)
    q = {}
    if crop:
        q["crop"] = ",".join(str(int(v)) for v in crop)
    if binarize:
        q["bin"] = "1"
    url = CONFIG.ocr_url + "/ocr" + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.load(r)
    if not res.get("ok"):
        raise RuntimeError("ocrd: %s" % res.get("error"))
    return res["blocks"]


def region_text(data, box, binarize=True):
    """Model OCR of one region of a frame (binarised: light text on art reads as print)."""
    return [b for b in ocr_model(data, crop=tuple(int(v) for v in box), binarize=binarize)
            if b["type"] != "image" and sum(c.isalpha() for c in b["text"]) >= 2]
