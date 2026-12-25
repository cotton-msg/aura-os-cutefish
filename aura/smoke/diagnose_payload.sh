#!/bin/sh
# Fixed, guest-only diagnostic. Run exclusively in the isolated live VM
# from the separate read-only optical volume D. No persistence or network.
# Do not attempt to repair/restart/enable anything.
source=$(findmnt -rn -o SOURCE --target /mnt/d.sh) || exit 1
options=$(findmnt -rn -o OPTIONS --target /mnt/d.sh) || exit 1
case ",$options," in
    *,ro,*) ;;
    *) echo "Diagnostic volume is not mounted read-only"; exit 1 ;;
esac
case "$source" in /dev/sr*) ;; *) echo "Expected an optical volume"; exit 1 ;; esac
[ "$(blkid -s LABEL -o value "$source")" = D ] || exit 1
stty -F /dev/ttyS0 115200 clocal
exec >/dev/ttyS0 2>&1
echo AURA_DIAG_BEGIN
echo "media=$source options=$options"
sha256sum /mnt/d.sh
systemctl get-default
systemctl is-active graphical.target display-manager.service cutefish-dm.service
systemctl --no-pager status cutefish-dm.service getty@tty2.service
systemctl --no-pager --failed
ls -l /etc/systemd/system/display-manager.service /etc/systemd/system/default.target
cat /proc/cmdline /etc/cutefish-dm.conf /sys/class/tty/tty0/active
ls -l /dev/dri /usr/share/wayland-sessions
loginctl list-sessions
loginctl seat-status seat0
journalctl -b --no-pager -u cutefish-dm -u getty@tty2 -u systemd-logind -n 150
journalctl -b -k --no-pager -g drm -n 70
echo AURA_DIAG_END
