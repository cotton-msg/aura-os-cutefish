#!/usr/bin/env python3
"""Collect actual guest screenshots from one verified, read-only ISO.

A successful process confirms capture only, not desktop readiness. A human
reviews the evidence. No guest network, host sharing, target disk or install.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import select
import subprocess
import tempfile
import time
from PIL import Image

CAPTURES = (1, 3, 5, 9, 15, 25, 45, 70, 100, 145, 210, 270)
MEMORY_MIB = 4096


def cmdline(iso, mode, temp, output, firmware=Path("/usr/share/OVMF")):
    # All callers use paths we own, never raw devices. Escape QEMU keyval commas.
    qpath = lambda p: str(p).replace(",", ",,")
    cmd = ["qemu-system-x86_64", "-machine", "q35,accel=tcg",
           "-cpu", "max", "-smp", "2", "-m", str(MEMORY_MIB),
           "-nodefaults", "-nic", "none", "-display", "none", "-monitor", "none",
           "-device", "virtio-vga", "-device", "qemu-xhci",
           "-device", "usb-kbd", "-device", "usb-tablet",
           "-no-reboot", "-no-shutdown", "-boot", "order=d",
           "-drive", "if=none,id=guestcd,format=raw,media=cdrom,readonly=on,file=" + qpath(iso),
           "-device", "ide-cd,drive=guestcd",
           "-qmp", "stdio",
           "-serial", "file:" + qpath(output / "serial.log")]
    if mode == "uefi":
        vars_path = temp / "nvram.fd"
        shutil.copyfile(firmware / "OVMF_VARS_4M.fd", vars_path)
        cmd += ["-drive", "if=pflash,unit=0,format=raw,readonly=on,file=" +
                qpath(firmware / "OVMF_CODE_4M.fd"),
                "-drive", "if=pflash,unit=1,format=raw,file=" + qpath(vars_path)]
    elif mode != "bios":
        raise ValueError(f"Unknown firmware mode: {mode}")
    return cmd


class Qmp:
    def __init__(self, process):
        self.vm = process
        self.buf = bytearray()
        hello = self.read()
        if "QMP" not in hello:
            raise RuntimeError("Invalid QMP greeting")
        self.rpc("qmp_capabilities")

    def read(self):
        deadline = time.monotonic() + 10
        while b"\n" not in self.buf:
            remaining = max(0, deadline - time.monotonic())
            ready, _, _ = select.select([self.vm.stdout], [], [], remaining)
            if not ready:
                raise RuntimeError("QMP response timed out")
            chunk = os.read(self.vm.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("QMP closed")
            self.buf.extend(chunk)
            if len(self.buf) > 1024**2:
                raise RuntimeError("Unexpectedly large QMP response")
        line, _, self.buf = self.buf.partition(b"\n")
        return json.loads(line)

    def rpc(self, command, arguments=None):
        self.vm.stdin.write((json.dumps({"execute": command, "arguments": arguments or {}}) + "\n").encode())
        self.vm.stdin.flush()
        while True:
            result = self.read()
            if "return" in result:
                return result["return"]
            if "error" in result:
                raise RuntimeError(result["error"])

    def close(self):
        self.vm.stdin.close()
        self.vm.stdout.close()


def capture(iso, output, mode):
    output.mkdir(parents=True, exist_ok=False)
    report = {"firmware": mode, "frames": [], "desktop_verified": False}
    try:
        # Temporary writable UEFI variables only. The guest sees no hard drive.
        with tempfile.TemporaryDirectory(prefix="aura-") as directory:
            temp = Path(directory)
            cmd = cmdline(iso, mode, temp, output)
            print("Booting:", mode, flush=True)
            with (output / "qemu.log").open("wb") as error_log:
                vm = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=error_log, bufsize=0,
                                      # Don't pass runner auth/token variables to QEMU.
                                      env={"PATH": os.defpath, "LANG": "C", "HOME": str(temp)})
                qmp = None
                try:
                    qmp = Qmp(vm)
                    begin = time.monotonic()
                    seen = set()
                    stored_bytes = 0
                    for seconds in CAPTURES:
                        time.sleep(max(0, begin + seconds - time.monotonic()))
                        if vm.poll() is not None:
                            raise RuntimeError(f"QEMU exited early: {vm.returncode}")
                        ppm = temp / "frame.ppm"
                        qmp.rpc("screendump", {"filename": str(ppm)})
                        with Image.open(ppm) as frame:
                            frame.load()
                            key = hashlib.sha256(frame.tobytes() + repr(frame.size).encode()).hexdigest()
                            png_name = f"boot-{seconds:03d}s.png"
                            if key in seen:
                                png_name = None
                            else:
                                encoded = io.BytesIO()
                                frame.save(encoded, format="PNG")
                                if stored_bytes + encoded.tell() <= 24 * 1024**2:
                                    (output / png_name).write_bytes(encoded.getvalue())
                                    stored_bytes += encoded.tell()
                                else:
                                    png_name = None
                                    report["png_budget_reached"] = True
                            seen.add(key)
                            report["frames"].append({"seconds": seconds, "size": list(frame.size),
                                                      "pixel_sha256": key, "new_png": png_name})
                        print(mode, seconds, png_name or "unchanged screen", flush=True)
                    report["qmp_status"] = qmp.rpc("query-status")
                    report["capture_complete"] = True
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
        report["capture_complete"] = False
        report["error"] = str(error)
        raise
    finally:
        # Keep serial/error logs bounded in the final QA artifact.
        for name in ("serial.log", "qemu.log"):
            log = output / name
            if log.is_file() and log.stat().st_size > 2 * 1024**2:
                with log.open("rb") as f:
                    first = f.read(1024**2)
                    f.seek(-1024**2, 2)
                    tail = f.read()
                log.write_bytes(first + b"\n... log truncated ...\n" + tail)
        (output / "capture.json").write_text(json.dumps(report, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("mode", choices=("bios", "uefi"))
    args = parser.parse_args()
    iso = args.iso.resolve(strict=True)
    if not iso.is_file() or iso.suffix != ".iso":
        raise ValueError("Require a regular ISO file")
    capture(iso, args.output.resolve(), args.mode)


if __name__ == "__main__":
    main()
