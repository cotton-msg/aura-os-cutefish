# Aura OS 0.1 — independent ISO verification and boot capture

This manual, artifact-only job checks the *same* original ZIP created by run
[51810890491](https://github.com/cotton-msg/aura-os-cutefish/actions/runs/51810890491).
It uses immutable artifact ID **17859126164**, exact ZIP size 1,628,141,015
bytes, SHA-256 `2e42332309231105e4d61a3d16374b031860bf4db9101b3506fd8488d83a3e30`,
and ISO size 1,628,110,848 bytes from the original xorriso sector count.

Official actions/download-artifact v8.0.2 downloads the original archive
without unpacking it and errors on any digest mismatch. The separate
verification script compares the expected digest, safely extracts exactly three
expected regular files and checks ISO against its in-archive SHA-256 and
the package manifest. It fails closed if the installer or remote management
packages appear in the manifest. The original source SHA is recorded in
`verified.json`.

A standard Ubuntu hosted runner starts two QEMU TCG guests in sequence for
up to 270 sec per firmware: SeaBIOS and OVMF (non-Secure-Boot). It attaches
only the read-only verified DVD image; UEFI gets its own temporary variables
file. Guest network is disabled. No target disks, device passthrough, folders,
tokens or real installer are attached. Screenshots are actual guest framebuffers,
not generated previews. Repeated, identical pixel frames are deduplicated. PNG collection is bounded to 24 MiB per guest; each serial/error log is truncated to 2 MiB if necessary.
CI checks *collection* completion, not a successful desktop boot: inspect
`capture.json`, serial/QEMU logs, all screenshots, and record a manual boot
verdict. A black screen, boot loop, or compositor error is a test finding,
not a reason to label this ISO ready.

Output is a separate small QA artifact named `aura-os-0.1-vm-evidence` with
7-day retention. No release, deploy or upstream publishing. The original
ISO artifact expires 2027-01-01. Run only on the public project's standard
free runner, with the original workflow artifact still available.

## Graphical boot follow-up

The original smoke run reached a real aura shell on tty2 (not the desktop).
Cutefish DM v1.0 uses greeter VT1 and desktop VT2; it conflicts with getty
on VT1 only. A tty2 console does not establish whether graphical.target,
the display manager, getty contention or the virtual GPU caused failure.

The manual **Diagnose Aura OS graphical boot (verified ISO)** workflow
reuses the exact ISO without rebuilding it. First it records its natural
boot. On the isolated BIOS guest it inspects VTs 1–3, then sends a fixed,
read-only diagnostic command only after exact normalized pixel hashes match the previously verified live-user banner, automatic login and empty prompt on VT2 or VT3. The cropped 4× OCR is logged separately for corroboration; it cannot authorise typing.
The fixed script examines systemd, DM, logind, DRM and guest journal; it
sends the report to the emulated serial output. It does not restart or
install services, send credentials, mount hard disks or connect a NIC. If a valid
prompt cannot be found, it leaves screenshots and fails visibly. Review
the actual logs and VT captures before changing any OS configuration.

Guard references: run 51817493324, real BIOS `vt2-prompt.png` and
`vt3-prompt.png`, manually inspected. Their 1280×800 guest frames
proved the exact banner, separate automatic-login row and empty
`aura@aura:~$` prompt. Pixel checks only permit the observed cursor
blink states, require a blank prompt tail and a blank area below it,
and reject other VTs / resolutions / changed prompt pixels.

### Short, verified console input after QMP timing failure

Run 51820233502 captured the correct idle live console but the long QMP
command was visibly truncated/corrupted and the serial log was empty.
The failure does not establish a Cutefish or GPU cause.

The original live ISO is SHA-verified again, never repacked. The runner
creates one separate tiny **read-only, nonbootable** optical volume `D`
containing only our fixed `d.sh` (pinned SHA-256); xorriso independently
extracts and verifies its bytes and volume ID before connecting it on
AHCI port 1, while the original DVD is on port 0. QMP checks exactly two
removable read-only devices. No HDD, host directory or NIC is attached.

Only two commands can be typed, after recognising the exact guest prompt:

    sudo -n mount -rL D /mnt
    sudo -n sh /mnt/d.sh

The first command mounts only the temporary guest optical volume read-only.
The second is allowed only after its successful, empty-output return to
the next console prompt. Each key is paced and verified against the
previously observed actual guest 8×16 glyph masks before sending another;
the complete input row must match before Enter. On any mismatch or
timeout, the script saves the real screen and aborts **without Enter**
for that incomplete command. Guest d.sh checks read-only optical source
and label, then emits serial begin/end markers and its SHA-256. No
logins/passwords, repair action or additional guest commands.

### Direct kernel serial diagnostic (no simulated keyboard)

Run 51822707417 used two verified optical devices, but even the very first
QMP-injected character never appeared. The before/after real framebuffer
images were pixel-identical and the fail-closed guard prevented Enter.
No conclusion about the graphics failure was possible from that run.

The manual **Diagnose Aura OS by direct kernel boot (serial)** job takes
a different approach. It validates the original immutable ZIP digest and
ISO digest/length, and reads only the known Linux 6.12.122 amd64 kernel,
matching initrd and image checksum metadata via xorriso (no ISO mount).
The regular-file paths, lengths, checksum manifest entries and x86 Linux
boot header are checked. The original boot parameters from the pinned
build profile are retained; only local serial console and diagnostic
verbosity parameters are appended. Systemd 257 supports
`systemd.journald.forward_to_console` and
`systemd.journald.max_level_console`; the last serial console receives
the guest journal automatically. No extra optical medium, guest keyboard,
host folder, target hard drive or network is added.

QEMU TCG directly starts those verified kernel/initrd bytes, with the
original read-only Aura ISO as the sole guest block device. It captures
real framebuffers throughout, the raw serial log and focused DM/DRM
lines. It verifies the original ISO remains unchanged before returning.
This is **not** a BIOS/UEFI bootloader test, and is not an installation
or desktop success assertion. Review the real serial and screenshot
evidence. If automatic forwarding still cannot establish the exact
failure, a separately built instrumented QA-only live image with a
read-only status collector is the appropriate next step; do not overwrite
the original artifact or guess at a production fix.

Direct diagnostic evidence bounds: the QEMU child gets a hard per-file
8 MiB `RLIMIT_FSIZE` (core dumps disabled); host polls serial and QEMU
stderr size every second and aborts at the cap. A normal 1280×800 guest
PPM is about 3 MiB. PPM dimensions/format are checked before loading.
Retained unique PNGs total at most 24 MiB; identical frames reference
one PNG. If needed, evict the oldest retained PNG(s) while keeping the
latest distinct real framebuffer, and record evictions/final filename
in `direct-boot.json`. Both logs are capped defensively after exit, and
the focused serial excerpt streams bounded chunks/lines into a 512 KiB
latest-match budget. Size-triggered failures remain visible in QA evidence.

### One VM-only llvmpipe A/B diagnostic

Original run [51825610877](https://github.com/cotton-msg/aura-os-cutefish/actions/runs/51825610877)
verified the immutable ISO and kernel/initrd. Graphical target and the
Cutefish compositor started. The real serial log showed DRM virtio_gpu,
atomic modesetting, Virtual-1 1280×800, Mesa EGL and **llvmpipe LLVM
19.1.7, 256-bit**. Fifteen recurring compositor SIGSEGVs followed; no
desktop was verified.

Offline symbolization using exact Debian-signed mesa-libgallium and its
matching debug-symbol package (both 25.0.7-2+deb13u1, build ID
f34ab849e878d8ffbbb15533a597ca31ebd583ec) mapped actual recorded fault
offsets to `lp_rast_shade_tile` / `rasterize_scene` / `thread_function`;
the main-thread stack included LLVMBuildBitCast, `visit_alu`,
`lp_build_nir_llvm`, `generate_fragment`, `llvmpipe_update_fs` and
`llvmpipe_draw_vbo`. A separate stack included
`lp_build_intrinsic_binary_anylength`. Relevant exact source:
[Debian Mesa Gallivm native-width selection](https://sources.debian.org/src/mesa/25.0.7-2%2Bdeb13u1/src/gallium/auxiliary/gallivm/lp_bld_init_common.c/).
[Debian Mesa CPU capability detection](https://sources.debian.org/src/mesa/25.0.7-2%2Bdeb13u1/src/util/u_cpu_detect.c/) sets 128 by default, 256 when AVX is present, and 512 when AVX512F is present. The default native vector width is the detected maximum capped at 256;
this is a renderer/JIT fault under this particular virtual configuration,
not proof of a fault on real hardware or an explanation of the exact root
cause.

The next manual direct diagnostic changes **one QEMU CPU argument only**:
`max,avx=off,avx2=off,fma=off,f16c=off`. The original verified ISO,
kernel/initrd, virtual GPU, machine, RAM, 2 vCPUs, logging arguments and
capture timings stay the same. No change to firmware, driver packages,
system-wide Mesa settings, PAM, production profile or hardware. The
baseline CLI default remains `max`. This is a fixed allowlisted VM-only
experiment, not a released repair. Verify the actual renderer reports 128
bits in guest serial output; if not, fail visibly. The JSON reports
observed vector widths, compositor starts and SIGSEGV events, but never
automatically claims a desktop. Compare real framebuffer and serial
logs against the original baseline before deciding what to change.
