"""Settings: ~/.config/ps5nav/config.toml, overridden by PS5NAV_* environment variables.

    pad_host = "pi-zero-w.local"     # ps5padd on the Pi (see pi/)
    pad_port = 9555
    hdmi_url = "http://capture-box:8090/snapshot.jpg"   # required: a JPEG/PNG of the console's HDMI out
    console_ip = "192.168.1.50"      # only for `goto game:X --launch --wait-port`
    user = "Me"                      # account to pick on the "Who's using this controller?" screen
    ocr_url = "http://127.0.0.1:8095"
    ocr_python = "/path/to/venv/bin/python"   # interpreter with ps5nav[ocr]; default: this one
    shots_dir = "~/.cache/ps5nav/shots"

    [game_aliases]                   # name you type -> text on the tile (tile labels may not be Latin)
    "ff7" = ["ファイナルファンタジーVII"]

    [media_aliases]                  # like game_aliases, but for tiles under the Media tab
    "autoloader" = ["PS5 Payload"]

    [jailbreak]                      # `goto jailbreak`: launch the autoloader under Media
    app = "autoloader"               # media tile to launch (matched via media_aliases)
    port = 9021                      # wait for console_ip:port after launch (0 = don't wait)
    retries = 8                      # close+reopen the flaky exploit app this many times until port opens
    restart_every = 0                # reboot after this many fails (0 = off); picks Restart by description, aborts if unsure

    [power]                          # `ps5nav power`: SwitchBot Bot on the console's power button (whole seconds)
    bot = "AA:BB:CC:DD:EE:FF"        # its BLE address, from `ps5nav power scan`
    panic_wait = 20                  # panic: tap, wait this long, tap to boot
    hang_hold = 20                   # hang: hold this long, ...
    hang_wait = 10                   # ... wait this long, tap to boot
    shutdown_hold = 5
    rest_hold = 2
"""
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("PS5NAV_CONFIG", Path.home() / ".config/ps5nav/config.toml"))


@dataclass
class Config:
    pad_host: str = "pi-zero-w.local"
    pad_port: int = 9555
    hdmi_url: str = ""
    console_ip: str = ""
    user: str = ""
    ocr_url: str = "http://127.0.0.1:8095"
    ocr_python: str = sys.executable
    ocr_backend: str = "tesseract"   # "tesseract" (fast, Latin UI) or "model" (ps5ocr daemon, non-Latin)
    ocr_lang: str = "eng"
    tessdata_dir: Path = Path.home() / ".local/share/ps5ocr/tessdata"
    shots_dir: Path = Path.home() / ".cache/ps5nav/shots"
    lock_path: Path = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "ps5nav-pad.lock"
    game_aliases: dict = field(default_factory=dict)
    media_aliases: dict = field(default_factory=dict)
    jailbreak_app: str = ""
    jailbreak_port: int = 0
    jailbreak_retries: int = 8
    jailbreak_restart_every: int = 0   # auto-reboot off by default; the reopen loop lands the exploit fast
    power_bot: str = ""
    power_panic_wait: int = 20
    power_hang_hold: int = 20
    power_hang_wait: int = 10
    power_shutdown_hold: int = 5
    power_rest_hold: int = 2


def load():
    data = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            data = tomllib.load(f)
    data.update({"power_" + k: v for k, v in data.get("power", {}).items()})
    cfg = Config()
    for name, default in vars(Config()).items():
        value = os.environ.get("PS5NAV_" + name.upper(), data.get(name))
        if value is None:
            continue
        if isinstance(default, Path):
            value = Path(value).expanduser()
        elif isinstance(default, int):
            value = int(value)
        setattr(cfg, name, value)
    cfg.game_aliases = {k.lower(): tuple(v) for k, v in cfg.game_aliases.items()}
    cfg.media_aliases = {k.lower(): tuple(v) for k, v in cfg.media_aliases.items()}
    jb = data.get("jailbreak", {})
    cfg.jailbreak_app = os.environ.get("PS5NAV_JAILBREAK_APP", jb.get("app", cfg.jailbreak_app))
    cfg.jailbreak_port = int(os.environ.get("PS5NAV_JAILBREAK_PORT", jb.get("port", cfg.jailbreak_port)))
    cfg.jailbreak_retries = int(os.environ.get("PS5NAV_JAILBREAK_RETRIES", jb.get("retries", cfg.jailbreak_retries)))
    cfg.jailbreak_restart_every = int(os.environ.get("PS5NAV_JAILBREAK_RESTART_EVERY",
                                                     jb.get("restart_every", cfg.jailbreak_restart_every)))
    return cfg


CONFIG = load()
