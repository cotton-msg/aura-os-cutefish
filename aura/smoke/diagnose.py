#!/usr/bin/env python3
"""Read-only guest diagnosis of the exact ISO. No guest network or target disk."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from PIL import Image, ImageOps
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


# Pixel templates derived from the exact previous run (51817493324):
# genuine 1280x800 BIOS VT2/VT3 prompt screenshots of the immutable 0.1 ISO.
# The separate rows contain only stock live banner/autologin/prompt and
# no private content. SHA-256 of their normalized 1-bit pixel masks, NOT
# fuzzy OCR, is the admission criterion; OCR is retained as corroboration.
REGIONS = {
    "banner": (0, 16, 320, 32),
    "login": (0, 32, 320, 48),
    "prompt": (0, 144, 104, 160),
    "cursor": (104, 144, 112, 160),
}
EXPECTED_BANNER = {
    2: "a8eca914bba5cab4c8ea1a6ec9510c0a84995b822cdfbc8892fc5d714375df76",
    3: "23454244f7fe5c24101c8bb3d3381f7f46a5e9614f7b3861fd28f49e5138a3de",
}
EXPECTED_LOGIN = "6737e4b556f8e35530dda11a446ca72ab511f557d50cec07cbcc26741a5e2a30"
EXPECTED_PROMPT = "890ce74a72e9db12ba9b842721b9413e450193f2af5fa59fecef3cfb2831cb97"
EXPECTED_CURSOR = {
    "374708fff7719dd5979ec875d56cd2286f6d3cf7ec317a3b25632aab28ec37bb",
    "4b7f9b12e71e443054cddf6e3972739d4dfc7e0d1dcf6701d9807bfe4fefdc49",
}


def screen_guard(frame, vt):
    """Match only the previously verified idle live console, including the VT."""
    result = {"vt": vt, "size": list(frame.size), "ready": False}
    if frame.size != (1280, 800) or vt not in EXPECTED_BANNER:
        return result
    mask = frame.convert("L").point(lambda x: 255 if x >= 96 else 0, "1")
    hashes = {name: hashlib.sha256(mask.crop(box).tobytes()).hexdigest()
              for name, box in REGIONS.items()}
    result.update(pixel_sha256=hashes, banner=hashes["banner"] == EXPECTED_BANNER[vt],
                  automatic_login=hashes["login"] == EXPECTED_LOGIN,
                  live_prompt=hashes["prompt"] == EXPECTED_PROMPT,
                  cursor=hashes["cursor"] in EXPECTED_CURSOR,
                  blank_tail=mask.crop((112, 144, 1280, 160)).getbbox() is None,
                  blank_below=mask.crop((0, 160, 1280, 800)).getbbox() is None)
    result["ready"] = all(result[name] for name in
                          ("banner", "automatic_login", "live_prompt", "cursor",
                           "blank_tail", "blank_below"))
    return result


def line_ocr(frame, name):
    """Cropped OCR is supporting evidence, never authority to type."""
    whitelist = ("aura@:$~ " if name == "prompt" else
                 "AuraOS0123456789.LivePrevwttylogin:()· ")
    crop = frame.convert("L").crop(REGIONS[name])
    enlarged = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.NEAREST)
    enlarged = ImageOps.expand(ImageOps.invert(enlarged), 20, fill=255)
    payload = io.BytesIO()
    enlarged.save(payload, format="PNG")
    completed = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7",
         "-c", f"tessedit_char_whitelist={whitelist}"],
        input=payload.getvalue(), capture_output=True, timeout=15, check=True)
    return completed.stdout.decode(errors="replace").strip()


def screenshot(qmp, scratch, out, stem, prompt_vt=None, corroborate=True):
    target = scratch / "screen.ppm"
    qmp.rpc("screendump", {"filename": str(target)})
    with Image.open(target) as frame:
        frame.load()
        frame.save(out / (stem + ".png"), format="PNG")
        if prompt_vt is None:
            return False
        guard = screen_guard(frame, prompt_vt)
        if corroborate and frame.size == (1280, 800):
            try:
                guard["cropped_ocr"] = {name:line_ocr(frame,name)
                                        for name in ("banner","login","prompt")}
            except (subprocess.SubprocessError, OSError) as exc:
                guard["ocr_error"] = str(exc)
    (out / (stem + ".json")).write_text(json.dumps(guard, indent=2) + "\n")
    print("Prompt guard:", json.dumps(guard), flush=True)
    return guard["ready"]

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
                    for vt in (2,3):
                        send(qmp, ["ctrl","alt",f"f{vt}"])
                        time.sleep(3)
                        if screenshot(qmp,scratch,output,f"vt{vt}-prompt",prompt_vt=vt):
                            selected = vt
                            break
                    if selected is None:
                        raise RuntimeError("No exact known live user shell screen; no guest command was injected")
                    report["shell_vt"] = selected
                    # Validate every key before beginning typing. A focused,
                    # live-only shell is the sole target. No credentials sent.
                    keys = [keycodes(char) for char in COMMAND]
                    # OCR can take seconds; re-check the live framebuffer
                    # immediately before typing, without another OCR delay.
                    if not screenshot(qmp,scratch,output,"guest-prompt-recheck",
                                      prompt_vt=selected,corroborate=False):
                        raise RuntimeError("Known prompt changed before input; no command injected")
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
