#!/usr/bin/env python3
"""Boot the original ISO's exact kernel/initrd directly; no keyboard input.

This is a diagnostic boot, not a BIOS/UEFI boot-loader test. The original
ISO bytes, guest storage and software are never changed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from PIL import Image
from boot import Qmp, cmdline
from verify import ISO_SIZE, sha256

ISO_SHA = "13e76e602cb560624f846e8fa99aafdc1a922e73f369140733fce8b7777f0b25"
KERNEL = "/live/vmlinuz-6.12.122+deb13-amd64"
INITRD = "/live/initrd.img-6.12.122+deb13-amd64"
MANIFEST = "/sha256sum.txt"
PATHS = {KERNEL: 32*1024**2, INITRD: 512*1024**2, MANIFEST: 4*1024**2}
ORIGINAL_ARGS = ("boot=live components quiet splash plymouth.force-scale=1 "
                 "username=aura hostname=aura nouveau.atomic=1")
# tty0 remains usable for a genuine framebuffer. The last console routes
# /dev/console (journald's console output) to the emulated COM1 file.
DIAG_ARGS = ("console=tty0 console=ttyS0,115200n8 loglevel=6 systemd.show_status=1 "
             "systemd.log_level=info systemd.journald.forward_to_console=1 "
             "systemd.journald.max_level_console=info")
APPEND = ORIGINAL_ARGS + " " + DIAG_ARGS
CAPTURES = (5, 25, 55, 100, 160, 215, 285)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def xorriso_call(xorriso, *args):
    return subprocess.run([xorriso,*map(str,args)], check=True, capture_output=True,
                          timeout=60, text=True)


def parse_iso_listing(text):
    """Validate only the three known absolute paths and regular-file sizes."""
    found = {}
    for line in text.splitlines():
        # xorriso -lsdl prints Unix-style fields and a quoted exact image path.
        if not re.match(r"^[-dl]", line):
            continue
        meta, sep, path = line.rpartition(" '")
        require(bool(sep) and path.endswith("'"), "Unexpected ISO listing row")
        path = path[:-1]
        fields = meta.split()
        require(path in PATHS and path not in found, "Unexpected or duplicate ISO path")
        require(len(fields) >= 8 and len(fields[0]) == 10 and fields[0][0] == "-",
                "ISO boot item is not a regular file")
        require(fields[4].isdigit(), "Invalid ISO file size")
        size = int(fields[4])
        require(0 < size <= PATHS[path], "Unexpected ISO boot item size")
        found[path] = size
    require(set(found)==set(PATHS), "ISO boot paths missing")
    return found


def read_boot_hashes(manifest):
    expected = {}
    wanted = {"."+path:path for path in (KERNEL,INITRD)}
    for line in manifest.splitlines():
        # Do not interpret checksum-list paths, shell metacharacters, or
        # run sha256sum -c against arbitrary destinations.
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)",line)
        if match and match[2] in wanted:
            path=wanted[match[2]]
            require(path not in expected, "Duplicate boot file digest")
            expected[path]=match[1]
    require(set(expected)=={KERNEL,INITRD},"Missing pinned kernel/initrd digest in original ISO")
    return expected


def require_pinned_iso(iso, digest=ISO_SHA, length=ISO_SIZE):
    require(iso.is_file() and not iso.is_symlink(),"ISO path must be a regular file")
    require(iso.stat().st_size==length,"Original ISO size mismatch")
    require(sha256(iso)==digest,"Original ISO SHA-256 mismatch")


def extract_verified_boot(iso, scratch, evidence, *, xorriso="xorriso", digest=ISO_SHA, length=ISO_SIZE):
    """Only original live kernel/initrd plus checksum metadata; never mount ISO."""
    require_pinned_iso(iso,digest,length)
    listing=xorriso_call(xorriso,"-indev",iso,"-lsdl",*PATHS)
    sizes=parse_iso_listing(listing.stdout)
    files={MANIFEST:scratch/"checksums.txt",KERNEL:scratch/"kernel",INITRD:scratch/"initrd"}
    for path in (MANIFEST,KERNEL,INITRD):
        dest=files[path]
        require(not dest.exists() and not dest.is_symlink(),"Boot extraction destination exists")
        xorriso_call(xorriso,"-osirrox","on","-indev",iso,"-extract",path,dest)
        mode=dest.lstat().st_mode
        require(stat.S_ISREG(mode) and dest.stat().st_size==sizes[path],
                "Extracted boot item type/size mismatch")
        dest.chmod(0o444)
    expected=read_boot_hashes(files[MANIFEST].read_text(encoding="utf-8"))
    report={"original_iso_sha256":digest,"original_iso_size":length,"boot_mode":"direct-kernel",
            "kernel_args":APPEND,"verified_files":[]}
    for path in (KERNEL,INITRD):
        got=sha256(files[path])
        require(got==expected[path],"Original ISO boot item digest mismatch")
        report["verified_files"].append({"path":path,"size":sizes[path],"sha256":got})
    # Linux x86 boot protocol header: no arbitrary executables.
    with files[KERNEL].open("rb") as f:
        header=f.read(0x206)
    require(len(header)>=0x206 and header[0x1fe:0x200]==bytes.fromhex("55aa")
            and header[0x202:0x206]==b"HdrS","Not an x86 Linux boot kernel")
    (evidence/"verified-boot-files.json").write_text(json.dumps(report,indent=2)+"\n")
    return files[KERNEL],files[INITRD]


def direct_argv(iso,kernel,initrd,temp,out):
    base=cmdline(iso,"bios",temp,out)
    # QEMU's direct-kernel option ROM starts the supplied original boot
    # files. Do not select the DVD bootloader's 'd' boot order in this mode.
    pos=base.index("-boot")
    del base[pos:pos+2]
    base += ["-kernel",str(kernel),"-initrd",str(initrd),"-append",APPEND]
    return base


def grab(qmp,scratch,output,seconds):
    ppm=scratch/"frame.ppm"
    qmp.rpc("screendump",{"filename":str(ppm)})
    with Image.open(ppm) as frame:
        frame.load()
        target=output/f"screen-{seconds:03d}s.png"
        frame.save(target,format="PNG")
        return {"elapsed_seconds":seconds,"image":target.name,"size":list(frame.size),
                "pixel_sha256":hashlib.sha256(frame.tobytes()).hexdigest()}


def finish_logs(output):
    """Save bounded, guest-only serial evidence and a focused text excerpt."""
    limit=8*1024**2
    serial=output/"serial.log"
    if not serial.is_file():
        return 0
    size=serial.stat().st_size
    if size>limit:
        with serial.open("rb") as f:
            start=f.read(limit//2)
            f.seek(-limit//2,os.SEEK_END)
            tail=f.read()
        serial.write_bytes(start+b"\n... serial log truncated ...\n"+tail)
    content=serial.read_text(errors="replace")
    # Keep raw serial separately; no commands are interpreted from guest output.
    clean=re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]","",content)
    focus=[]
    for line in clean.splitlines():
        if re.search(r"cutefish|display.manager|graphical.target|drm|virtio|egl|gbm|failed|pam|tty2|error",line,re.I):
            focus.append(line)
    (output/"serial-focused.txt").write_text("\n".join(focus[-2000:])+"\n")
    return size


def capture(iso,output):
    output.mkdir(parents=True,exist_ok=False)
    report={"boot_mode":"direct-kernel","bios_uefi_bootloader_test":False,
            "original_iso_unchanged":False,"desktop_verified":False,"frames":[]}
    try:
        with tempfile.TemporaryDirectory(prefix="aura-direct-") as directory:
            scratch=Path(directory)
            kernel,initrd=extract_verified_boot(iso,scratch,output)
            args=direct_argv(iso,kernel,initrd,scratch,output)
            print("Starting direct kernel diagnostic of the exact verified original ISO; no keyboard input.",flush=True)
            with (output/"qemu.log").open("wb") as error_log:
                vm=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                    stderr=error_log,bufsize=0,
                                    env={"PATH":os.defpath,"LANG":"C","HOME":str(scratch)})
                qmp=None
                try:
                    qmp=Qmp(vm)
                    devices=qmp.rpc("query-block")
                    report["block_devices"]=[{"name":d.get("device"),"removable":d.get("removable"),
                                               "read_only":d.get("inserted",{}).get("ro")} for d in devices]
                    require(len(devices)==1 and devices[0].get("device")=="guestcd"
                            and devices[0].get("removable") and devices[0].get("inserted",{}).get("ro"),
                            "Expected only original read-only virtual CD")
                    begin=time.monotonic()
                    for elapsed in CAPTURES:
                        time.sleep(max(0,begin+elapsed-time.monotonic()))
                        if vm.poll() is not None:
                            raise RuntimeError(f"VM exited early: {vm.returncode}")
                        report["frames"].append(grab(qmp,scratch,output,elapsed))
                        serial=output/"serial.log"
                        print("Captured",elapsed,"s; serial bytes:",serial.stat().st_size if serial.exists() else 0,flush=True)
                    report["qmp_status"]=qmp.rpc("query-status")
                    report["capture_complete"]=True
                    qmp.rpc("quit")
                finally:
                    if qmp:qmp.close()
                    if vm.poll() is None:vm.terminate()
                    try:vm.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        vm.kill()
                        vm.wait(timeout=5)
        require_pinned_iso(iso)
        report["original_iso_unchanged"]=True
    except Exception as exc:
        report["capture_complete"]=False
        report["error"]=str(exc)
        raise
    finally:
        report["serial_original_bytes"]=finish_logs(output)
        report["serial_diagnostics_received"]=report["serial_original_bytes"]>0
        (output/"direct-boot.json").write_text(json.dumps(report,indent=2)+"\n")
    if report["serial_original_bytes"]==0:
        raise RuntimeError("No serial diagnostics arrived; review real framebuffer")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    capture(args.iso.absolute(),args.output.resolve())


if __name__=="__main__":
    main()
