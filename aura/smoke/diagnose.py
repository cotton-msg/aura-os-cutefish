#!/usr/bin/env python3
"""Read-only guest diagnosis of the exact ISO. No guest network or target disk."""
import argparse
import hashlib
import io
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
from PIL import Image, ImageOps
from boot import Qmp, cmdline
from verify import sha256

BEGIN = "AURA_DIAG_BEGIN"
END = "AURA_DIAG_END"
# Two short shell commands only, both fixed. The complete diagnostic payload
# resides on a second guest-side read-only virtual CD (never a hard disk).
MOUNT_COMMAND = "sudo -n mount -rL D /mnt"
SCRIPT_COMMAND = "sudo -n sh /mnt/d.sh"
PAYLOAD_SHA256 = "27006858ab496ef8ad8a3fa9fb5e7e3d71efef1d1f22f65459c578bbaf2e53e9"
ISO_SHA256 = "13e76e602cb560624f846e8fa99aafdc1a922e73f369140733fce8b7777f0b25"

# The observed 8x16 console's exact glyph masks, transcribed from the
# already-verified VT2 banner/login/header/MOTD lines. Each byte is one
# 8-pixel row; no OCR guesses, no glyphs from other systems.
GLYPHS = {
    " ": "00000000000000000000000000000000",
    "-": "0000000000000000003c000000000000",
    ".": "00000000000000000000000018180000",
    "/": "00000000020204080810102040400000",
    "D": "00000000784442424242424244780000",
    "L": "000000004040404040404040407e0000",
    "d": "0000000202023a4642424242463a0000",
    "h": "0000004040405c624242424242420000",
    "m": "00000000000076494949494949490000",
    "n": "0000000000005c624242424242420000",
    "o": "0000000000003c4242424242423c0000",
    "r": "0000000000005c624240404040400000",
    "s": "0000000000003c4240300c02423c0000",
    "t": "000000001010107c10101010100c0000",
    "u": "000000000000424242424242463a0000",
}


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

def make_diagnostic_cd(scratch, evidence, *, xorriso="xorriso"):
    """Build and independently verify a tiny, non-bootable read-only ISO."""
    payload = Path(__file__).with_name("diagnose_payload.sh")
    if sha256(payload) != PAYLOAD_SHA256:
        raise ValueError("Fixed guest diagnostic payload changed")
    staging = scratch / "cd-content"
    staging.mkdir()
    (staging / "d.sh").write_bytes(payload.read_bytes())
    media = scratch / "diagnostic.iso"
    subprocess.run([xorriso,"-as","mkisofs","-quiet","-R","-V","D","-o",str(media),str(staging)],
                   check=True, capture_output=True, timeout=30)
    extracted = scratch / "verified-d.sh"
    subprocess.run([xorriso,"-osirrox","on","-indev",str(media),"-extract","/d.sh",str(extracted)],
                   check=True,capture_output=True,timeout=30)
    info = subprocess.run([xorriso,"-indev",str(media),"-pvd_info"],check=True,
                          capture_output=True,text=True,timeout=30)
    if not re.search(r"(?m)^Volume Id\s*:\s*D\s*$",info.stdout+info.stderr):
        raise ValueError("Unexpected diagnostic optical volume label")
    if sha256(extracted) != PAYLOAD_SHA256 or extracted.read_bytes() != payload.read_bytes():
        raise ValueError("Diagnostic optical payload mismatch")
    if not 0 < media.stat().st_size < 2 * 1024**2:
        raise ValueError("Unexpected diagnostic optical size")
    media.chmod(0o444)
    (evidence / "diagnostic-media.json").write_text(json.dumps({
        "label": "D", "payload_path": "/d.sh", "payload_sha256": PAYLOAD_SHA256,
        "read_only_optical": True, "media_size_bytes": media.stat().st_size,
        "media_sha256": sha256(media),
    },indent=2)+"\n")
    return media


def diagnostic_argv(iso, media, scratch, output):
    cmd = cmdline(iso,"bios",scratch,output)
    # q35 AHCI has one device per port. Keep the original boot DVD on
    # port 0 and the non-bootable diagnostic CD explicitly on port 1.
    cmd[cmd.index("ide-cd,drive=guestcd")] = "ide-cd,drive=guestcd,bus=ide.0,unit=0"
    # No host paths visible as directories in the guest. The only other
    # device is this verified, non-bootable, read-only optical medium.
    cmd.extend(["-drive","if=none,id=diagcd,format=raw,media=cdrom,readonly=on,file="+
                str(media).replace(",",",,"),"-device","ide-cd,drive=diagcd,bus=ide.1,unit=0"])
    return cmd


def line_pixels(mask, y, typed, *, cursor, blank_below):
    if any(c not in GLYPHS for c in typed):
        return False
    if hashlib.sha256(mask.crop((0,y,104,y+16)).tobytes()).hexdigest() != EXPECTED_PROMPT:
        return False
    x = 104
    for char in typed:
        if mask.crop((x,y,x+8,y+16)).tobytes() != bytes.fromhex(GLYPHS[char]):
            return False
        x += 8
    if x+8 > 1280:
        return False
    cursor_hash=hashlib.sha256(mask.crop((x,y,x+8,y+16)).tobytes()).hexdigest()
    allowed_cursor = EXPECTED_CURSOR if cursor else {"374708fff7719dd5979ec875d56cd2286f6d3cf7ec317a3b25632aab28ec37bb"}
    return (cursor_hash in allowed_cursor
            and mask.crop((x+8,y,1280,y+16)).getbbox() is None
            and (not blank_below or mask.crop((0,y+16,1280,800)).getbbox() is None))


def command_guard(frame, vt, row, typed):
    """Prove exact command text before more key input or Enter."""
    if frame.size != (1280,800) or vt not in EXPECTED_BANNER:
        return False
    if row not in (144,160):
        return False
    fixed = MOUNT_COMMAND if row == 144 else SCRIPT_COMMAND
    if not fixed.startswith(typed):
        return False
    mask=frame.convert("L").point(lambda x:255 if x>=96 else 0,"1")
    if hashlib.sha256(mask.crop(REGIONS["banner"]).tobytes()).hexdigest() != EXPECTED_BANNER[vt]:
        return False
    if hashlib.sha256(mask.crop(REGIONS["login"]).tobytes()).hexdigest() != EXPECTED_LOGIN:
        return False
    if row == 160 and not line_pixels(mask,144,MOUNT_COMMAND,cursor=False,blank_below=False):
        return False
    return line_pixels(mask,row,typed,cursor=True,blank_below=True)


def frame_now(qmp, scratch):
    target=scratch/"screen.ppm"
    qmp.rpc("screendump",{"filename":str(target)})
    with Image.open(target) as im:
        im.load()
        return im.copy()


def wait_exact(qmp,scratch,output,vt,row,typed,stem,*,seconds=8,save=False):
    """Never send another key until the previous prefix is visibly correct."""
    until=time.monotonic()+seconds
    while True:
        frame=frame_now(qmp,scratch)
        if command_guard(frame,vt,row,typed):
            if save:
                frame.save(output/(stem+".png"),format="PNG")
            return
        if time.monotonic() >= until:
            frame.save(output/(stem+"-REJECTED.png"),format="PNG")
            raise RuntimeError(f"Exact typed text not visible on row {row} ({len(typed)} characters); stopped before next key/Enter")
        time.sleep(.3)


def type_checked(qmp,scratch,output,vt,row,command,stem):
    fixed=MOUNT_COMMAND if row==144 else SCRIPT_COMMAND if row==160 else None
    if command != fixed:
        raise ValueError("Only the two fixed diagnostic commands are supported")
    wait_exact(qmp,scratch,output,vt,row,"",stem+"-start",seconds=12,save=True)
    for i,char in enumerate(command,1):
        # TCG input may be much slower than wall-clock QMP success.
        # Pace key releases and prove each character arrived; do not retry
        # a possibly delayed key, do not type over a mismatch.
        send(qmp,keycodes(char),hold=160)
        wait_exact(qmp,scratch,output,vt,row,command[:i],stem+f"-prefix-{i:02d}",seconds=6)
    # Retain exact final display proof. Enter is sent ONLY after this succeeds.
    wait_exact(qmp,scratch,output,vt,row,command,stem+"-typed",seconds=3,save=True)
    send(qmp,["ret"],hold=160)


def collect(iso, output):
    output.mkdir(parents=True, exist_ok=False)
    if sha256(iso) != ISO_SHA256:
        raise ValueError("Original live ISO SHA-256 mismatch")
    report = {"firmware":"bios","iso_unchanged":True,"network":False,"target_disk":False,
              "serial_begin":False,"serial_end":False,"desktop_verified":False}
    try:
        with tempfile.TemporaryDirectory(prefix="aura-diag-") as directory:
            scratch = Path(directory)
            media = make_diagnostic_cd(scratch,output)
            cmd = diagnostic_argv(iso,media,scratch,output)
            print("Booting original verified Aura ISO with one extra read-only diagnostic optical medium, no NIC/HDD.", flush=True)
            with (output / "qemu.log").open("wb") as error_log:
                vm = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=error_log, bufsize=0,
                                      env={"PATH":os.defpath,"LANG":"C","HOME":str(scratch)})
                qmp = None
                try:
                    qmp = Qmp(vm)
                    devices = qmp.rpc("query-block")
                    report["block_devices"] = [{"name":d.get("device"),"removable":d.get("removable"),
                                                "read_only":d.get("inserted",{}).get("ro")} for d in devices]
                    if len(devices)!=2 or {d.get("device") for d in devices}!={"guestcd","diagcd"} or not all(
                            d.get("removable") and d.get("inserted",{}).get("ro") for d in devices):
                        raise RuntimeError("VM does not have exactly two read-only optical devices")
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
                    # Guest prompt was recognised. Next prove every character
                    # of the short mount command on the real framebuffer.
                    type_checked(qmp,scratch,output,selected,144,MOUNT_COMMAND,"mount-command")
                    report["mount_command_verified_and_entered"] = True
                    # An output-free successful mount returns a fresh prompt on
                    # the next line. Errors/extra output fail closed, never run script.
                    type_checked(qmp,scratch,output,selected,160,SCRIPT_COMMAND,"script-command")
                    report["script_command_verified_and_entered"] = True
                    serial = output / "serial.log"
                    until = time.monotonic()+70
                    while time.monotonic()<until:
                        data = serial.read_text(errors="replace") if serial.exists() else ""
                        report["serial_begin"] = BEGIN in data.splitlines()
                        report["serial_end"] = END in data.splitlines()
                        report["payload_sha_verified"] = (PAYLOAD_SHA256+"  /mnt/d.sh") in data.splitlines()
                        if report["serial_begin"] and report["serial_end"] and report["payload_sha_verified"]:
                            break
                        time.sleep(2)
                    screenshot(qmp,scratch,output,"guest-command-result")
                    for vt in (1,2):
                        send(qmp,["ctrl","alt",f"f{vt}"])
                        time.sleep(2)
                        screenshot(qmp,scratch,output,f"vt{vt}-after")
                    if not (report["serial_begin"] and report["serial_end"] and report.get("payload_sha_verified")):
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
