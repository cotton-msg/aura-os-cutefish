#!/usr/bin/env python3
"""Verify the exact, immutable, previously built ISO artifact, before booting."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import zipfile

STEM = "aura-os-0.1-preview-amd64"
ZIP_SHA = "2e42332309231105e4d61a3d16374b031860bf4db9101b3506fd8488d83a3e30"
ZIP_SIZE = 1628141015
ISO_SIZE = 1628110848
SOURCE_SHA = "ce7e8757a4b37ad1b0030a6da63bcc3884ae1cc7"
REQUIRED = {"cutefish-desktop", "cutefish-compositor", "cutefish-dm", "plymouth-themes", "live-boot"}
FORBIDDEN = {"cutefish-installer", "cutefish-computer-use"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify(archive, dest, evidence, *, zip_size=ZIP_SIZE, zip_sha=ZIP_SHA, iso_size=ISO_SIZE):
    require(archive.is_file() and not archive.is_symlink(), "ZIP must be a regular file")
    require(archive.stat().st_size == zip_size, "Unexpected ZIP size")
    require(sha256(archive) == zip_sha, "ZIP SHA-256 mismatch")
    require(not dest.exists() and not dest.is_symlink(), "Destination must not exist")
    limits = {f"{STEM}.iso": iso_size, f"{STEM}.iso.sha256": 256, f"{STEM}.packages": 4 * 1024**2}
    with zipfile.ZipFile(archive) as z:
        records = z.infolist()
        require(len(records) == len(limits) and {r.filename for r in records} == set(limits),
                "Unexpected paths, entries or duplicates in ZIP")
        for record in records:
            kind = stat.S_IFMT(record.external_attr >> 16)
            require(not record.is_dir() and kind in (0, stat.S_IFREG),
                    "ZIP entry must be a regular file")
            require(0 < record.file_size <= limits[record.filename], "Unexpected entry size")
        require(z.getinfo(f"{STEM}.iso").file_size == iso_size, "Unexpected ISO size")
        dest.mkdir(mode=0o700)
        for record in records:
            # Whitelisted, flat paths only; exclusive creation. zipfile verifies CRC when reading.
            with z.open(record) as src, (dest / record.filename).open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024**2)
    checksum_text = (dest / f"{STEM}.iso.sha256").read_text(encoding="ascii")
    match = re.fullmatch(r"([0-9a-f]{64}) [ *]" + re.escape(STEM) + r"\.iso\n?", checksum_text)
    require(match is not None, "Invalid ISO checksum manifest")
    iso = dest / f"{STEM}.iso"
    require(iso.stat().st_size == iso_size, "ISO size mismatch")
    digest = sha256(iso)
    require(digest == match[1], "ISO SHA-256 mismatch")
    manifest = dest / f"{STEM}.packages"
    rows = [line.split() for line in manifest.read_text().splitlines() if line.strip()]
    require(bool(rows) and all(len(row) >= 2 for row in rows), "Invalid package manifest")
    package_names = {row[0].split(":")[0] for row in rows}
    require(REQUIRED <= package_names, "Required packages missing: " + repr(REQUIRED - package_names))
    require(not (FORBIDDEN & package_names), "Installer/remote management present")
    result = {
        "source_commit": SOURCE_SHA, "build_run_id": 51810890491, "artifact_id": 17859126164,
        "zip_size_bytes": zip_size, "zip_sha256": zip_sha, "iso_size_bytes": iso_size,
        "iso_sha256": digest, "manifest_package_count": len(package_names),
        "checked_packages": sorted(REQUIRED),
        "excluded_packages": sorted(FORBIDDEN),
        "boot_status": "not yet reviewed",
    }
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "verified.json").write_text(json.dumps(result, indent=2) + "\n")
    shutil.copyfile(manifest, evidence / manifest.name)
    shutil.copyfile(dest / f"{STEM}.iso.sha256", evidence / f"{STEM}.iso.sha256")
    print(json.dumps(result, indent=2), flush=True)
    return iso


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("download_dir", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    files = [p for p in args.download_dir.rglob("*") if p.is_file()]
    require(len(files) == 1 and zipfile.is_zipfile(files[0]), "Expected one intact downloaded ZIP")
    verify(files[0], args.destination, args.evidence)


if __name__ == "__main__":
    main()
