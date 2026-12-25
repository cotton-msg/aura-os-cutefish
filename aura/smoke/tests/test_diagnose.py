from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose


class DiagnosticTests(unittest.TestCase):
    def test_only_real_prompt_is_accepted(self):
        self.assertTrue(diagnose.console_ready("Aura OS 0.1 Live Preview\naura@aura:~$\n"))
        for text in ["Aura OS 0.1 Live Preview aura tty2\naura login:",
                     "aura@aura:~$ sudo something",
                     "aura@other:~$", "aura@aura:~#", "aura@aura:~$ echo"]:
            self.assertFalse(diagnose.console_ready(text))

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
