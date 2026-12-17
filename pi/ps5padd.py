#!/usr/bin/env python3
"""PS5 wired controller over a Linux USB gadget (Pi Zero W, dwc2 peripheral).

Presents the third-party "P5General" identity (2B81:0101) that GP2040-CE uses
when no auth dongle is attached, via FunctionFS so every ep0 request is ours to
answer and log. The descriptors and feature 0x03 come from GP2040-CE (MIT,
https://github.com/OpenStickCommunity/GP2040-CE). The console accepts it as a
controller; without a signing dongle it stops taking input ~150 s after
enumeration, so input commands re-enumerate first when it is older than that.

Control: JSON lines on TCP (default :9555):
    {"cmd": "press", "args": ["cross"]}   -> {"ok": true, "result": "..."}
Verbs: press, hold, tap, dpad, stick, down, up, release, replug, status.
Run as root (configfs, mount, UDC bind). No third-party Python modules.
"""
import errno
import json
import os
import socketserver
import struct
import subprocess
import sys
import threading
import time
import zlib

GADGET = "/sys/kernel/config/usb_gadget/ps5pad"
FFS_NAME = "pad"
FFS_MOUNT = "/dev/ffs-pad"

VID, PID, BCD_DEVICE = 0x2B81, 0x0101, 0x0001
MANUFACTURER, PRODUCT = "Activtor", "P5General"

# HID report descriptor of the P5General (GP2040-CE ps5tp_report_descriptor).
REPORT_DESC = bytes([
    0x05, 0x01, 0x09, 0x05, 0xA1, 0x01, 0x85, 0x01, 0x09, 0x30, 0x09, 0x31,
    0x09, 0x32, 0x09, 0x35, 0x09, 0x33, 0x09, 0x34, 0x15, 0x00, 0x26, 0xFF,
    0x00, 0x75, 0x08, 0x95, 0x06, 0x81, 0x02, 0x06, 0x00, 0xFF, 0x09, 0x20,
    0x95, 0x01, 0x81, 0x02, 0x05, 0x01, 0x09, 0x39, 0x15, 0x00, 0x25, 0x07,
    0x35, 0x00, 0x46, 0x3B, 0x01, 0x65, 0x14, 0x75, 0x04, 0x95, 0x01, 0x81,
    0x42, 0x65, 0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x0E, 0x15, 0x00, 0x25,
    0x01, 0x75, 0x01, 0x95, 0x0E, 0x81, 0x02, 0x06, 0x00, 0xFF, 0x09, 0x21,
    0x95, 0x0E, 0x81, 0x02, 0x06, 0x00, 0xFF, 0x09, 0x22, 0x15, 0x00, 0x26,
    0xFF, 0x00, 0x75, 0x08, 0x95, 0x34, 0x81, 0x02, 0x85, 0x02, 0x09, 0x23,
    0x95, 0x2F, 0x91, 0x02, 0x85, 0x03, 0x0A, 0x21, 0x28, 0x95, 0x2F, 0xB1,
    0x02, 0x06, 0x80, 0xFF, 0x85, 0xE0, 0x09, 0x57, 0x95, 0x02, 0xB1, 0x02,
    0xC0, 0x06, 0xF0, 0xFF, 0x09, 0x40, 0xA1, 0x01, 0x85, 0xF0, 0x09, 0x47,
    0x95, 0x3F, 0xB1, 0x02, 0x85, 0xF1, 0x09, 0x48, 0x95, 0x3F, 0xB1, 0x02,
    0x85, 0xF2, 0x09, 0x49, 0x95, 0x0F, 0xB1, 0x02, 0xC0,
])
assert len(REPORT_DESC) == 165

# Feature 0x03 controller definition (PS4ControllerConfig layout), report ID stripped.
FEATURE_03 = bytes([
    0x21, 0x28, 0x03, 0xC3, 0x00, 0x2C, 0x56,
    0x01, 0x00, 0xD0, 0x07, 0x00, 0x80, 0x04, 0x00,
    0x00, 0x80, 0x0D, 0x0D, 0x84, 0x00, 0x00, 0x00,
]) + bytes(24)

AUTH_NOT_READY, AUTH_REFRESH_NOT_READY = 0x11, 0x02

HID_DESC = struct.pack("<BBHBBBH", 9, 0x21, 0x0111, 0, 1, 0x22, len(REPORT_DESC))

# FunctionFS ABI (include/uapi/linux/usb/functionfs.h)
DESC_MAGIC_V2, STR_MAGIC = 3, 2
HAS_FS, HAS_HS = 1, 2
EV_NAMES = {0: "BIND", 1: "UNBIND", 2: "ENABLE", 3: "DISABLE", 4: "SETUP",
            5: "SUSPEND", 6: "RESUME"}
EV_ENABLE, EV_DISABLE, EV_SETUP, EV_UNBIND = 2, 3, 4, 1

# Report byte 8: dpad nibble + face buttons; byte 9: shoulders/menu; byte 10: PS/touchpad.
BUTTONS = {
    "square": (8, 0x10), "x": (8, 0x10),
    "cross": (8, 0x20), "a": (8, 0x20),
    "circle": (8, 0x40), "b": (8, 0x40),
    "triangle": (8, 0x80), "y": (8, 0x80),
    "l1": (9, 0x01), "r1": (9, 0x02), "l2": (9, 0x04), "r2": (9, 0x08),
    "share": (9, 0x10), "create": (9, 0x10), "select": (9, 0x10), "back": (9, 0x10),
    "options": (9, 0x20), "start": (9, 0x20),
    "l3": (9, 0x40), "r3": (9, 0x80),
    "ps": (10, 0x01), "guide": (10, 0x01),
    "touchpad": (10, 0x02),
}
HAT = {"up": 0, "upright": 1, "right": 2, "downright": 3, "down": 4,
       "downleft": 5, "left": 6, "upleft": 7}
HAT_NONE = 0x0F
AXES = {"left_x": 1, "left_y": 2, "right_x": 3, "right_y": 4, "l2": 5, "r2": 6}

REPORT_INTERVAL = 0.004   # GP2040-CE streams unchanged reports at least this often
# The console stops taking this pad's input ~155-170s after enumeration (no
# auth signer). Input commands re-enumerate first once it is older than this.
REFRESH_AFTER_S = float(os.environ.get("PS5PAD_REFRESH_S", "140"))
INPUT_CMDS = ("press", "hold", "down", "tap", "dpad", "stick")


def log(msg):
    print("%.3f %s" % (time.monotonic(), msg), flush=True)


def write_attr(path, value):
    with open(path, "w") as f:
        f.write(value)


class Pad:
    """Controller state plus the console-facing protocol state."""

    def __init__(self):
        self.lock = threading.Lock()
        self.buttons = {8: 0, 9: 0, 10: 0}
        self.hat = HAT_NONE
        self.axes = {1: 0x80, 2: 0x80, 3: 0x80, 4: 0x80, 5: 0, 6: 0}
        self.seq = 0
        self.frame_id = 0
        self.auth_type = 0
        self.enabled = threading.Event()
        self.enabled_at = None
        self.stats = {"setup": 0, "auth_pages": 0, "f2_polls": 0, "out_reports": 0,
                      "in_reports": 0, "enables": 0, "stalls": 0}
        self.last_out = b""
        self.udc = None
        self.replug_lock = threading.Lock()
        self.auto_replugs = 0

    def report(self):
        r = bytearray(64)
        with self.lock:
            r[0] = 0x01
            for off, val in self.axes.items():
                r[off] = val
            # Analog triggers follow the digital L2/R2 bits unless set explicitly.
            if self.buttons[9] & 0x04 and r[5] == 0:
                r[5] = 0xFF
            if self.buttons[9] & 0x08 and r[6] == 0:
                r[6] = 0xFF
            r[7] = self.seq
            self.seq = (self.seq + 1) & 0xFF
            r[8] = (self.hat & 0x0F) | self.buttons[8]
            r[9] = self.buttons[9]
            r[10] = self.buttons[10]
        r[30:32] = b"\x1a\x00"
        # Two touch points, both lifted (bit 7), parked mid-pad like GP2040-CE.
        x, y = 960, 471
        point = bytes([0x80, x & 0xFF, ((x >> 8) & 0x0F) | ((y & 0x0F) << 4), y >> 4])
        r[32:40] = point + point
        return bytes(r)

    def set_button(self, name, down):
        off, bit = BUTTONS[name]
        with self.lock:
            if down:
                self.buttons[off] |= bit
            else:
                self.buttons[off] &= ~bit

    def set_hat(self, value):
        with self.lock:
            self.hat = value

    def neutral(self):
        with self.lock:
            self.buttons = {8: 0, 9: 0, 10: 0}
            self.hat = HAT_NONE
            self.axes = {1: 0x80, 2: 0x80, 3: 0x80, 4: 0x80, 5: 0, 6: 0}

    def feature(self, report_id):
        """GET_REPORT(feature) payload including the report ID, or None to stall."""
        if report_id == 0x03:
            return b"\x03" + FEATURE_03
        if report_id == 0xF2:
            # No signer: say "still signing" so the console keeps polling.
            body = bytearray(15)
            body[1] = self.frame_id
            body[2] = AUTH_REFRESH_NOT_READY if self.auth_type == 0x03 else AUTH_NOT_READY
            crc = zlib.crc32(bytes([0xF2]) + bytes(body[:11]))
            body[11:15] = struct.pack("<I", crc)
            self.stats["f2_polls"] += 1
            return b"\xf2" + bytes(body)
        return None


def descriptors():
    def iface_set(in_interval, out_interval):
        return [
            struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 2, 3, 0, 0, 0),
            HID_DESC,
            struct.pack("<BBBBHB", 7, 5, 0x81, 3, 64, in_interval),
            struct.pack("<BBBBHB", 7, 5, 0x02, 3, 64, out_interval),
        ]
    fs = iface_set(1, 6)       # full speed: ms
    hs = iface_set(4, 6)       # high speed: 2^(n-1) microframes -> 1 ms / 4 ms
    body = b"".join(fs) + b"".join(hs)
    head = struct.pack("<IIIII", DESC_MAGIC_V2, 20 + len(body), HAS_FS | HAS_HS, len(fs), len(hs))
    return head + body


def strings():
    return struct.pack("<IIII", STR_MAGIC, 16, 0, 0)


def find_udc():
    udcs = os.listdir("/sys/class/udc")
    if not udcs:
        sys.exit("no UDC: dtoverlay=dwc2,dr_mode=peripheral missing from config.txt")
    return udcs[0]


def teardown_gadget():
    if not os.path.isdir(GADGET):
        return
    try:
        write_attr(GADGET + "/UDC", "\n")
    except OSError:
        pass
    link = GADGET + "/configs/c.1/ffs." + FFS_NAME
    if os.path.islink(link):
        os.unlink(link)
    subprocess.run(["umount", FFS_MOUNT], stderr=subprocess.DEVNULL)
    for path in (GADGET + "/configs/c.1/strings/0x409", GADGET + "/configs/c.1",
                 GADGET + "/functions/ffs." + FFS_NAME, GADGET + "/strings/0x409", GADGET):
        if os.path.isdir(path):
            os.rmdir(path)


def setup_gadget():
    # modules-load.d normally has these in already; skip two process spawns then.
    if not os.path.isdir("/sys/kernel/config/usb_gadget") or not os.path.isdir("/sys/module/usb_f_fs"):
        for mod in ("libcomposite", "usb_f_fs"):
            subprocess.run(["modprobe", mod], check=True)
    teardown_gadget()
    os.makedirs(GADGET)
    write_attr(GADGET + "/idVendor", "0x%04x" % VID)
    write_attr(GADGET + "/idProduct", "0x%04x" % PID)
    write_attr(GADGET + "/bcdDevice", "0x%04x" % BCD_DEVICE)
    write_attr(GADGET + "/bcdUSB", "0x0200")
    write_attr(GADGET + "/bMaxPacketSize0", "64")
    os.makedirs(GADGET + "/strings/0x409")
    write_attr(GADGET + "/strings/0x409/manufacturer", MANUFACTURER)
    write_attr(GADGET + "/strings/0x409/product", PRODUCT)
    os.makedirs(GADGET + "/configs/c.1")
    write_attr(GADGET + "/configs/c.1/MaxPower", "500")
    write_attr(GADGET + "/configs/c.1/bmAttributes", "0x80")
    os.makedirs(GADGET + "/functions/ffs." + FFS_NAME)
    os.symlink(GADGET + "/functions/ffs." + FFS_NAME, GADGET + "/configs/c.1/ffs." + FFS_NAME)
    os.makedirs(FFS_MOUNT, exist_ok=True)
    subprocess.run(["mount", "-t", "functionfs", FFS_NAME, FFS_MOUNT], check=True)
    ep0 = os.open(FFS_MOUNT + "/ep0", os.O_RDWR)
    os.write(ep0, descriptors())
    os.write(ep0, strings())
    return ep0


def bind(pad):
    pad.udc = find_udc()
    write_attr(GADGET + "/UDC", pad.udc)
    log("bound to UDC %s" % pad.udc)


def replug(pad, off_s=1.0):
    """Re-enumerate (clears the ~8 min no-auth lockout) and re-attach with PS."""
    with pad.replug_lock:
        return _replug(pad, off_s)


def _replug(pad, off_s):
    pad.neutral()
    write_attr(GADGET + "/UDC", "\n")
    pad.enabled.clear()
    time.sleep(off_s)
    write_attr(GADGET + "/UDC", pad.udc)
    if not pad.enabled.wait(10.0):
        return "re-bound but the console never enabled the device"
    # A new controller is ignored until PS is pressed ("Press the PS button").
    time.sleep(1.0)
    pulse(pad, "ps", 60)
    # The user-select screen fades back in after the attach and drops input meanwhile.
    time.sleep(2.0)
    return "re-enumerated (off %.1fs), PS pressed" % off_s


class SetupLog:
    """Log each distinct request a few times, then every 500th, so F2 polling can't flood."""

    def __init__(self):
        self.counts = {}

    def note(self, key, msg):
        n = self.counts.get(key, 0) + 1
        self.counts[key] = n
        if n <= 3 or n % 500 == 0:
            log("%s (#%d)" % (msg, n))


def handle_setup(ep0, pad, setup, slog):
    req_type, req, value, index, length = struct.unpack("<BBHHH", setup)
    pad.stats["setup"] += 1
    key = (req_type, req, value)
    desc = "SETUP type=%02x req=%02x val=%04x idx=%04x len=%d" % (req_type, req, value, index, length)
    data_in = req_type & 0x80
    reply = None

    if req_type == 0x81 and req == 0x06:                # GET_DESCRIPTOR, interface
        kind = value >> 8
        reply = REPORT_DESC if kind == 0x22 else HID_DESC if kind == 0x21 else None
    elif req_type == 0xA1 and req == 0x01:              # GET_REPORT
        rtype, rid = value >> 8, value & 0xFF
        if rtype == 3:
            reply = pad.feature(rid)
        elif rtype == 1 and rid == 0x01:
            reply = pad.report()
    elif req_type == 0xA1 and req == 0x02:              # GET_IDLE
        reply = b"\x00"
    elif req_type == 0xA1 and req == 0x03:              # GET_PROTOCOL (report)
        reply = b"\x01"
    elif req_type == 0x21 and req == 0x09:              # SET_REPORT
        data = os.read(ep0, length) if length else os.read(ep0, 0)
        rtype, rid = value >> 8, value & 0xFF
        if rtype == 3 and rid == 0xF0 and len(data) >= 3:
            # Console auth page: [F0, type, frame_id, page, ...]; keep frame_id for F2.
            pad.auth_type, pad.frame_id = data[1], data[2]
            pad.stats["auth_pages"] += 1
        elif rtype == 2:
            pad.last_out = data
        slog.note(key, "%s -> SET %d bytes %s" % (desc, len(data), data[:8].hex()))
        return
    elif req_type == 0x21 and req in (0x0A, 0x0B):      # SET_IDLE / SET_PROTOCOL
        os.read(ep0, 0)
        slog.note(key, desc + " -> ack")
        return

    if data_in and reply is not None:
        os.write(ep0, reply[:length])
        slog.note(key, "%s -> %d bytes" % (desc, min(len(reply), length)))
        return
    # Unhandled: stall by moving data the opposite way.
    pad.stats["stalls"] += 1
    slog.note(key, desc + " -> STALL")
    try:
        if data_in:
            os.read(ep0, 0)
        else:
            os.write(ep0, b"")
    except OSError:
        pass


def ep0_loop(ep0, pad):
    slog = SetupLog()
    while True:
        try:
            buf = os.read(ep0, 12 * 4)
        except OSError as exc:
            if exc.errno == errno.EINTR:
                continue
            raise
        for i in range(0, len(buf) - 11, 12):
            setup, ev = buf[i:i + 8], buf[i + 8]
            if ev == EV_SETUP:
                try:
                    handle_setup(ep0, pad, setup, slog)
                except OSError as exc:
                    log("setup handling failed: %s" % exc)
                continue
            log("event %s" % EV_NAMES.get(ev, ev))
            if ev == EV_ENABLE:
                pad.stats["enables"] += 1
                pad.enabled_at = time.monotonic()
                pad.enabled.set()
            elif ev in (EV_DISABLE, EV_UNBIND):
                pad.enabled.clear()
                pad.enabled_at = None


def in_loop(pad):
    ep = os.open(FFS_MOUNT + "/ep1", os.O_RDWR)
    while True:
        pad.enabled.wait()
        try:
            os.write(ep, pad.report())
            pad.stats["in_reports"] += 1
        except OSError as exc:
            if exc.errno not in (errno.ESHUTDOWN, errno.EINTR, errno.ECONNRESET):
                log("IN write failed: %s" % exc)
            time.sleep(0.05)
            continue
        time.sleep(REPORT_INTERVAL)


def out_loop(pad):
    ep = os.open(FFS_MOUNT + "/ep2", os.O_RDWR)
    while True:
        pad.enabled.wait()
        try:
            data = os.read(ep, 64)
        except OSError as exc:
            if exc.errno not in (errno.ESHUTDOWN, errno.EINTR, errno.ECONNRESET):
                log("OUT read failed: %s" % exc)
            time.sleep(0.05)
            continue
        pad.stats["out_reports"] += 1
        pad.last_out = data


def pulse(pad, name, hold_ms):
    pad.set_button(name, True)
    time.sleep(max(20, hold_ms) / 1000.0)
    pad.set_button(name, False)


def refresh_if_stale(pad):
    with pad.replug_lock:
        at = pad.enabled_at
        if at is None or time.monotonic() - at < REFRESH_AFTER_S:
            return
        log("enumeration %.0fs old, re-enumerating before input" % (time.monotonic() - at))
        pad.auto_replugs += 1
        log(_replug(pad, 1.0))


def apply(pad, cmd, args):
    if cmd in INPUT_CMDS:
        refresh_if_stale(pad)
    if cmd in ("press", "hold"):
        if not args or args[0] not in BUTTONS:
            return False, "unknown button %r" % (args[0] if args else None)
        hold = int(args[1]) if cmd == "hold" and len(args) > 1 else 60
        pulse(pad, args[0], hold)
        return True, "%s %s %dms" % (cmd, args[0], hold)
    if cmd in ("down", "up"):
        if not args or args[0] not in BUTTONS:
            return False, "unknown button %r" % (args[0] if args else None)
        pad.set_button(args[0], cmd == "down")
        return True, "%s %s" % (cmd, args[0])
    if cmd == "release":
        if args and args[0] in BUTTONS:
            pad.set_button(args[0], False)
            return True, "released %s" % args[0]
        pad.neutral()
        return True, "all released"
    if cmd == "tap":
        if not args or args[0] not in BUTTONS:
            return False, "unknown button %r" % (args[0] if args else None)
        count = int(args[1]) if len(args) > 1 else 1
        for _ in range(count):
            pulse(pad, args[0], 60)
            time.sleep(0.12)
        return True, "tapped %s x%d" % (args[0], count)
    if cmd == "dpad":
        name = args[0] if args else ""
        if name == "release":
            pad.set_hat(HAT_NONE)
            return True, "dpad centred"
        if name not in HAT:
            return False, "unknown dpad direction %r" % name
        count = int(args[1]) if len(args) > 1 else 1
        for _ in range(count):
            pad.set_hat(HAT[name])
            time.sleep(0.08)
            pad.set_hat(HAT_NONE)
            time.sleep(0.10)
        return True, "dpad %s x%d" % (name, count)
    if cmd == "stick":
        if len(args) < 2 or args[0] not in AXES:
            return False, "usage: stick <%s> <value>" % "|".join(AXES)
        v = int(args[1])
        if args[0] in ("l2", "r2"):
            raw = max(0, min(255, v))                       # triggers: 0..255
        else:
            raw = max(0, min(255, (v + 32768) >> 8))        # sticks: int16 like vpad.py
        with pad.lock:
            pad.axes[AXES[args[0]]] = raw
        return True, "axis %s=%d" % (args[0], raw)
    if cmd == "replug":
        off = float(args[0]) if args else 1.0
        return True, replug(pad, off)
    if cmd == "status":
        up = None if pad.enabled_at is None else round(time.monotonic() - pad.enabled_at, 1)
        return True, {"enabled": pad.enabled.is_set(), "enabled_for_s": up, "udc": pad.udc,
                      "udc_state": open("/sys/class/udc/%s/state" % pad.udc).read().strip(),
                      "auth_frame": pad.frame_id, "auth_type": pad.auth_type,
                      "auto_replugs": pad.auto_replugs, "refresh_after_s": REFRESH_AFTER_S,
                      "last_out": pad.last_out[:12].hex(), **pad.stats}
    return False, "unknown command %r" % cmd


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            try:
                req = json.loads(line.decode())
                ok, result = apply(self.server.pad, req.get("cmd", ""), [str(a) for a in req.get("args", [])])
            except Exception as exc:  # keep the daemon alive
                ok, result = False, "error: %r" % exc
            try:
                self.wfile.write((json.dumps({"ok": ok, "result": result}) + "\n").encode())
            except OSError:
                return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    # No argparse: its re/enum imports cost ~0.25s on the Zero's ARM11, and this
    # runs on the boot path. Usage: ps5padd [--teardown] [port]
    argv = sys.argv[1:]
    if "--teardown" in argv:
        teardown_gadget()
        return
    port = int(argv[0]) if argv else 9555
    pad = Pad()
    ep0 = setup_gadget()
    threading.Thread(target=in_loop, args=(pad,), daemon=True).start()
    threading.Thread(target=out_loop, args=(pad,), daemon=True).start()
    # Bind USB before the network listener: the pad is what the boot is waiting on.
    bind(pad)
    srv = Server(("0.0.0.0", port), Handler)
    srv.pad = pad
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("control on 0.0.0.0:%d" % port)
    try:
        ep0_loop(ep0, pad)
    finally:
        teardown_gadget()


if __name__ == "__main__":
    main()
