import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

SMOKE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SMOKE))
import verify


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = b"fixture not a real ISO"
        self.checksum = hashlib.sha256(self.data).hexdigest()
        self.package_text = "".join(f"{p} 1.0\n" for p in sorted(verify.REQUIRED))
        self.files = {
            f"{verify.STEM}.iso": self.data,
            f"{verify.STEM}.iso.sha256": f"{self.checksum}  {verify.STEM}.iso\n",
            f"{verify.STEM}.packages": self.package_text,
        }

    def check(self, **params):
        archive = self.root / "fixture.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for name, data in self.files.items():
                z.writestr(name, data)
        values = {"zip_sha": verify.sha256(archive), "zip_size": archive.stat().st_size,
                  "iso_size": len(self.data), **params}
        return verify.verify(archive, self.root / "extract", self.root / "evidence", **values)

    def test_exact_verified_archive(self):
        iso = self.check()
        self.assertEqual(iso.read_bytes(), self.data)
        self.assertTrue((self.root / "evidence" / "verified.json").exists())

    def test_reject_wrong_zip_hash(self):
        with self.assertRaisesRegex(ValueError, "ZIP SHA-256 mismatch"):
            self.check(zip_sha="0" * 64)
        self.assertFalse((self.root / "extract").exists())

    def test_reject_path_traversal(self):
        iso = self.files.pop(f"{verify.STEM}.iso")
        self.files["../other.iso"] = iso
        with self.assertRaisesRegex(ValueError, "Unexpected paths"):
            self.check()
        self.assertFalse((self.root / "extract").exists())

    def test_reject_wrong_iso_digest(self):
        self.files[f"{verify.STEM}.iso.sha256"] = f"{'0'*64}  {verify.STEM}.iso\n"
        with self.assertRaisesRegex(ValueError, "ISO SHA-256 mismatch"):
            self.check()

    def test_reject_unexpected_installer(self):
        self.files[f"{verify.STEM}.packages"] += "cutefish-installer 1.0\n"
        with self.assertRaisesRegex(ValueError, "Installer/remote management present"):
            self.check()

    def test_reject_checksum_shell_instruction(self):
        self.files[f"{verify.STEM}.iso.sha256"] += "anything else\n"
        with self.assertRaisesRegex(ValueError, "Invalid ISO checksum manifest"):
            self.check()
