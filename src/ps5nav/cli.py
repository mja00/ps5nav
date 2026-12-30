"""Command line: ps5nav where|read|goto|press|close-game|power|ocrd."""
import argparse
import io
import json
import sys
import time
from pathlib import Path

from PIL import Image

from . import __doc__ as PKG_DOC
from . import power
from .config import CONFIG
from .nav import Nav
from .ocr import ocrd_start, ocrd_stop, ocrd_up
from .pad import PadBusy, PadLock
from .screens import read_frame

def report(f, as_json=False):
    if as_json:
        print(json.dumps({"screen": f.screen, "focus": f.focus(), "platform": f.platform, "path": f.path,
                          "blocks": f.blocks}, indent=1))
        return
    print("screen: %s\nfocus:  %s%s\nframe:  %s" % (f.screen, f.focus(), " [%s]" % f.platform if f.platform else "", f.path))
    for b in sorted(f.blocks, key=lambda b: (b["box"][1] // 20, b["box"][0])):
        print("  %-6s %-22s %s" % (b["type"][:6], "%d,%d-%d,%d" % tuple(b["box"]), b["text"]))


def run_power(args):
    if args.action == "scan":
        bots = power.scan()
        if args.json:
            print(json.dumps(bots, indent=1))
        else:
            print("\n".join("%(address)s  %(rssi)d dBm" % b for b in bots) or "no SwitchBot Bot in range")
        return 0 if bots else 1
    # Same lock as the pad: cutting the power under another agent's walk is worse than a stray press.
    PadLock(wait=args.wait_lock).acquire()
    if args.action == "status":
        info = power.status()
        print(json.dumps(info, indent=1) if args.json else "\n".join("%s: %s" % kv for kv in info.items()))
        return 0
    if args.action == "press":
        power.press(args.hold)
    else:
        {"panic": power.panic, "hang": power.hang, "shutdown": power.shutdown, "rest": power.rest}[args.action]()
    print("power %s: done (the Bot acknowledged; the console's state was not checked)" % args.action)
    return 0


def main():
    ap = argparse.ArgumentParser(prog="ps5nav", description=PKG_DOC.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=PKG_DOC)
    ap.add_argument("--user", default=CONFIG.user, help="account to pick on the user picker (config: user)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--wait-lock", type=float, default=0.0, metavar="S",
                    help="if another ps5nav is driving the pad, wait up to S seconds instead of failing")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("where")
    r = sub.add_parser("read")
    r.add_argument("--file", help="OCR a saved frame instead of the live screen (no input needed)")
    g = sub.add_parser("goto")
    g.add_argument("target")
    g.add_argument("--launch", action="store_true", help="game:NAME: press Cross on the tile")
    g.add_argument("--wait-port", type=int, metavar="PORT", help="with --launch: wait for console_ip:PORT to open")
    p = sub.add_parser("press")
    p.add_argument("button")
    p.add_argument("--n", type=int, default=1)
    p.add_argument("--hold", type=int, help="hold for ms instead of a tap")
    sub.add_parser("close-game")
    w = sub.add_parser("power", help="press the physical power button with a SwitchBot Bot")
    w.add_argument("action", choices=("panic", "hang", "shutdown", "rest", "press", "status", "scan"))
    w.add_argument("--hold", type=int, default=0, metavar="S", help="with press: hold for S seconds instead of a tap")
    o = sub.add_parser("ocrd")
    o.add_argument("action", choices=("start", "stop", "status"))
    args = ap.parse_args()
    if args.cmd == "power" and args.hold and args.action != "press":
        ap.error("--hold only applies to `power press`; set the other durations under [power] in config.toml")

    if args.cmd == "ocrd":
        if args.action == "start":
            return 0 if ocrd_start() else 1
        if args.action == "stop":
            return ocrd_stop()
        print("up" if ocrd_up() else "down")
        return 0

    if args.cmd == "read" and args.file:
        data = Path(args.file).read_bytes()
        img = Image.open(io.BytesIO(data)).convert("L")
        if not ocrd_start():
            print("failed: ocrd unavailable (journalctl --user -u ps5ocr)", file=sys.stderr)
            return 1
        report(read_frame(data, args.file, img), args.json)
        return 0
    try:
        if args.cmd == "power":
            return run_power(args)
        nav = Nav(lock_wait=args.wait_lock)
        if args.cmd in ("where", "read"):
            f = nav.shot()
        elif args.cmd == "press":
            for _ in range(args.n):
                nav.pad.hold(args.button, args.hold) if args.hold else nav.pad.press(args.button)
                time.sleep(0.3)
            time.sleep(nav.settle_s)
            f = nav.shot()
        elif args.cmd == "close-game":
            f = nav.close_game()
        else:
            t = args.target
            if t == "home":
                f = nav.to_home(args.user)
            elif t == "settings":
                f = nav.to_settings(args.user)
            elif t.startswith("settings/"):
                f = nav.to_settings_path([p for p in t.split("/")[1:] if p], args.user)
            elif t in ("guide", "guide-open"):
                f = nav.to_guide(args.user, open_it=t == "guide-open")
            elif t.startswith("game:"):
                f = nav.to_game(args.user, t[5:], launch=args.launch, port=args.wait_port)
            elif t.startswith("media:"):
                name = t[6:]
                f = nav.to_app(args.user, name, launch=args.launch, port=args.wait_port, tab="Media",
                               aliases=CONFIG.media_aliases.get(name.lower(), ()))
            elif t == "restart":
                f = nav._restart_console(args.user)
            elif t == "jailbreak":
                if not CONFIG.jailbreak_app:
                    sys.exit("jailbreak: set [jailbreak] app in config.toml (the Media tile to launch)")
                f = nav.to_app(args.user, CONFIG.jailbreak_app, launch=True,
                               port=args.wait_port or (CONFIG.jailbreak_port or None), tab="Media",
                               aliases=CONFIG.media_aliases.get(CONFIG.jailbreak_app.lower(), ()),
                               reopen_retries=CONFIG.jailbreak_retries,
                               restart_every=CONFIG.jailbreak_restart_every)
            else:
                sys.exit("unknown target %r" % t)
    except PadBusy as exc:
        print("busy: %s" % exc, file=sys.stderr)
        return 3
    except (RuntimeError, OSError) as exc:
        print("failed: %s" % exc, file=sys.stderr)
        return 1
    report(f, args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
