#!/usr/bin/env python3
"""Boot the original ISO's exact kernel/initrd directly; no keyboard input.

This is a diagnostic boot, not a BIOS/UEFI boot-loader test. The original
ISO bytes, guest storage and software are never changed.
"""
import argparse
from collections import OrderedDict, deque
import io
import hashlib
import json
import os
from pathlib import Path
import re
import resource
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
SCREENSHOT_BUDGET = 24 * 1024**2
LOG_LIMIT = 8 * 1024**2
FOCUS_LIMIT = 512 * 1024
MAX_FOCUS_LINE = 8192
# VM-only diagnostic profiles. Default retains the exact previous QEMU CPU.
CPU_PROFILES = {"baseline": "max",
                "llvmpipe-128": "max,avx=off,avx2=off,fma=off,f16c=off"}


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


def direct_argv(iso,kernel,initrd,temp,out,cpu_profile="baseline"):
    require(cpu_profile in CPU_PROFILES,"Unknown allowlisted virtual CPU profile")
    base=cmdline(iso,"bios",temp,out)
    base[base.index("-cpu")+1]=CPU_PROFILES[cpu_profile]
    # QEMU's direct-kernel option ROM starts the supplied original boot
    # files. Do not select the DVD bootloader's 'd' boot order in this mode.
    pos=base.index("-boot")
    del base[pos:pos+2]
    base += ["-kernel",str(kernel),"-initrd",str(initrd),"-append",APPEND]
    return base


class ScreenCollection:
    """Bound unique, genuine PNGs; retain the newest distinct framebuffer."""
    def __init__(self, output, budget=SCREENSHOT_BUDGET):
        self.output=output
        require(budget>0,"Invalid screenshot budget")
        self.budget=budget
        self.total=0
        self.retained=OrderedDict()
        self.frames=[]
        self.final_image=None

    def add(self, frame, seconds):
        # Include mode and dimensions: pixel bytes alone can alias.
        key=hashlib.sha256(repr((frame.mode,frame.size)).encode()+frame.tobytes()).hexdigest()
        record={"elapsed_seconds":seconds,"image":None,"size":list(frame.size),
                "pixel_sha256":key}
        if key in self.retained:
            name,length=self.retained[key]
            self.retained.move_to_end(key)
            record.update(image=name,deduplicated=True)
        else:
            encoded=io.BytesIO()
            frame.save(encoded,format="PNG")
            length=encoded.tell()
            require(length <= self.budget,"Single PNG exceeds screenshot budget")
            while self.total+length>self.budget:
                _,(old_name,old_length)=self.retained.popitem(last=False)
                (self.output/old_name).unlink()
                self.total-=old_length
                for earlier in self.frames:
                    if earlier["image"]==old_name:
                        earlier.update(image=None,evicted_to_keep_latest=True)
            name=f"screen-{seconds:03d}s.png"
            with (self.output/name).open("xb") as f:
                f.write(encoded.getbuffer())
            self.retained[key]=(name,length)
            self.total+=length
            record["image"]=name
        self.frames.append(record)
        self.final_image=record["image"]
        return record


def grab(qmp,scratch,collection,seconds):
    ppm=scratch/"frame.ppm"
    qmp.rpc("screendump",{"filename":str(ppm)})
    require(ppm.is_file() and 0<ppm.stat().st_size<=LOG_LIMIT,"Unexpected framebuffer file size")
    with Image.open(ppm) as frame:
        # QEMU RGB PPM is capped by the VM child file-size limit; validate
        # dimensions before decompressing any data in the host process.
        require(frame.format=="PPM" and frame.mode=="RGB"
                and 0<frame.width*frame.height*3<=LOG_LIMIT,"Unexpected framebuffer format/size")
        frame.load()
        return collection.add(frame,seconds)


def qemu_file_limit():
    """Hard per-file upper bound applied only to the QEMU child process."""
    _,hard=resource.getrlimit(resource.RLIMIT_FSIZE)
    cap=LOG_LIMIT if hard==resource.RLIM_INFINITY else min(LOG_LIMIT,hard)
    resource.setrlimit(resource.RLIMIT_FSIZE,(cap,cap))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))


def check_runtime(vm,output,until):
    # Poll while waiting for the next screenshot, not only after the VM exits.
    # RLIMIT_FSIZE independently bounds each QEMU-created file even if polling
    # is delayed; abort rather than concealing a cap-stopped log.
    while True:
        for name in ("serial.log","qemu.log"):
            path=output/name
            if path.exists() and path.stat().st_size>=LOG_LIMIT:
                raise RuntimeError(f"VM log hit runtime size limit: {name}")
        if vm.poll() is not None:
            raise RuntimeError(f"VM exited early: {vm.returncode}")
        now=time.monotonic()
        if now>=until:
            return
        time.sleep(min(1,until-now))


def cap_file(path,limit):
    require(limit>=64,"Invalid file byte limit")
    if not path.is_file():
        return 0
    size=path.stat().st_size
    if size>limit:
        marker=b"\n... log truncated ...\n"
        front=(limit-len(marker))//2
        back=limit-len(marker)-front
        with path.open("rb") as f:
            start=f.read(front)
            f.seek(-back,os.SEEK_END)
            tail=f.read(back)
        path.write_bytes(start+marker+tail)
    return size


def focused_excerpt(serial,destination,limit=FOCUS_LIMIT):
    # Stream bounded chunks; never read the whole serial or an unbounded line.
    # Keep the latest relevant guest text within the separate byte budget.
    require(limit>0,"Invalid focused log limit")
    relevant=re.compile(r"cutefish|display.manager|graphical.target|drm|virtio|egl|gbm|failed|pam|tty2|error",re.I)
    ansi=re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
    lines=deque()
    total=0
    with serial.open("rb") as f:
        remaining=LOG_LIMIT
        while remaining:
            raw=f.readline(min(65536,remaining))
            if not raw:
                break
            remaining-=len(raw)
            # Treat CR-delimited kernel/console output like newline-delimited.
            clean=ansi.sub("",raw.decode(errors="replace"))
            for line in clean.splitlines():
                if not relevant.search(line):
                    continue
                data=(line+"\n").encode()
                if len(data)>MAX_FOCUS_LINE:
                    marker=b" ... [focused line truncated]\n"
                    data=data[:MAX_FOCUS_LINE-len(marker)]+marker
                if len(data)>limit:
                    data=data[:limit-1]+b"\n"
                while lines and total+len(data)>limit:
                    total-=len(lines.popleft())
                lines.append(data)
                total+=len(data)
    with destination.open("wb") as f:
        for line in lines:
            f.write(line)
    return total


def finish_logs(output):
    """Cap both log files and create bounded focused serial evidence."""
    serial=output/"serial.log"
    sizes={"serial_original_bytes":cap_file(serial,LOG_LIMIT),
           "qemu_log_original_bytes":cap_file(output/"qemu.log",LOG_LIMIT),
           "focused_bytes":0}
    if serial.is_file():
        sizes["focused_bytes"]=focused_excerpt(serial,output/"serial-focused.txt")
    return sizes



def renderer_observations(serial):
    """Bounded, factual observations only; no automatic desktop verdict."""
    counts={"llvmpipe_renderer_events":0,"llvmpipe_vector_bits":[],
            "compositor_sigsegv_events":0,"compositor_started_events":0}
    widths=set()
    if not serial.is_file():
        return counts
    renderer=re.compile(r"cutefish-compositor\[\d+\]:.*GLES renderer: llvmpipe \(LLVM [^,]+, (128|256|512) bits\)")
    fault=re.compile(r"Process \d+ \(cutefish-compos\) of user \d+ terminated abnormally with signal 11/SEGV")
    started=re.compile(r"cutefish-compositor\[\d+\]:.*cutefish-compositor started, WAYLAND_DISPLAY=")
    with serial.open("rb") as f:
        remaining=LOG_LIMIT
        while remaining:
            raw=f.readline(min(65536,remaining))
            if not raw:
                break
            remaining-=len(raw)
            line=raw.decode(errors="replace")
            match=renderer.search(line)
            if match:
                counts["llvmpipe_renderer_events"]+=1
                widths.add(int(match[1]))
            if fault.search(line):
                counts["compositor_sigsegv_events"]+=1
            if started.search(line):
                counts["compositor_started_events"]+=1
    counts["llvmpipe_vector_bits"]=sorted(widths)
    return counts


def capture(iso,output,cpu_profile="baseline"):
    require(cpu_profile in CPU_PROFILES,"Unknown allowlisted virtual CPU profile")
    output.mkdir(parents=True,exist_ok=False)
    collection=ScreenCollection(output)
    report={"boot_mode":"direct-kernel","bios_uefi_bootloader_test":False,
            "cpu_profile":cpu_profile,"qemu_cpu":CPU_PROFILES[cpu_profile],
            "original_iso_unchanged":False,"desktop_verified":False,"frames":[]}
    try:
        with tempfile.TemporaryDirectory(prefix="aura-direct-") as directory:
            scratch=Path(directory)
            kernel,initrd=extract_verified_boot(iso,scratch,output)
            args=direct_argv(iso,kernel,initrd,scratch,output,cpu_profile)
            print("Starting original verified ISO direct-kernel diagnosis:",CPU_PROFILES[cpu_profile],"; no keyboard input.",flush=True)
            with (output/"qemu.log").open("wb") as error_log:
                vm=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                    stderr=error_log,bufsize=0,preexec_fn=qemu_file_limit,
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
                        check_runtime(vm,output,begin+elapsed)
                        grab(qmp,scratch,collection,elapsed)
                        check_runtime(vm,output,time.monotonic())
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
        report.update(finish_logs(output))
        report["frames"]=collection.frames
        report["final_image"]=collection.final_image
        report["screenshot_retained_bytes"]=collection.total
        report["serial_diagnostics_received"]=report["serial_original_bytes"]>0
        report.update(renderer_observations(output/"serial.log"))
        if cpu_profile=="llvmpipe-128":
            report["expected_128_bit_renderer_observed"]=report["llvmpipe_vector_bits"]==[128]
        print("Renderer observations:",{k:report[k] for k in ("llvmpipe_vector_bits","compositor_sigsegv_events","compositor_started_events")},flush=True)
        (output/"direct-boot.json").write_text(json.dumps(report,indent=2)+"\n")
    if report["serial_original_bytes"]==0:
        raise RuntimeError("No serial diagnostics arrived; review real framebuffer")
    if cpu_profile=="llvmpipe-128" and not report["expected_128_bit_renderer_observed"]:
        raise RuntimeError("Expected 128-bit llvmpipe renderer not verified; see actual serial/screen evidence")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--cpu-profile",choices=tuple(CPU_PROFILES),default="baseline")
    args=parser.parse_args()
    capture(args.iso.absolute(),args.output.resolve(),args.cpu_profile)


if __name__=="__main__":
    main()
