from pathlib import Path
import tempfile
import subprocess
import sys
import os
import io
from PIL import Image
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

    def test_screenshot_budget_dedupe_and_latest_retained(self):
        # Actual PNG sizes for different solid colors, not hand-waved accounting.
        frames=[Image.new("RGB",(16,16),color) for color in ("red","blue","green")]
        def length(frame):
            buf=io.BytesIO()
            frame.save(buf,format="PNG")
            return buf.tell()
        budget=max(map(length,frames))
        collection=direct.ScreenCollection(self.root,budget=budget)
        first=collection.add(frames[0],5)
        duplicate=collection.add(frames[0],25)
        self.assertEqual(first["image"],duplicate["image"])
        self.assertTrue(duplicate["deduplicated"])
        self.assertEqual(len(list(self.root.glob("*.png"))),1)
        second=collection.add(frames[1],55)
        self.assertIsNone(first["image"])
        self.assertTrue(first["evicted_to_keep_latest"])
        self.assertIsNone(duplicate["image"])
        self.assertEqual(collection.final_image,second["image"])
        third=collection.add(frames[2],100)
        self.assertEqual(collection.final_image,third["image"])
        self.assertTrue((self.root/collection.final_image).exists())
        self.assertLessEqual(sum(p.stat().st_size for p in self.root.glob("*.png")),budget)

    def test_oversized_png_rejected_without_eviction(self):
        first=Image.new("RGB",(1,1),"black")
        buf=io.BytesIO()
        first.save(buf,format="PNG")
        collection=direct.ScreenCollection(self.root,budget=buf.tell())
        collection.add(first,5)
        latest=collection.final_image
        bigger=Image.new("RGB",(256,256),"white")
        with self.assertRaisesRegex(ValueError,"Single PNG exceeds"):
            collection.add(bigger,25)
        self.assertEqual(collection.final_image,latest)
        self.assertTrue((self.root/latest).is_file())

    def test_both_logs_bounded_and_focus_bytes_bounded(self):
        serial=self.root/"serial.log"
        qemu=self.root/"qemu.log"
        serial.write_bytes(b"drm " + b"a"*100000 + b"\n"+b"error final\n")
        qemu.write_bytes(b"begin"+b"x"*100000+b"tail")
        with patch.object(direct,"LOG_LIMIT",4096):
            sizes=direct.finish_logs(self.root)
        self.assertGreater(sizes["serial_original_bytes"],4096)
        self.assertGreater(sizes["qemu_log_original_bytes"],4096)
        self.assertEqual(serial.stat().st_size,4096)
        self.assertEqual(qemu.stat().st_size,4096)
        self.assertTrue(qemu.read_bytes().endswith(b"tail"))
        serial.write_bytes(b"drm " + b"z"*100000+b"\n"+b"error newest\n")
        focus=self.root/"focused.txt"
        used=direct.focused_excerpt(serial,focus,limit=128)
        self.assertEqual(focus.stat().st_size,used)
        self.assertLessEqual(used,128)
        self.assertIn(b"error newest",focus.read_bytes())

    def test_runtime_checks_fail_closed_and_resource_limit_is_hard(self):
        class Alive:
            def poll(self):
                return None
        log=self.root/"serial.log"
        log.write_bytes(b"x"*4096)
        with patch.object(direct,"LOG_LIMIT",4096):
            with self.assertRaisesRegex(RuntimeError,"runtime size limit"):
                direct.check_runtime(Alive(),self.root,0)
            target=self.root/"bounded-child"
            run=subprocess.run([sys.executable,"-c",
                                "from pathlib import Path; import sys; Path(sys.argv[1]).write_bytes(b'x'*8192)",
                                str(target)],preexec_fn=direct.qemu_file_limit,capture_output=True)
            self.assertNotEqual(run.returncode,0)
            self.assertLessEqual(target.stat().st_size,4096)

    def test_vm_vector_profile_only_changes_cpu_value(self):
        args=(self.root/"aura.iso",self.root/"kernel",self.root/"initrd",self.root,self.root)
        baseline=direct.direct_argv(*args)
        variant=direct.direct_argv(*args,cpu_profile="llvmpipe-128")
        self.assertEqual(len(baseline),len(variant))
        differences=[i for i,(a,b) in enumerate(zip(baseline,variant)) if a!=b]
        self.assertEqual(differences,[baseline.index("-cpu")+1])
        self.assertEqual(baseline[differences[0]],"max")
        self.assertEqual(variant[differences[0]],"max,avx=off,avx2=off,fma=off,f16c=off")
        self.assertEqual(variant[variant.index("-smp")+1],"2")
        self.assertIn("virtio-vga",variant)
        with self.assertRaises(ValueError):
            direct.direct_argv(*args,cpu_profile="untrusted-profile")

    def test_renderer_observations_distinguish_vector_width_and_crash(self):
        serial=self.root/"serial.log"
        serial.write_text(
            "[  103.701516] cutefish-compositor[1354]: cutefish.render: GLES renderer: llvmpipe (LLVM 19.1.7, 256 bits)\n"
            "[  108.350351] cutefish-compositor[1354]: cutefish.wayland: cutefish-compositor started, WAYLAND_DISPLAY=cutefish-0\n"
            "[  118.507065] systemd-coredump[1413]: Process 1354 (cutefish-compos) of user 1000 terminated abnormally with signal 11/SEGV, processing...\n"
            "[  128.126629] cutefish-compositor[1469]: cutefish.render: GLES renderer: llvmpipe (LLVM 19.1.7, 128 bits)\n"
        )
        result=direct.renderer_observations(serial)
        self.assertEqual(result["llvmpipe_vector_bits"],[128,256])
        self.assertEqual(result["llvmpipe_renderer_events"],2)
        self.assertEqual(result["compositor_sigsegv_events"],1)
        self.assertEqual(result["compositor_started_events"],1)
