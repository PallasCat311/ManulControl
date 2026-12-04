#!/bin/sh
# Invoked by the application's one-time PolicyKit prompt on Linux Mint.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 022
config=/etc/modprobe.d/99-manul-control-fan.conf
setting='options thinkpad_acpi fan_control=1'
kernel=$(uname -r)

test -r /proc/acpi/ibm/fan
test -f "/boot/initrd.img-$kernel"
exec 9>/run/pallasfan-setup.lock
flock -x 9

# Preserve the existing driver's boot setting on machines upgraded from PallasFan.
legacy=/etc/modprobe.d/99-pallasfan.conf
if [ -e "$legacy" ] || [ -L "$legacy" ]; then config=$legacy; fi

created=0
tmp=''
cleanup() {
    if [ "$created" = 1 ]; then rm -f -- "$config"; fi
    if [ -n "$tmp" ]; then rm -f -- "$tmp"; fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
if [ -e "$config" ] || [ -L "$config" ]; then
    if [ -L "$config" ] || [ ! -f "$config" ] || [ "$(cat "$config")" != "$setting" ]; then
        echo "В $config уже есть другая настройка." >&2
        exit 1
    fi
else
    tmp=$(mktemp /etc/modprobe.d/.manul-control-fan-XXXXXX)
    printf '%s\n' "$setting" >"$tmp"
    chmod 0644 "$tmp"
    ln -- "$tmp" "$config"
    created=1
fi

/usr/sbin/update-initramfs -u -k "$kernel"
created=0
# /run is cleared at boot. A failed setup can be retried from the window.
touch /run/manul-control-fan-reboot-required
