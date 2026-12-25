from pathlib import Path
import sys
import base64
import json
import zlib
import tempfile
from unittest.mock import patch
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

    def text_frame(self, vt, mount_prefix="", script_prefix=None):
        frame=self.fixture(vt)
        # Reconstruct a deterministic console rendering using the observed
        # exact font glyphs, not an OCR string or an arbitrary Pillow font.
        frame.paste((0,0,0),(104,144,1280,160))
        def put(row,typed):
            for i,c in enumerate(typed):
                glyph=Image.frombytes("1",(8,16),bytes.fromhex(diagnose.GLYPHS[c])).convert("RGB")
                frame.paste(glyph,(104+8*i,row))
        put(144,mount_prefix)
        if script_prefix is not None:
            frame.paste(frame.crop((0,144,104,160)),(0,160))
            put(160,script_prefix)
        return frame

    def test_every_prefix_and_complete_command(self):
        for vt in (2,3):
            for i in range(len(diagnose.MOUNT_COMMAND)+1):
                prefix=diagnose.MOUNT_COMMAND[:i]
                frame=self.text_frame(vt,prefix)
                self.assertTrue(diagnose.command_guard(frame,vt,144,prefix))
            for i in range(len(diagnose.SCRIPT_COMMAND)+1):
                prefix=diagnose.SCRIPT_COMMAND[:i]
                frame=self.text_frame(vt,diagnose.MOUNT_COMMAND,prefix)
                self.assertTrue(diagnose.command_guard(frame,vt,160,prefix))

    def test_partial_or_wrong_text_never_authorises_enter(self):
        cmd=diagnose.MOUNT_COMMAND
        partial=self.text_frame(2,cmd[:-2])
        self.assertFalse(diagnose.command_guard(partial,2,144,cmd))
        frame=self.text_frame(2,cmd)
        frame.putpixel((108,150),tuple(255-x for x in frame.getpixel((108,150))))
        self.assertFalse(diagnose.command_guard(frame,2,144,cmd))
        frame=self.text_frame(2,cmd,diagnose.SCRIPT_COMMAND)
        self.assertFalse(diagnose.command_guard(frame,2,160,diagnose.SCRIPT_COMMAND[:-1]))
        self.assertFalse(diagnose.command_guard(frame,3,160,diagnose.SCRIPT_COMMAND))
        # Second command is never allowed unless mount command was exactly displayed.
        self.assertFalse(diagnose.command_guard(
            self.text_frame(2,cmd[:-1],diagnose.SCRIPT_COMMAND),2,160,diagnose.SCRIPT_COMMAND))

    def test_type_checked_fail_closed_before_enter(self):
        with patch.object(diagnose,"wait_exact",side_effect=[None,RuntimeError("dropped key")]),              patch.object(diagnose,"send") as send:
            with self.assertRaises(RuntimeError):
                diagnose.type_checked(None,None,None,2,144,diagnose.MOUNT_COMMAND,"test")
            self.assertEqual(send.call_count,1)
            self.assertNotEqual(send.call_args.args[1],["ret"])

    def test_fixed_commands_and_script(self):
        self.assertEqual(diagnose.MOUNT_COMMAND,"sudo -n mount -rL D /mnt")
        self.assertEqual(diagnose.SCRIPT_COMMAND,"sudo -n sh /mnt/d.sh")
        for c in diagnose.MOUNT_COMMAND+diagnose.SCRIPT_COMMAND:
            self.assertTrue(diagnose.keycodes(c))
            self.assertEqual(len(bytes.fromhex(diagnose.GLYPHS[c])),16)
        payload=Path(diagnose.__file__).with_name("diagnose_payload.sh")
        self.assertEqual(diagnose.sha256(payload),diagnose.PAYLOAD_SHA256)
        script=payload.read_text()
        for needed in ["graphical.target","display-manager.service","getty@tty2.service",
                       "/etc/cutefish-dm.conf","/dev/dri","loginctl","journalctl",
                       diagnose.BEGIN,diagnose.END,"*,ro,*","/dev/sr*","blkid -s LABEL"]:
            self.assertIn(needed,script)
        for forbidden in ["systemctl restart ","systemctl start ","systemctl enable ",
                          "systemctl disable ","\nrm -","\ncurl ","\nwget ","mkfs","fdisk"]:
            self.assertNotIn(forbidden,script)

    def test_two_read_only_optical_drives_no_guest_disk(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            cmd=diagnose.diagnostic_argv(p/"original.iso",p/"diagnostic.iso",p,p)
            drives=[cmd[i+1] for i,a in enumerate(cmd) if a=="-drive"]
            self.assertEqual(len(drives),2)
            self.assertTrue(all("media=cdrom,readonly=on" in d for d in drives))
            self.assertIn("id=guestcd",drives[0])
            self.assertIn("id=diagcd",drives[1])
            self.assertIn("ide-cd,drive=guestcd,bus=ide.0,unit=0",cmd)
            self.assertIn("ide-cd,drive=diagcd,bus=ide.1,unit=0",cmd)
            self.assertEqual(cmd[cmd.index("-nic")+1],"none")
            self.assertNotIn("-virtfs",cmd)
            self.assertNotIn("-hda",cmd)
