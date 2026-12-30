"""The console's physical power button, pressed by a SwitchBot Bot over BLE.

Works when nothing else does (kernel panic, hang, console off), so it uses neither the
pad nor the screen. It talks from this machine rather than the pad's Pi, which loses
power together with the console.

The Bot times holds itself: the duration is stored on it before each press, so the arm
is released even if this process or the BLE link dies mid-hold.
Protocol: https://github.com/OpenWonderLabs/SwitchBotAPI-BLE/blob/latest/devicetypes/bot.md
"""
import asyncio
import time
from contextlib import asynccontextmanager

from .config import CONFIG
from .util import log

try:
    from bleak import BleakClient, BleakScanner
    from bleak.exc import BleakError
except ImportError:
    BleakClient = BleakScanner = None
    BleakError = OSError

REQ = "cba20002-224d-11e6-9fb8-0002a5d5c51b"
RESP = "cba20003-224d-11e6-9fb8-0002a5d5c51b"
# Service data UUIDs of new and old firmware; the low 7 bits of the first byte are the device type.
ADV_UUIDS = ("0000fd3d-0000-1000-8000-00805f9b34fb", "00000d00-0000-1000-8000-00805f9b34fb")
BOT_TYPE = 0x48

CMD_PRESS = b"\x57\x01\x00"
CMD_INFO = b"\x57\x02"
CMD_SET_HOLD = b"\x57\x0f\x08"

OK = 1
STATUS = {2: "error while executing", 3: "busy", 5: "command not supported", 6: "low battery",
          7: "password protected (remove the password in the SwitchBot app)", 9: "wrong password"}
MAX_HOLD = 60
ARM_TRAVEL_S = 2
CONNECT_TRIES = 3


def _need_bleak():
    if BleakScanner is None:
        raise RuntimeError("power: bleak is not installed (pip install 'ps5nav[power]')")


@asynccontextmanager
async def _session():
    """Connect to the configured Bot; yields send(command) -> response bytes."""
    _need_bleak()
    if not CONFIG.power_bot:
        raise RuntimeError("power: set [power] bot in config.toml (find it with `ps5nav power scan`)")
    replies = asyncio.Queue()
    # Only connecting is retried. A press never is: a duplicate would undo the first one.
    for attempt in range(1, CONNECT_TRIES + 1):
        client = None
        try:
            device = await BleakScanner.find_device_by_address(CONFIG.power_bot, timeout=10)
            if device is None:
                raise BleakError("not advertising or out of range")
            client = BleakClient(device, timeout=15)
            await client.connect()
            await client.start_notify(RESP, lambda _, data: replies.put_nowait(bytes(data)))
            break
        except (BleakError, OSError) as exc:
            if client:
                await _disconnect(client)
            if attempt == CONNECT_TRIES:
                raise RuntimeError("power: cannot connect to Bot %s: %s"
                                   % (CONFIG.power_bot, exc or type(exc).__name__)) from exc
            log("power: connect attempt %d failed (%s)" % (attempt, exc or type(exc).__name__))
            await asyncio.sleep(1)

    async def send(command):
        await client.write_gatt_char(REQ, command, response=False)
        reply = await asyncio.wait_for(replies.get(), 5)
        if not reply or reply[0] != OK:
            code = reply[0] if reply else 0
            raise RuntimeError("power: Bot refused %s: %s" % (command.hex(), STATUS.get(code, "status %d" % code)))
        return reply

    try:
        yield send
    finally:
        await _disconnect(client)


async def _disconnect(client):
    try:
        await client.disconnect()
    except (BleakError, OSError) as exc:
        log("power: disconnect: %s" % exc)   # must not turn an acknowledged press into a failure


async def _info(send):
    r = await send(CMD_INFO)
    if len(r) < 11:
        raise RuntimeError("power: unexpected Bot info reply %s" % r.hex())
    return {"battery": r[1], "firmware": r[2] / 10, "mode": "switch" if r[9] & 0x10 else "press",
            "hold_s": r[10]}


async def _press(hold):
    async with _session() as send:
        try:
            info = await _info(send)
            # In switch mode the arm stays down until the next command, i.e. an endless hold.
            if info["mode"] != "press":
                raise RuntimeError("power: Bot is in switch mode; set it to press mode in the SwitchBot app")
            await send(CMD_SET_HOLD + bytes([hold]))
        except (BleakError, OSError) as exc:
            raise RuntimeError("power: Bot link lost before pressing (%s); nothing was pressed"
                               % (exc or type(exc).__name__)) from exc
        log("power: %s (Bot battery %d%%)" % ("holding %d s" % hold if hold else "pressing", info["battery"]))
        try:
            await send(CMD_PRESS)
        except (BleakError, OSError) as exc:
            raise RuntimeError("power: press sent but not acknowledged (%s); it may have happened, "
                               "check the console before retrying" % (exc or type(exc).__name__)) from exc


def press(hold=0):
    """Press the button for hold seconds (0: a tap); returns once the arm is back up."""
    if not 0 <= hold <= MAX_HOLD:
        raise RuntimeError("power: hold must be 0-%d s, not %d" % (MAX_HOLD, hold))
    asyncio.run(_press(hold))
    time.sleep(hold + ARM_TRAVEL_S)


def _press_then_boot(hold, wait):
    press(hold)
    log("power: waiting %d s before booting" % wait)
    time.sleep(wait)
    try:
        press()
    except RuntimeError as exc:
        raise RuntimeError("%s [the first press was done, only the boot press failed]" % exc) from exc


def panic():
    """Kernel panic: tap to power off, wait, tap to boot."""
    _press_then_boot(0, CONFIG.power_panic_wait)


def hang():
    """System hang: hold to force power off, wait, tap to boot."""
    _press_then_boot(CONFIG.power_hang_hold, CONFIG.power_hang_wait)


def shutdown():
    press(CONFIG.power_shutdown_hold)


def rest():
    press(CONFIG.power_rest_hold)


def status():
    async def run():
        async with _session() as send:
            try:
                return await _info(send)
            except (BleakError, OSError) as exc:
                raise RuntimeError("power: Bot link lost (%s)" % (exc or type(exc).__name__)) from exc
    return asyncio.run(run())


def scan(seconds=10):
    """Bots in range, strongest first."""
    _need_bleak()
    try:
        found = asyncio.run(BleakScanner.discover(timeout=seconds, return_adv=True))
    except BleakError as exc:
        raise RuntimeError("power: scan failed: %s" % exc) from exc
    bots = [{"address": device.address, "rssi": adv.rssi} for device, adv in found.values()
            if any(d and d[0] & 0x7f == BOT_TYPE for d in map(adv.service_data.get, ADV_UUIDS))]
    return sorted(bots, key=lambda b: b["rssi"], reverse=True)
