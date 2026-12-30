# ps5nav

Drive a PS5's UI from a desktop: read the screen with OCR, press buttons through a
USB-gadget controller, and walk to named places (home, Settings pages, the User's
Guide, a game tile) checking every step.

```
desktop ──TCP :9555──> Pi Zero W (pi/ps5padd.py) ──USB──> PS5
desktop <──HTTP snapshot── HDMI capture box <──HDMI── PS5
desktop ──> ps5nav-ocrd (baidu/Unlimited-OCR on the local GPU)
```

Built for automation (agents, test rigs) on a console you own. No Remote Play
session, PSN sign-in or focus-stealing window: the pad works on every screen,
including the user picker and the "not turned off properly" page.

## Use

```sh
ps5nav where                         # screen, focused item, every text block
ps5nav read --json                   # same, machine-readable
ps5nav read --file shot.jpg          # OCR a saved frame (no console needed)
ps5nav goto home                     # from any screen: PS prompt, user picker, dialogs, webviews, ...
ps5nav goto settings
ps5nav goto "settings/System/System Software"
ps5nav goto guide                    # Settings > Guide & Tips > "User's Guide" focused
ps5nav goto guide-open               # ...and open it (a WebKit page)
ps5nav goto game:"Minecraft"         # focus a game's home tile
ps5nav goto game:"Minecraft" --launch --wait-port 8080   # Cross, then wait for console_ip:8080
ps5nav goto media:"ViceTuner"        # switch to the Media tab, focus an app tile
ps5nav goto media:"Payload Portal" --launch --wait-port 9021   # Media app, Cross, wait for a port
ps5nav goto jailbreak                # launch the configured autoloader under Media ([jailbreak] in config)
ps5nav goto restart                  # reboot (Power > Restart PS5; picks Restart by description, aborts if unsure)
ps5nav close-game                    # control center > switcher > Close Game
ps5nav press cross [--n 2] [--hold 1000]   # one input, then report the screen
ps5nav power panic                   # kernel panic: tap the physical power button, wait 20 s, tap to boot
ps5nav power hang                    # system hang: hold 20 s to force it off, then tap to boot
ps5nav power shutdown                # hold 5 s
ps5nav power rest                    # hold 2 s
ps5nav power press [--hold S]        # one tap (boots a console that is off), or a hold
ps5nav power status|scan             # Bot battery and mode | find Bots in range
ps5nav ocrd start|stop|status
```

```
[  0.6s] screen home           focus 'Welcome'                        nav_111818_003.jpg 5.4s
[  6.1s] screen home           focus 'Valheim'                        nav_111837_005.jpg 4.7s
[ 12.3s] screen home           focus 'Minecraft'                      nav_111845_006.jpg 3.7s
screen: home
focus:  Minecraft [PS5]
```

Every move is closed-loop: press, wait for the picture to settle, OCR, check the
expected effect. Frames are kept in `shots_dir` for later inspection.

**One driver at a time.** The first input command takes an exclusive lock
(`$XDG_RUNTIME_DIR/ps5nav-pad.lock`) held until the process exits; a second
driving `ps5nav` fails with `busy: pad in use by pid N: ...` (exit 3) unless given
`--wait-lock SECONDS`. `where`/`read` only look and never take the lock.

## Hardware

| Part | What |
|------|------|
| Pad | Raspberry Pi Zero W (any Linux board with a USB device controller works) on a PS5 USB port, running `pi/ps5padd.py`. |
| Screen | Any HDMI capture that serves a still frame over HTTP (`hdmi_url`); 720p or 1080p (the UI heuristics scale). |
| Power (optional) | A [SwitchBot Bot](https://www.switch-bot.com/products/switchbot-bot) stuck over the console's power button, within Bluetooth range of the machine running `ps5nav`. |
| OCR | `tesseract` (default backend, fast, reads the Latin UI well at 1080p), or a GPU with ~8 GB free for [baidu/Unlimited-OCR](https://huggingface.co/baidu/Unlimited-OCR) (the `model` backend; needed for non-Latin tiles e.g. Japanese game titles). |

## Install

```sh
python -m venv ~/.venvs/ps5nav && . ~/.venvs/ps5nav/bin/activate
# torch for your GPU first, e.g. ROCm:
pip install --index-url https://download.pytorch.org/whl/rocm7.1 torch==2.10.0+rocm7.1 torchvision==0.25.0+rocm7.1
pip install -e '.[ocr]'
hf download baidu/Unlimited-OCR --revision 17613a82366d5139300f00cf8984aef90dbfe57f \
  --exclude model.safetensors --exclude 'wheel/*' --exclude 'assets/*' --exclude '*.pdf'
```

`ps5nav` alone needs only Pillow; the `[ocr]` extra is for the daemon. `ps5nav`
starts the daemon itself as a memory-capped systemd user unit (`ps5ocr`), using
`ocr_python` (default: the interpreter running `ps5nav`).

**Tesseract backend** (`ocr_backend = "tesseract"`, the default): install tesseract and
drop an English model where `tessdata_dir` points (no daemon, no GPU):

```sh
mkdir -p ~/.local/share/ps5ocr/tessdata
curl -L -o ~/.local/share/ps5ocr/tessdata/eng.traineddata \
  https://github.com/tesseract-ocr/tessdata_fast/raw/main/eng.traineddata
```

Set `ocr_backend = "model"` to use the GPU daemon instead (reads non-Latin tiles).

### Config

`~/.config/ps5nav/config.toml` (every key can also be set as `PS5NAV_<KEY>`):

```toml
pad_host = "pi-zero-w.local"
hdmi_url = "http://192.168.1.60:8090/snapshot.jpg"
console_ip = "192.168.1.50"          # only for --wait-port
user = "Alice"                       # account to pick on "Who's using this controller?"

[game_aliases]                       # name you type -> text on the tile
"ff7" = ["ファイナルファンタジーVII"]

[media_aliases]                      # same, for tiles under the Media tab
"autoloader" = ["Payload Portal"]

[jailbreak]                          # `goto jailbreak`: launch the autoloader under Media
app = "autoloader"                   # media tile to launch (resolved via media_aliases)
port = 9021                          # wait for console_ip:port after launch (0 = don't wait)
retries = 8                          # close+reopen the flaky exploit app until the port opens
restart_every = 0                    # reboot after this many fails in a row (0 = off; `goto restart` is manual)
```

### The power button (SwitchBot Bot)

1. `pip install -e '.[power]'` (adds [bleak](https://github.com/hbldh/bleak)); no hub or cloud account is used.
2. Leave the Bot in **press mode** with no password. Close the SwitchBot app: the Bot accepts one connection at a time.
3. `ps5nav power scan`, then put the address in the config:

```toml
[power]
bot = "AA:BB:CC:DD:EE:FF"
panic_wait = 20                      # whole seconds; these are the defaults
hang_hold = 20
hang_wait = 10
shutdown_hold = 5
rest_hold = 2
```

`power` needs neither the pad nor the screen, so it works on a dead console, but it
cannot tell what state the console is in. Check first (`ps5nav where`): on a console
that is already **off**, `rest` and `shutdown` turn it on, and a hold of about 7 s or
more (`hang`) starts Safe Mode. If a press is reported as sent but not acknowledged,
check the console before repeating it.

### The pad (Pi Zero W)

1. Raspberry Pi OS Lite. In `config.txt` under `[all]`: `dtoverlay=dwc2,dr_mode=peripheral`.
2. Plug the Pi's **USB** (data) port into the PS5; it powers the Pi.
3. `pi/install-pi.sh pi@pi-zero-w.local` copies the daemon, installs the systemd unit
   and trims boot so the pad enumerates quickly (backs up `cmdline.txt`/`config.txt`).

`ps5padd` presents the third-party "P5General" controller identity (HID
descriptors from [GP2040-CE](https://github.com/OpenStickCommunity/GP2040-CE), MIT).
With no auth chip the console stops listening ~150 s after enumeration; the daemon
re-enumerates before stale commands, and `ps5nav` re-plugs once whenever a press
has no visible effect, so "re-plugging" in the log is routine.

## How the screen is read

- `ps5nav/screens.py` holds `SCREENS`: per screen a test on the OCR text (first
  match wins), an optional focus finder and optional label bands. Add screens there.
- Unlimited-OCR is a document parser: UI art (avatars, tiles, dock icons, the home
  backdrop) comes back as `image` with no text. Text drawn on art is recovered by
  the model itself: large image regions are re-read binarised (`image_text` blocks),
  and each screen's `labels` bands (focused tile name, top-bar label, dock label) are
  read as masked, binarised regions (`label` blocks).
- The control center is recognised from pixels (the dock row) and only its cards row
  is read, not the dimmed page behind it (1-2 s instead of 10-20 s).
- Home tiles' PS4/PS5 badge is classified from pixels; the model misreads the logo.
- List focus (Settings, Guide) is the focus outline: a bright left edge with a top
  border running right, scored against the other rows because it pulses.

The daemon's API, for other tools:

```
POST /ocr                    body = JPEG/PNG -> {"ms", "size", "blocks": [{"type", "box", "text"}], "raw"}
POST /ocr?crop=x0,y0,x1,y1   read one region (rest blanked, native scale); boxes in frame pixels
POST /ocr?bin=1              binarise first (light UI text -> dark print)
GET  /health
```

## Console settings it is tuned for

Settings > Accessibility > Display and Sound: **Bold Text**, **High Contrast** and
**Reduce Motion** on, Text Size **Standard**, English UI, 1280x720 capture. The
label bands are pixel positions measured with these; other text sizes need them
re-measured.

## Limits

- Toggle states are not read (the model returns switches as images).
- Walks are as fast as the OCR: ~1-3 s per menu frame, 4-10 s on the home screen.
- Only the screens in `SCREENS` are understood; anything else reports `unknown`
  with its text, which is usually enough to add it.

## License

MIT. `pi/ps5padd.py` embeds descriptor data from GP2040-CE (MIT).
