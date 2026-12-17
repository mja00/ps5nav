#!/usr/bin/env bash
# Install ps5padd on the Pi Zero W and trim its boot so the pad enumerates fast.
# Run from the desktop: pi/install-pi.sh user@pi-host   (needs ssh + sudo on the Pi)
set -euo pipefail
HOST="${1:?usage: $0 user@pi-host}"
HERE="$(cd "$(dirname "$0")" && pwd)"

python3 -m py_compile "$HERE/ps5padd.py"
scp -q "$HERE/ps5padd.py" "$HERE/ps5padd.service" "$HOST:/tmp/"

ssh "$HOST" sudo bash -s <<'EOF'
set -euo pipefail
install -d /usr/local/lib/ps5pad
install -m644 /tmp/ps5padd.py /usr/local/lib/ps5pad/ps5padd.py
python3 -c 'import py_compile; py_compile.compile("/usr/local/lib/ps5pad/ps5padd.py", doraise=True)'
rm -f /usr/local/bin/ps5padd.py
install -m644 /tmp/ps5padd.service /etc/systemd/system/ps5padd.service
printf 'libcomposite\nusb_f_fs\n' > /etc/modules-load.d/ps5pad.conf

# Boot trimming. None of these are needed on a headless pad; each one competes
# for the single ARM11 core while the console waits for a controller.
touch /etc/cloud/cloud-init.disabled
systemctl disable --quiet NetworkManager-wait-online.service keyboard-setup.service \
    console-setup.service udisks2.service e2scrub_reap.service rpi-eeprom-update.service \
    apt-daily.timer apt-daily-upgrade.timer man-db.timer e2scrub_all.timer 2>/dev/null || true

# cmdline.txt: one line. Add quiet (kernel log to serial/tty is slow at boot on this SoC).
CMD=/boot/firmware/cmdline.txt
[ -f "$CMD.ps5pad.bak" ] || cp "$CMD" "$CMD.ps5pad.bak"
grep -qw quiet "$CMD" || sed -i -E '1 s/$/ quiet/' "$CMD"

CFG=/boot/firmware/config.txt
[ -f "$CFG.ps5pad.bak" ] || cp "$CFG" "$CFG.ps5pad.bak"
sed -i -E 's/^camera_auto_detect=1/camera_auto_detect=0/; s/^display_auto_detect=1/display_auto_detect=0/' "$CFG"
grep -q '^disable_splash=1' "$CFG" || sed -i -E '0,/^\[/ s/^(\[cm4\])/disable_splash=1\n\n\1/' "$CFG"

systemctl daemon-reload
systemctl enable --quiet ps5padd.service
systemctl restart ps5padd.service
EOF
echo "installed; reboot the Pi to apply boot changes"
