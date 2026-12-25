import hashlib
import json
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
A = ROOT / "aura"
ENTRY = A / "build.sh"

class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.target = Path(cls.tmp.name) / "new"
        subprocess.run([ENTRY, "--prepare", cls.target], check=True)
        cls.cfg = cls.target / "config"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_existing_destination_rejected_unchanged(self):
        marker = self.target / "keep"
        marker.write_text("unchanged")
        result = subprocess.run([ENTRY, "--prepare", self.target], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(marker.read_text(), "unchanged")

    def test_release(self):
        info = (self.cfg/"includes.chroot/usr/share/aura/os-release").read_text()
        self.assertIn("ID=aura\n",info)
        self.assertIn("VERSION_CODENAME=trixie\n",info)
        self.assertIn("Live Preview",info)
        self.assertIn("signed-by=5F527F0CB9764BA0AF99BAE5F4A430BC9E1091A7", (self.cfg/"archives/cutefish.list").read_text())
        self.assertEqual(hashlib.sha256((self.cfg/"archives/cutefish.key").read_bytes()).hexdigest(),
                         "70f0426c43a1dc2333ee7795869c1b5b4e9a9a26f4bc2bc8772286af982aa02a")

    def test_live_only(self):
        packages = (self.cfg/"package-lists/desktop.list.chroot").read_text().splitlines()
        for excluded in ("cutefish-installer", "cutefish-computer-use", "os-prober"):
            self.assertNotIn(excluded, packages)
        self.assertIn("cutefish-desktop", packages)
        self.assertIn("plymouth-themes", packages)
        self.assertIn("cutefish-installer", (ROOT/"iso/config/package-lists/desktop.list.chroot").read_text().splitlines())
        self.assertFalse(any((self.cfg/"package-lists").glob("*.list.binary")))
        self.assertNotIn("trusted=yes", (self.cfg/"archives/cutefish.list").read_text())
        self.assertIn("--debian-installer none", ENTRY.read_text())
        self.assertIn("--apt-secure true", ENTRY.read_text())

    def test_assets_and_paths(self):
        share = self.cfg/"includes.chroot/usr/share/aura"
        for name,size in [("first-light.jpg",(1920,1080)),("mark.png",(320,86))]:
            with Image.open(share/name) as image:
                self.assertEqual(image.size,size)
                image.verify()
        ff = json.loads((self.cfg/"includes.chroot/etc/xdg/fastfetch/config.jsonc").read_text())
        self.assertTrue((self.cfg/"includes.chroot"/ff["logo"]["source"].lstrip("/")).is_file())

    def test_refuses_unsafe_build(self):
        path = self.target/"must-not-be-created"
        result = subprocess.run([ENTRY,"--build",path],env={**os.environ,"AURA_DISPOSABLE_BUILDER":"0"},capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(path.exists())

    def test_bios_uefi_menu_fixtures(self):
        with tempfile.TemporaryDirectory() as t:
            binary=Path(t)
            grub = binary/"boot/grub/grub.cfg"
            syslinux = binary/"isolinux/live.cfg"
            for p in (grub,syslinux): p.parent.mkdir(parents=True)
            grub.write_text('menuentry "Live system (amd64)" --hotkey=l {\n linux /live/vmlinuz boot=live components\n}\n')
            syslinux.write_text('label live\n menu label ^Live system (amd64)\n append boot=live components\n')
            subprocess.run([self.cfg/"hooks/normal/0990-aura-menu.hook.binary"],cwd=binary,check=True)
            self.assertIn('menuentry "Aura OS Live (amd64)" --hotkey=l',grub.read_text())
            self.assertIn('menu label ^Aura OS Live (amd64)',syslinux.read_text())
            self.assertIn('linux /live/vmlinuz boot=live components',grub.read_text())
            self.assertTrue((binary/".disk/info").read_text().startswith("Aura OS"))
        self.assertTrue(os.access(self.cfg/"hooks/normal/0900-aura.hook.chroot",os.X_OK))

    def test_workflow_contains_no_publish(self):
        active=list((ROOT/".github/workflows").glob("*.yml"))
        self.assertEqual({p.name for p in active}, {"aura-preview.yml", "aura-smoke.yml", "aura-diagnose.yml", "aura-direct-debug.yml"})
        for path in active:
            self.verify_artifact_only_workflow(path.read_text())

    def verify_artifact_only_workflow(self, content):
        for forbidden in ("secrets.", "id-token: write", "aws s3", "contents: write", "self-hosted\n", "schedule:", "push:"):
            self.assertNotIn(forbidden,content)
        self.assertIn("workflow_dispatch:", content)
        self.assertIn("persist-credentials: false", content)
