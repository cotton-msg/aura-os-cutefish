import os
from pathlib import Path
import sys
import tempfile
import unittest

SMOKE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SMOKE))
import boot


class BootArgumentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.iso = self.temp / "local.iso"
        self.iso.write_bytes(b"fixture")
        self.output = self.temp / "logs"
        self.output.mkdir()
        self.firmware = self.temp / "firmware"
        self.firmware.mkdir()
        (self.firmware / "OVMF_VARS_4M.fd").write_bytes(b"vars")

    def options(self, mode):
        cmd = boot.cmdline(self.iso, mode, self.temp, self.output, self.firmware)
        self.assertEqual(cmd[cmd.index("-nic")+1], "none")
        self.assertIn("q35,accel=tcg", cmd)
        self.assertIn("-nodefaults", cmd)
        self.assertNotIn("-virtfs", cmd)
        self.assertNotIn("-enable-kvm", cmd)
        self.assertNotIn("-hda", cmd)
        self.assertNotIn("-netdev", cmd)
        drives = [cmd[i+1] for i, opt in enumerate(cmd) if opt == "-drive"]
        self.assertEqual(drives[0], f"if=none,id=guestcd,format=raw,media=cdrom,readonly=on,file={self.iso}")
        return drives

    def test_bios_only_optical_media(self):
        self.assertEqual(len(self.options("bios")), 1)

    def test_uefi_only_temporary_vars_and_read_only_firmware(self):
        drives = self.options("uefi")
        self.assertEqual(len(drives), 3)
        self.assertIn("readonly=on", drives[1])
        self.assertEqual(drives[2], f"if=pflash,unit=1,format=raw,file={self.temp / 'nvram.fd'}")
        self.assertEqual((self.temp / "nvram.fd").read_bytes(), b"vars")
        self.assertNotEqual(self.firmware / "OVMF_VARS_4M.fd", self.temp / "nvram.fd")
