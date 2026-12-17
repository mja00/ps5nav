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
    shots_dir: Path = Path.home() / ".cache/ps5nav/shots"
    lock_path: Path = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "ps5nav-pad.lock"
    game_aliases: dict = field(default_factory=dict)


def load():
    data = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            data = tomllib.load(f)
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
    return cfg


CONFIG = load()
