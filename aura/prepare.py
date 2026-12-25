#!/usr/bin/env python3
"""Stage Aura's live-build profile without root or changes to the upstream profile."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent / "iso" / "config"
OVERLAY = ROOT / "overlay"
FINGERPRINT = "5F527F0CB9764BA0AF99BAE5F4A430BC9E1091A7"
KEY_SHA256 = "70f0426c43a1dc2333ee7795869c1b5b4e9a9a26f4bc2bc8772286af982aa02a"
UPSTREAM = "291b3751a774d5b400c93f5cad4b33abc1fe4c09"


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Unrecognised upstream profile: expected once: {old!r}")
    return text.replace(old, new)


def stage(dest):
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():
        raise ValueError("use a new path in an existing output directory")
    key = BASE / "archives/cutefish.key"
    if hashlib.sha256(key.read_bytes()).hexdigest() != KEY_SHA256:
        raise ValueError("Cutefish archive key changed; review it before building")
    # Assemble beside the destination; failed checks leave no half-built profile.
    with tempfile.TemporaryDirectory(prefix=".aura-stage-", dir=dest.parent) as tmp:
        tree = Path(tmp) / "profile"
        cfg = tree / "config"
        shutil.copytree(BASE, cfg)
        lists = cfg / "package-lists"
        desktop = lists / "desktop.list.chroot"
        text = replace_once(desktop.read_text(), "cutefish-computer-use\n", "")
        installer = "# Installer, with the boot loader programs it puts on the disk\n"
        if text.count(installer) != 1 or "cutefish-installer\n" not in text.split(installer)[1]:
            raise ValueError("Unrecognised upstream installer layout")
        desktop.write_text(text.split(installer)[0] + "# Aura early-boot artwork\nplymouth-themes\n")
        for path in ("bootloader-bios.list.binary", "bootloader.list.binary"):
            (lists / path).unlink()
        (cfg / "hooks/normal/0200-grub-theme.hook.binary").unlink()
        (cfg / "includes.chroot/usr/share/cutefish/fastfetch/logo.txt").unlink()
        fast = cfg / "includes.chroot/etc/xdg/fastfetch/config.jsonc"
        settings = json.loads(fast.read_text())
        settings["logo"] = {"type":"file", "source":"/usr/share/aura/fastfetch.txt",
                            "padding":{"left":2,"right":3}}
        fast.write_text(json.dumps(settings, indent=2) + "\n")
        archives = cfg / "archives/cutefish.list"
        src = replace_once(archives.read_text(), "deb https://download.cutefish.org/debian ",
                           f"deb [signed-by={FINGERPRINT}] https://download.cutefish.org/debian ")
        archives.write_text(src)
        shutil.copytree(OVERLAY, cfg, dirs_exist_ok=True)
        usr = cfg / "includes.chroot/usr/share/aura"
        subprocess.run([sys.executable, str(ROOT/"assets/art.py"), str(usr)], check=True)
        shutil.copy2(ROOT / "NOTICE.md", usr / "NOTICE.md")
        shutil.copy2(ROOT / "LICENSE", usr / "LICENSE")
        if dest.exists() or dest.is_symlink():
            raise ValueError("Destination was created while staging")
        tree.rename(dest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path)
    try:
        stage(ap.parse_args().output.absolute())
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(f"Aura profile: {err}")
