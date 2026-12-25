#!/usr/bin/env python3
"""Read-only guest diagnosis of the exact ISO. No guest network or target disk."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from PIL import Image
from boot import Qmp, cmdline

BEGIN = "AURA_DIAG_BEGIN"
END = "AURA_DIAG_END"
# Short, fixed, operator-authored command; nothing is interpolated from OCR or
# guest output. Only serial terminal settings are transiently adjusted.
COMMANDS = (
    "stty -F /dev/ttyS0 115200 clocal",
    "exec >/dev/ttyS0 2>&1",
    "echo " + BEGIN,
    "systemctl get-default",
    "systemctl is-active graphical.target display-manager.service cutefish-dm.service",
    "systemctl --no-pager status cutefish-dm.service getty@tty2.service",
    "systemctl --no-pager --failed",
    "ls -l /etc/systemd/system/display-manager.service /etc/systemd/system/default.target",
    "cat /proc/cmdline /etc/cutefish-dm.conf /sys/class/tty/tty0/active",
    "ls -l /dev/dri /usr/share/wayland-sessions",
    "loginctl list-sessions",
    "loginctl seat-status seat0",
    "journalctl -b --no-pager -u cutefish-dm -u getty@tty2 -u systemd-logind -n 150",
    "journalctl -b -k --no-pager -g drm -n 70",
    "echo " + END,
)
COMMAND = "sudo -n sh -c '" + "; ".join(COMMANDS) + "'"


def keycodes(char):
    """QEMU US QWERTY keycodes for the restricted fixed command alphabet."""
    if char.isascii() and char.islower():
        return [char]
    if char.isascii() and char.isupper():
        return ["shift", char.lower()]
    if char in "0123456789":
        return [char]
    regular = {" ": "spc", "\n": "ret", "-": "minus", "=": "equal",
               "'": "apostrophe", ";": "semicolon", "/": "slash", ".": "dot",
               ",": "comma", "\\": "backslash"}
    shifted = {"@": "2", "&": "7", ">": "dot", "<": "comma", "_": "minus",
               ":": "semicolon", "|": "backslash", '"': "apostrophe",
               "!": "1", "$": "4", "#": "3", "~": "grave_accent"}
    if char in regular:
        return [regular[char]]
    if char in shifted:
        return ["shift", shifted[char]]
    raise ValueError(f"Unsupported guest key: {char!r}")


def send(qmp, keys, hold=18):
    qmp.rpc("send-key", {"keys": [{"type":"qcode","data":k} for k in keys], "hold-time":hold})
    time.sleep((hold + 23)/1000)


def console_ready(text):
    # Require the known fresh live-user shell prompt, not merely a login label
    # or the image's marketing/title. Never type on an unrecognised screen.
    return bool(re.search(r"(?im)^\s*aura\s*@\s*aura\s*[:;]\s*~\s*\$\s*$", text))


def screenshot(qmp, scratch, out, stem, ocr=False):
    target = scratch / "screen.ppm"
    qmp.rpc("screendump", {"filename": str(target)})
    with Image.open(target) as frame:
        frame.load()
        frame.save(out / (stem + ".png"), format="PNG")
        if not ocr:
            return ""
        buf = io.BytesIO()
        frame.resize((frame.width*2, frame.height*2), Image.Resampling.NEAREST).save(buf, format="PNG")
    # OCR is solely a guard before injecting a fixed diagnostic command.
    chunks = []
    for mode in ("6", "11"):
        completed = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", mode],
                                   input=buf.getvalue(), capture_output=True, timeout=15, check=True)
        text = completed.stdout.decode(errors="replace")
        chunks.append(text)
        if console_ready(text):
            break
    text = "\n".join(chunks)
    (out / (stem + ".txt")).write_text(text)
    return text


def collect(iso, output):
    output.mkdir(parents=True, exist_ok=False)
    report = {"firmware":"bios","iso_unchanged":True,"network":False,"target_disk":False,
              "serial_begin":False,"serial_end":False,"desktop_verified":False}
    try:
        with tempfile.TemporaryDirectory(prefix="aura-diag-") as directory:
            scratch = Path(directory)
            cmd = cmdline(iso, "bios", scratch, output)
            print("Booting verified Aura OS without guest NIC or HDD.", flush=True)
            with (output / "qemu.log").open("wb") as error_log:
                vm = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=error_log, bufsize=0,
                                      env={"PATH":os.defpath,"LANG":"C","HOME":str(scratch)})
                qmp = None
                try:
                    qmp = Qmp(vm)
                    start = time.monotonic()
                    for elapsed in (5,45,100,170,215):
                        time.sleep(max(0,start+elapsed-time.monotonic()))
                        screenshot(qmp,scratch,output,f"natural-{elapsed:03d}s")
                    # The prior BIOS VM naturally reached VT2 as aura.
                    # Inspect actual graphical/greeter VT1 and VT2 plus VT3
                    # without making any guesses about the session's state.
                    for vt in (1,2,3):
                        send(qmp, ["ctrl","alt",f"f{vt}"])
                        time.sleep(3)
                        screenshot(qmp,scratch,output,f"vt{vt}-before")
                    selected = None
                    for vt in (2,3,1):
                        send(qmp, ["ctrl","alt",f"f{vt}"])
                        time.sleep(3)
                        text = screenshot(qmp,scratch,output,f"vt{vt}-prompt",ocr=True)
                        if console_ready(text):
                            selected = vt
                            break
                    if selected is None:
                        raise RuntimeError("No matching live user shell prompt; no guest command was injected")
                    report["shell_vt"] = selected
                    # Validate every key before beginning typing. A focused,
                    # live-only shell is the sole target. No credentials sent.
                    keys = [keycodes(char) for char in COMMAND]
                    print(f"Recognised Aura shell on VT{selected}. Collecting guest-only status.",flush=True)
                    for key in keys:
                        send(qmp, key)
                    screenshot(qmp,scratch,output,"guest-command-typed")
                    send(qmp, ["ret"])
                    serial = output / "serial.log"
                    until = time.monotonic()+70
                    while time.monotonic()<until:
                        data = serial.read_text(errors="replace") if serial.exists() else ""
                        report["serial_begin"] = BEGIN in data.splitlines()
                        report["serial_end"] = END in data.splitlines()
                        if report["serial_begin"] and report["serial_end"]:
                            break
                        time.sleep(2)
                    screenshot(qmp,scratch,output,"guest-command-result")
                    for vt in (1,2):
                        send(qmp,["ctrl","alt",f"f{vt}"])
                        time.sleep(2)
                        screenshot(qmp,scratch,output,f"vt{vt}-after")
                    if not (report["serial_begin"] and report["serial_end"]):
                        raise RuntimeError("Guest serial report incomplete; inspect screenshots")
                    print("Complete read-only serial report captured. Inspect logs before any fix.",flush=True)
                    qmp.rpc("quit")
                finally:
                    if qmp is not None:
                        qmp.close()
                    if vm.poll() is None:
                        vm.terminate()
                    try:
                        vm.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        vm.kill()
                        vm.wait(timeout=5)
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (output / "diagnose.json").write_text(json.dumps(report,indent=2)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    iso = args.iso.resolve(strict=True)
    if not iso.is_file() or iso.suffix != ".iso":
        raise ValueError("Require a regular verified .iso file")
    collect(iso,args.output.resolve())


if __name__ == "__main__":
    main()
