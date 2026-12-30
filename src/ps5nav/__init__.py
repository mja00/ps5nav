"""Read a PS5's screen with OCR and walk its UI to a named place, checking every step.

    ps5nav where                       # screen name, focused item, every text block
    ps5nav read [--json] [--file F]    # OCR the live screen, or a saved frame
    ps5nav goto home | settings | "settings/System/System Software" | guide | guide-open
    ps5nav goto game:"Name" [--launch [--wait-port PORT]]
    ps5nav goto media:"Name" [--launch [--wait-port PORT]]   # Media-tab app tile
    ps5nav goto jailbreak              # launch the configured autoloader ([jailbreak] in config)
    ps5nav goto restart                # reboot the console (Power > Restart PS5, description-verified)
    ps5nav close-game                  # control center > switcher > Close Game
    ps5nav press cross [--n 2] [--hold 1000]
    ps5nav power panic                 # physical button (SwitchBot): tap, wait 20 s, tap to boot
    ps5nav power hang                  # hold 20 s to force off, then tap to boot
    ps5nav power shutdown | rest       # hold 5 s | 2 s; only while the console is on
    ps5nav power press [--hold S]      # one tap (boots a console that is off), or a hold
    ps5nav power status | scan         # Bot battery and mode | find Bots in range
    ps5nav ocrd start|stop|status

Input is a USB gadget pad (pi/ps5padd.py on a Pi Zero), the picture is an HDMI
capture snapshot, and OCR is baidu/Unlimited-OCR served by `ps5nav-ocrd`. Every move
is closed-loop: press, wait for the picture to settle, OCR, check the effect.
"""
