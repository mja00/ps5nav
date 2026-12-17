"""Input: the Pi Zero USB pad (pi/ps5padd.py), one JSON line per command over TCP.

Only one process may drive the pad at a time: two walks interleaving their presses
send each other to the wrong screen. The first input command takes an exclusive
lock that is held until the process exits; reading the screen needs no lock.
"""
import fcntl
import json
import os
import socket
import time

from .config import CONFIG
from .util import log

DIRS = ("up", "down", "left", "right")


class PadBusy(RuntimeError):
    pass


class PadLock:
    """flock on CONFIG.lock_path; the file holds the owner's pid and command line."""

    def __init__(self, path=None, wait=0.0):
        self.path, self.wait, self.fd = path or CONFIG.lock_path, wait, None

    def acquire(self):
        if self.fd is not None:
            return
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    owner = os.pread(fd, 512, 0).decode(errors="replace").strip() or "unknown"
                    os.close(fd)
                    raise PadBusy("pad in use by %s (lock %s); wait for it or pass --wait-lock"
                                  % (owner, self.path)) from None
                time.sleep(0.2)
        os.ftruncate(fd, 0)
        os.pwrite(fd, ("pid %d: %s\n" % (os.getpid(), " ".join(os.sys.argv))).encode(), 0)
        self.fd = fd

    def release(self):
        if self.fd is not None:
            os.close(self.fd)   # closing drops the flock
            self.fd = None


class Pad:
    def __init__(self, lock_wait=0.0):
        self.lock = PadLock(wait=lock_wait)

    def send(self, cmd, *args):
        if cmd != "status":
            self.lock.acquire()
        req = (json.dumps({"cmd": cmd, "args": [str(a) for a in args]}) + "\n").encode()
        try:
            s = socket.create_connection((CONFIG.pad_host, CONFIG.pad_port), timeout=30)
        except OSError as exc:
            raise RuntimeError("USB pad %s:%d unreachable (%s); the Pi boots ~30 s after the console"
                               % (CONFIG.pad_host, CONFIG.pad_port, exc)) from exc
        with s:
            s.sendall(req)
            line = s.makefile("rb").readline()
        resp = json.loads(line or b"{}")
        if not resp.get("ok"):
            raise RuntimeError("pad %s %s: %s" % (cmd, args, resp.get("result")))
        return resp["result"]

    def press(self, name):
        return self.send("dpad", name) if name in DIRS else self.send("press", name)

    def hold(self, name, ms):
        return self.send("hold", name, int(ms))

    def replug(self):
        log("pad: re-plugging")
        return self.send("replug")
