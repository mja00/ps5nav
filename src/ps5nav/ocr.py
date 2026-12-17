"""Client side of the OCR daemon (ps5nav.ocrd), plus the HDMI frame grab."""
import json
import subprocess
import time
import urllib.parse
import urllib.request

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


def ocr_model(data, crop=None, binarize=False):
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
