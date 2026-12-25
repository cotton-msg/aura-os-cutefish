from pathlib import Path
import sys
import base64
import json
import zlib
from PIL import Image
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose


class DiagnosticTests(unittest.TestCase):
    def fixture(self, vt):
        data = json.loads((Path(__file__).parent / "console_rows.json").read_text())[str(vt)]
        frame = Image.new("1", (1280,800))
        for name, box in diagnose.REGIONS.items():
            raw = zlib.decompress(base64.b64decode(data[name]))
            crop = Image.frombytes("1",(box[2]-box[0],box[3]-box[1]),raw)
            frame.paste(crop,(box[0],box[1]))
        return frame.convert("RGB")

    def test_verified_guest_console_rows(self):
        for vt in (2,3):
            self.assertTrue(diagnose.screen_guard(self.fixture(vt),vt)["ready"])
        # An independently blinking cursor does not alter the prompt identity.
        frame = self.fixture(2)
        frame.paste(self.fixture(3).crop(diagnose.REGIONS["cursor"]),(104,144))
        self.assertTrue(diagnose.screen_guard(frame,2)["ready"])

    def test_wrong_vt_resolution_or_banner_rejected(self):
        self.assertFalse(diagnose.screen_guard(self.fixture(2),3)["ready"])
        self.assertFalse(diagnose.screen_guard(self.fixture(2),1)["ready"])
        self.assertFalse(diagnose.screen_guard(self.fixture(2).resize((640,400)),2)["ready"])
        frame = self.fixture(2)
        frame.paste((0,0,0), diagnose.REGIONS["banner"])
        self.assertFalse(diagnose.screen_guard(frame,2)["ready"])

    def test_wrong_login_and_prompt_rejected(self):
        for row in ("login","prompt"):
            frame = self.fixture(2)
            frame.paste((0,0,0), diagnose.REGIONS[row])
            self.assertFalse(diagnose.screen_guard(frame,2)["ready"])

    def test_reject_command_or_output_after_prompt(self):
        for point in [(120,150),(0,175),(105,148)]:
            frame = self.fixture(2)
            frame.putpixel(point,(255,255,255))
            self.assertFalse(diagnose.screen_guard(frame,2)["ready"])

    def test_fixed_command_all_characters_are_supported(self):
        self.assertTrue(diagnose.COMMAND.startswith("sudo -n sh -c '"))
        self.assertTrue(diagnose.COMMAND.endswith("'"))
        for c in diagnose.COMMAND:
            self.assertTrue(diagnose.keycodes(c))
        self.assertEqual(diagnose.keycodes(">"), ["shift","dot"])
        self.assertEqual(diagnose.keycodes("@"), ["shift","2"])
        self.assertEqual(diagnose.keycodes("'"), ["apostrophe"])
        self.assertEqual(diagnose.keycodes("A"), ["shift","a"])
        with self.assertRaises(ValueError):
            diagnose.keycodes("☃")

    def test_fixed_scope_no_guest_mutations(self):
        allowed = {"stty","exec","echo","systemctl","ls","cat","loginctl","journalctl"}
        self.assertEqual({cmd.split()[0] for cmd in diagnose.COMMANDS},allowed)
        self.assertNotIn("restart", diagnose.COMMAND)
        for needed in ["graphical.target", "display-manager.service", "getty@tty2.service",
                       "/etc/cutefish-dm.conf","/dev/dri","loginctl","journalctl",
                       diagnose.BEGIN,diagnose.END]:
            self.assertIn(needed,diagnose.COMMAND)
