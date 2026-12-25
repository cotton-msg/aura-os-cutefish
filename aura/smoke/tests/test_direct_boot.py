from pathlib import Path
import tempfile
import subprocess
import sys
import os
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import direct_boot as direct
from verify import sha256


class DirectBootTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name)

    def test_exact_boot_paths_and_sizes_only(self):
        lines=[
            f"-rw-r--r-- 1 0 0 512 Dec 25 14:31 '{direct.KERNEL}'",
            f"-rw-r--r-- 1 0 0 2048 Dec 25 14:31 '{direct.INITRD}'",
            f"-rw-r--r-- 1 0 0 256 Dec 25 14:31 '{direct.MANIFEST}'",
        ]
        self.assertEqual(direct.parse_iso_listing("\n".join(lines)),
                         {direct.KERNEL:512,direct.INITRD:2048,direct.MANIFEST:256})
        for bad in [
            lines[:2], [lines[0].replace("-rw-r--r--","lrwxrwxrwx"),*lines[1:]],
            [*lines,lines[0]], [lines[0].replace("512","999999999"),*lines[1:]],
            [lines[0].replace(direct.KERNEL,"/other"),*lines[1:]],
        ]:
            with self.assertRaises(ValueError):
                direct.parse_iso_listing("\n".join(bad))

    def test_internal_sha_parser_accepts_only_exact_boot_paths(self):
        k="a"*64; i="b"*64
        good=f"{k}  .{direct.KERNEL}\n{i}  .{direct.INITRD}\n"+"c"*64+"  ./other\n"
        self.assertEqual(direct.read_boot_hashes(good),{direct.KERNEL:k,direct.INITRD:i})
        for bad in [good+f"{k}  .{direct.KERNEL}\n",good.replace("."+direct.KERNEL,"../../kernel")]:
            with self.assertRaises(ValueError):
                direct.read_boot_hashes(bad)

    def test_exact_original_hash_checked_before_extraction(self):
        wrong=self.root/"wrong.iso";wrong.write_bytes(b"fixture")
        with self.assertRaisesRegex(ValueError,"Original ISO size mismatch"):
            direct.extract_verified_boot(wrong,self.root,self.root)
        with self.assertRaisesRegex(ValueError,"Original ISO SHA-256 mismatch"):
            direct.extract_verified_boot(wrong,self.root,self.root,length=7)

    def test_direct_boot_args_original_plus_logging_only(self):
        source=Path(direct.__file__).resolve().parents[1]/"build.sh"
        self.assertIn(f"--bootappend-live '{direct.ORIGINAL_ARGS}'",source.read_text())
        cmd=direct.direct_argv(self.root/"original.iso",self.root/"kernel",self.root/"initrd",self.root,self.root)
        self.assertEqual(cmd[cmd.index("-append")+1],direct.ORIGINAL_ARGS+" "+direct.DIAG_ARGS)
        for arg in ("init=/bin/sh","systemd.unit=rescue.target","systemd.debug_shell",
                    "rd.break","single","initrd=","persistent"):
            self.assertNotIn(arg,direct.APPEND)
        self.assertIn("console=ttyS0,115200n8",direct.APPEND)
        self.assertIn("systemd.journald.forward_to_console=1",direct.APPEND)
        self.assertNotIn("-boot",cmd)
        self.assertEqual(cmd[cmd.index("-nic")+1],"none")
        drives=[cmd[i+1] for i,a in enumerate(cmd) if a=="-drive"]
        self.assertEqual(len(drives),1)
        self.assertIn("media=cdrom,readonly=on",drives[0])

    def fixture_iso(self, *, mismatch=False, symlink=False):
        root=self.root/"tree";live=root/"live";live.mkdir(parents=True)
        kernel=root/direct.KERNEL.lstrip("/")
        initrd=root/direct.INITRD.lstrip("/")
        image=bytearray(1024)
        image[0x1fe:0x200]=bytes.fromhex("55aa")
        image[0x202:0x206]=b"HdrS"
        kernel.write_bytes(image)
        initrd.write_bytes(b"fake fixture not a real initrd")
        manifest=f"{'0'*64 if mismatch else sha256(kernel)}  .{direct.KERNEL}\n{sha256(initrd)}  .{direct.INITRD}\n"
        (root/"sha256sum.txt").write_text(manifest)
        if symlink:
            real=live/"other";kernel.rename(real);kernel.symlink_to("other")
        xorriso=os.environ.get("AURA_TEST_XORRISO","xorriso")
        iso=self.root/"fixture.iso"
        subprocess.run([xorriso,"-as","mkisofs","-quiet","-R","-V","FIXTURE","-o",str(iso),str(root)],
                       check=True,capture_output=True,timeout=30)
        dest=self.root/"extract"; dest.mkdir()
        evidence=self.root/"evidence"; evidence.mkdir()
        return iso,dest,evidence,xorriso

    def test_real_xorriso_extract_and_verify_fixture(self):
        iso,dest,evidence,xorriso=self.fixture_iso()
        k,i=direct.extract_verified_boot(iso,dest,evidence,xorriso=xorriso,
                                         digest=sha256(iso),length=iso.stat().st_size)
        self.assertEqual(k.read_bytes()[0x202:0x206],b"HdrS")
        self.assertTrue(i.is_file())
        self.assertTrue((evidence/"verified-boot-files.json").exists())
        self.assertEqual(k.stat().st_mode & 0o222,0)

    def test_real_xorriso_reject_checksum_mismatch(self):
        iso,dest,evidence,xorriso=self.fixture_iso(mismatch=True)
        with self.assertRaisesRegex(ValueError,"digest mismatch"):
            direct.extract_verified_boot(iso,dest,evidence,xorriso=xorriso,
                                         digest=sha256(iso),length=iso.stat().st_size)

    def test_real_xorriso_reject_symlink(self):
        iso,dest,evidence,xorriso=self.fixture_iso(symlink=True)
        with self.assertRaises(ValueError):
            direct.extract_verified_boot(iso,dest,evidence,xorriso=xorriso,
                                         digest=sha256(iso),length=iso.stat().st_size)
        self.assertFalse((dest/"kernel").exists())
