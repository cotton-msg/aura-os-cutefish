#!/bin/bash
set -euo pipefail
export LC_ALL=C
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
usage() { echo "Usage: $0 --prepare NEW_DIR  |  $0 --configure NEW_DIR  |  $0 --build NEW_DIR (disposable Debian 13 amd64 builder only)" >&2; exit 2; }
[ "$#" -eq 2 ] || usage
configure() {
lb config \
    --mode debian --distribution trixie --architecture amd64 \
    --binary-image iso-hybrid --debian-installer none --apt-secure true \
    --archive-areas 'main contrib non-free-firmware' --apt-recommends false \
    --debootstrap-options '--include=ca-certificates' \
    --iso-volume 'AURA_OS_01_LIVE' --iso-application 'Aura OS 0.1 Live Preview' \
    --iso-publisher 'Rassvet' \
    --bootappend-live 'boot=live components quiet splash plymouth.force-scale=1 username=aura hostname=aura nouveau.atomic=1'
}
case "$1" in
    --prepare) exec python3 "$here/prepare.py" "$2" ;;
    --configure)
        command -v lb >/dev/null || { echo "Debian live-build is required." >&2; exit 2; }
        python3 "$here/prepare.py" "$2"
        cd -- "$2"; configure; exit 0 ;;
    --build) ;;
    *) usage ;;
esac
[ "${AURA_DISPOSABLE_BUILDER:-0}" = 1 ] || { echo 'Refusing: use a disposable VM/container, then set AURA_DISPOSABLE_BUILDER=1.' >&2; exit 2; }
[[ $EUID = 0 ]] || { echo 'ISO build needs root in the disposable builder.' >&2; exit 2; }
. /etc/os-release
[[ $ID = debian && ${VERSION_CODENAME:-} = trixie && $(dpkg --print-architecture) = amd64 ]] || { echo 'Preview builder: Debian 13 amd64 only.' >&2; exit 2; }
command -v lb >/dev/null || { echo 'Debian live-build is required.' >&2; exit 2; }
python3 "$here/prepare.py" "$2"
cd -- "$2"
configure
lb build
img=aura-os-0.1-preview-amd64.iso
test -s live-image-amd64.hybrid.iso
test -s live-image-amd64.packages
if grep -Eq '^cutefish-(installer|computer-use)([[:space:]:]|$)' live-image-amd64.packages; then
    echo "Unexpected package in Live Preview" >&2; exit 1
fi
mv live-image-amd64.hybrid.iso "$img"
cp live-image-amd64.packages aura-os-0.1-preview-amd64.packages
sha256sum "$img" > "$img.sha256"
printf 'Built and checksummed: %s/%s\n' "$PWD" "$img"
