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
