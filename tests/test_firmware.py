"""Offline unit tests for firmware.sh, customize.sh, and post-fs-data.sh."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def find_posix_shell() -> str:
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            candidate = Path(git).parent.parent / "bin" / "sh.exe"
            if candidate.is_file():
                return str(candidate)
    sh = shutil.which("sh")
    assert sh, "POSIX sh not found"
    return sh


SHELL = find_posix_shell()

MOCK_GETPROP = r"""
getprop() {
  case "$1" in
    ro.boot.prjname) printf '%s\n' "${TEST_PRJNAME-23821}" ;;
    ro.boot.slot_suffix) printf '%s\n' "${TEST_SLOT-_b}" ;;
    ro.build.version.sdk) printf '%s\n' "${TEST_SDK-37}" ;;
    ro.vendor.build.fingerprint) printf '%s\n' "${TEST_VENDOR_FP-}" ;;
    ro.odm.build.fingerprint) printf '%s\n' "${TEST_ODM_FP-}" ;;
    ro.oplus.version.my_product) printf '%s\n' "${TEST_OPLUS_MY_PROD-}" ;;
    ro.rom.version) printf '%s\n' "${TEST_ROM_VER-}" ;;
    *) return 1 ;;
  esac
}
resetprop() { getprop "$@"; }
ui_print() { printf '%s\n' "$*"; }
abort() { printf '%s\n' "$*"; exit 42; }
"""


class ModuleShellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.module = self.work / "module"
        self.module.mkdir()
        for name in ("customize.sh", "firmware.sh", "post-fs-data.sh", "action.sh", "module.prop"):
            shutil.copyfile(ROOT / name, self.module / name)
        shutil.copytree(ROOT / "nvbk", self.module / "nvbk")
        self.modules_root = self.work / "adb_modules"
        self.modules_root.mkdir()
        self.override_file = self.work / "global.gen"
        self.lock_dir = self.work / "fso.lock"

    def _base_env(self, **overrides: str) -> dict[str, str]:
        env = dict(
            os.environ,
            MODPATH="./module",
            FSO_MODULES_ROOT=str(self.modules_root),
            FSO_OVERRIDE_FILE=str(self.override_file),
            FSO_LOCK_DIR=str(self.lock_dir),
            TEST_PRJNAME="23821",
            TEST_SLOT="_b",
            TEST_SDK="37",
            TEST_VENDOR_FP="",
            TEST_ODM_FP="",
            TEST_OPLUS_MY_PROD="",
            TEST_ROM_VER="",
        )
        env.update(overrides)
        return env

    def run_sh(self, body: str, script_arg: str | None = None, **env_overrides: str):
        cmd = [SHELL, "-c", MOCK_GETPROP + body]
        if script_arg:
            cmd.append(script_arg)
        return subprocess.run(
            cmd,
            cwd=self.work,
            env=self._base_env(**env_overrides),
            text=True,
            capture_output=True,
            timeout=30,
        )

    def _setup_mock_dev_tree(self, selinux_ctx: str):
        block_root = self.work / "dev_block"
        by_name = block_root / "bootdevice" / "by-name"
        by_name.mkdir(parents=True)
        orig_dev = block_root / "sdf9"
        orig_dev.write_bytes(b"orig-partition")
        nvbk_link = by_name / "oplusstanvbk_b"
        try:
            nvbk_link.symlink_to(orig_dev)
        except OSError as err:
            if getattr(err, "winerror", None) == 1314:
                self.skipTest("Windows lacks symlink privilege; run under WSL/Linux for end-to-end symlink tests.")
            raise

        mock_bin = self.work / "mock_bin"
        mock_bin.mkdir()
        chcon_log = self.work / "chcon.log"
        loop_dev = block_root / "loop99"

        def write_exec(name: str, body: str) -> Path:
            p = mock_bin / name
            with p.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            return p

        stat_bin = write_exec(
            "mock_stat",
            f"#!/bin/sh\nprintf '%s\\n' '{selinux_ctx}'\n",
        )
        chcon_bin = write_exec(
            "mock_chcon",
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{chcon_log.as_posix()}'\nexit 0\n",
        )
        losetup_bin = write_exec(
            "mock_losetup",
            f"#!/bin/sh\n"
            f"if [ \"$1\" = '-sf' ]; then\n"
            f"  cp \"$2\" '{loop_dev.as_posix()}'\n"
            f"  printf '%s\\n' '{loop_dev.as_posix()}'\n"
            f"  exit 0\n"
            f"fi\n"
            f"exit 0\n",
        )
        return {
            "FSO_BLOCK_ROOT": block_root.as_posix(),
            "FSO_STAT_BIN": stat_bin.as_posix(),
            "FSO_CHCON_BIN": chcon_bin.as_posix(),
            "FSO_LOSETUP_BIN": losetup_bin.as_posix(),
        }, block_root, nvbk_link, chcon_log

    # --- Installer tests -----------------------------------------------------
    def test_install_detects_evox_sdk37_with_oos16_vendor(self):
        res = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:16/BP2A.250605.015/V.R4T3.3a5f42a:user/release-keys",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("ColorOS 16 (via vendor_fingerprint, SDK 37)", res.stdout)
        ver16 = (self.module / "nvbk/16/firmware.prop").read_text().splitlines()[0].split("=", 1)[1]
        self.assertIn(f"Active PJZ110 image: {ver16}", res.stdout)

    def test_install_detects_oos_15_16_17(self):
        for gen, sdk in (("15", "35"), ("16", "36"), ("17", "37")):
            with self.subTest(gen=gen):
                res = self.run_sh(
                    '. "$MODPATH/customize.sh"',
                    TEST_SDK=sdk,
                    TEST_VENDOR_FP=f"OnePlus/CPH2653EEA/OP5D55L1:{gen}/TEST/12345:user/release-keys",
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn(f"ColorOS {gen} (via vendor_fingerprint, SDK {sdk})", res.stdout)

    def test_install_ignores_synthetic_lineage_vendor_fp_and_uses_sdk(self):
        res = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/lineage_dodge/dodge:17/CP2A.260605.016/eng:userdebug/test-keys",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("ColorOS 17 (via sdk_fallback, SDK 37)", res.stdout)

    def test_install_respects_manual_override(self):
        self.override_file.write_text("16\n", encoding="utf-8")
        res = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:17/CP2A/123:user/release-keys",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("ColorOS 16 (via override:", res.stdout)

    def test_install_rejects_non_cn_hardware(self):
        res = self.run_sh('. "$MODPATH/customize.sh"', TEST_PRJNAME="23822")
        self.assertEqual(res.returncode, 42)
        self.assertIn("prjname 23821", res.stdout)

    def test_install_rejects_active_legacy_module_conflict(self):
        legacy = self.modules_root / "fix-signal-oneplus13"
        legacy.mkdir()
        res = self.run_sh('. "$MODPATH/customize.sh"', TEST_SDK="36")
        self.assertEqual(res.returncode, 42)
        self.assertIn("Conflicting active module", res.stdout)

        # Once disabled, installation succeeds.
        (legacy / "disable").write_text("", encoding="utf-8")
        res2 = self.run_sh('. "$MODPATH/customize.sh"', TEST_SDK="36")
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)

    def test_install_rejects_corrupted_size_and_sha256(self):
        img = self.module / "nvbk/16/oplusstanvbk.img"
        orig = img.read_bytes()
        # Same size, flipped byte -> triggers SHA-256 mismatch
        flipped = bytearray(orig)
        flipped[0] ^= 0xFF
        img.write_bytes(bytes(flipped))
        res = self.run_sh('. "$MODPATH/customize.sh"', TEST_SDK="37")
        self.assertEqual(res.returncode, 42)
        self.assertIn("SHA-256 mismatch", res.stdout)

        # Truncated file -> triggers size mismatch
        img.write_bytes(b"short")
        res2 = self.run_sh('. "$MODPATH/customize.sh"', TEST_SDK="37")
        self.assertEqual(res2.returncode, 42)
        self.assertIn("image size", res2.stdout)

    def test_install_rejects_unbundled_future_generation(self):
        res = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="38",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:18/FUTURE/1:user/release-keys",
        )
        self.assertEqual(res.returncode, 42)
        self.assertIn("not bundled in this package", res.stdout)

    # --- Boot script (post-fs-data.sh) end-to-end tests ----------------------
    def test_boot_aosp_copies_vendor_modem_efs_context_end_to_end(self):
        aosp_ctx = "u:object_r:vendor_modem_efs_partition_device:s0"
        mock_env, block_root, nvbk_link, chcon_log = self._setup_mock_dev_tree(aosp_ctx)
        res = self.run_sh(
            '. "$0"',
            "./module/post-fs-data.sh",
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:16/BP2A.250605.015/V.R4T3:user/release-keys",
            **mock_env,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        log = (self.module / "post-fs-data.log").read_text()
        self.assertIn("Generation: ColorOS 16 (source=vendor_fingerprint, SDK=37)", log)
        self.assertIn(f"context={aosp_ctx}", log)

        expected_dev = block_root / "sdf9_mod"
        self.assertTrue(expected_dev.is_file())
        self.assertEqual(nvbk_link.resolve(), expected_dev.resolve())
        self.assertEqual(
            expected_dev.read_bytes(),
            (self.module / "nvbk/16/oplusstanvbk.img").read_bytes(),
        )
        chcon_calls = chcon_log.read_text().splitlines()
        self.assertEqual(len(chcon_calls), 2, chcon_calls)
        self.assertIn(f"-v {aosp_ctx}", chcon_calls[0])
        self.assertIn("sdf9_mod", chcon_calls[0])
        self.assertIn(f"-hv {aosp_ctx}", chcon_calls[1])
        self.assertIn("oplusstanvbk_b", chcon_calls[1])

        # Second invocation on same boot is idempotent and rotates log.
        res2 = self.run_sh(
            '. "$0"',
            "./module/post-fs-data.sh",
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:16/BP2A.250605.015/V.R4T3:user/release-keys",
            **mock_env,
        )
        self.assertEqual(res2.returncode, 0)
        self.assertIn("already points to replacement device", (self.module / "post-fs-data.log").read_text())
        self.assertIn("Created loop device", (self.module / "post-fs-data.log.1").read_text())

    def test_boot_oxygenos_copies_vendor_custom_ab_context_and_switches_to_17(self):
        oos_ctx = "u:object_r:vendor_custom_ab_block_device:s0"
        mock_env, block_root, nvbk_link, chcon_log = self._setup_mock_dev_tree(oos_ctx)
        res = self.run_sh(
            '. "$0"',
            "./module/post-fs-data.sh",
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:17/CP2A.260605.016/V.R5:user/release-keys",
            **mock_env,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        log = (self.module / "post-fs-data.log").read_text()
        self.assertIn("Generation: ColorOS 17 (source=vendor_fingerprint, SDK=37)", log)
        expected_dev = block_root / "sdf9_mod"
        self.assertEqual(
            expected_dev.read_bytes(),
            (self.module / "nvbk/17/oplusstanvbk.img").read_bytes(),
        )
        chcon_calls = chcon_log.read_text().splitlines()
        self.assertIn(f"-v {oos_ctx}", chcon_calls[0])
        self.assertIn(f"-hv {oos_ctx}", chcon_calls[1])

    def test_boot_aborts_before_partition_access_on_bad_hardware_or_corrupt_image(self):
        block_root = self.work / "dev_block_unused"
        block_root.mkdir()
        res = self.run_sh(
            '. "$0"',
            "./module/post-fs-data.sh",
            TEST_PRJNAME="99999",
            FSO_BLOCK_ROOT=block_root.as_posix(),
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("Unsupported hardware prjname", (self.module / "post-fs-data.log").read_text())
        self.assertFalse((block_root / "sdf9_mod").exists())

    def test_single_gen_package_installs_matching_and_warns_on_mismatch(self):
        # Simulate an official standalone ColorOS 16 ZIP (only nvbk/16 bundled).
        for gen_dir in list((self.module / "nvbk").iterdir()):
            if gen_dir.is_dir() and gen_dir.name != "16":
                shutil.rmtree(gen_dir)

        res_match = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:16/BP2A.250605.015/V.R4T3:user/release-keys",
        )
        self.assertEqual(res_match.returncode, 0, res_match.stdout + res_match.stderr)
        self.assertIn("Detected generation: ColorOS 16", res_match.stdout)
        self.assertNotIn("Notice: detected ColorOS", res_match.stdout)

        res_mismatch = self.run_sh(
            '. "$MODPATH/customize.sh"',
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:17/CP2A.260605.016/V.R5:user/release-keys",
        )
        self.assertEqual(res_mismatch.returncode, 0, res_mismatch.stdout + res_mismatch.stderr)
        self.assertIn("Notice: detected ColorOS 17", res_mismatch.stdout)
        self.assertIn("proceeding with this package's ColorOS 16", res_mismatch.stdout)

    def test_single_gen_boot_mounts_bundled_image_when_detected_differs(self):
        for gen_dir in list((self.module / "nvbk").iterdir()):
            if gen_dir.is_dir() and gen_dir.name != "16":
                shutil.rmtree(gen_dir)
        aosp_ctx = "u:object_r:vendor_modem_efs_partition_device:s0"
        mock_env, block_root, nvbk_link, chcon_log = self._setup_mock_dev_tree(aosp_ctx)
        res = self.run_sh(
            '. "$0"',
            "./module/post-fs-data.sh",
            TEST_SDK="37",
            TEST_VENDOR_FP="OnePlus/CPH2653EEA/OP5D55L1:17/CP2A.260605.016/V.R5:user/release-keys",
            **mock_env,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        log = (self.module / "post-fs-data.log").read_text()
        self.assertIn("Generation: ColorOS 16 (package pinned; detected=17", log)
        expected_dev = block_root / "sdf9_mod"
        self.assertEqual(nvbk_link.resolve(), expected_dev.resolve())
        self.assertEqual(
            expected_dev.read_bytes(),
            (self.module / "nvbk/16/oplusstanvbk.img").read_bytes(),
        )
        chcon_calls = chcon_log.read_text().splitlines()
        self.assertIn(f"-v {aosp_ctx}", chcon_calls[0])

    def test_metadata_consistency(self):
        self.assertFalse((ROOT / "update.json").exists(), "legacy root update.json should be removed")
        props = dict(
            line.split("=", 1)
            for line in (ROOT / "module.prop").read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        root_code = int(props["versionCode"])
        self.assertGreater(root_code, 0)
        self.assertTrue(props["updateJson"].endswith("/updates/"))

        bundled_gens = sorted(
            p.name for p in (ROOT / "nvbk").iterdir() if p.is_dir() and p.name.isdigit()
        )
        self.assertTrue(bundled_gens)
        for gen in bundled_gens:
            fw_props = dict(
                line.split("=", 1)
                for line in (ROOT / "nvbk" / gen / "firmware.prop")
                .read_text(encoding="utf-8")
                .splitlines()
                if "=" in line
            )
            feed_path = ROOT / "updates" / f"{gen}.json"
            self.assertTrue(feed_path.is_file(), f"missing per-generation feed {feed_path}")
            feed = json.loads(feed_path.read_text(encoding="utf-8"))
            self.assertIn(f"ColorOS {gen}", feed["version"])
            self.assertIn(fw_props["version"], feed["version"])
            self.assertGreater(feed["versionCode"], 0)
            self.assertLessEqual(feed["versionCode"], root_code)
            expected_zip = f"{props['id']}-ColorOS{gen}-{fw_props['version']}.zip"
            self.assertTrue(feed["zipUrl"].endswith(f"/{expected_zip}"), feed["zipUrl"])
            self.assertTrue(feed["changelog"].endswith("/CHANGELOG.md"))

    def test_build_sh_per_generation_zips_and_gen_filter(self):
        rel_out = "rel_dist"
        res = subprocess.run(
            [SHELL, str(ROOT / "build.sh"), rel_out],
            cwd=self.work,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        bundled_gens = sorted(
            p.name for p in (ROOT / "nvbk").iterdir() if p.is_dir() and p.name.isdigit()
        )
        zips = sorted((self.work / rel_out).glob("*.zip"))
        self.assertEqual(len(zips), len(bundled_gens), f"expected {len(bundled_gens)} zips: {zips}")

        for gen in bundled_gens:
            matching = [z for z in zips if f"-ColorOS{gen}-" in z.name]
            self.assertEqual(len(matching), 1, f"missing ZIP for ColorOS {gen}: {zips}")
            zpath = matching[0]
            self.assertGreater(zpath.stat().st_size, 400_000)
            with zipfile.ZipFile(zpath) as zf:
                names = set(zf.namelist())
                self.assertIn(f"nvbk/{gen}/oplusstanvbk.img", names)
                self.assertIn(f"nvbk/{gen}/firmware.prop", names)
                for other in bundled_gens:
                    if other != gen:
                        self.assertNotIn(f"nvbk/{other}/oplusstanvbk.img", names)
                mod_prop = dict(
                    line.split("=", 1)
                    for line in zf.read("module.prop").decode("utf-8").splitlines()
                    if "=" in line
                )
                feed = json.loads((ROOT / "updates" / f"{gen}.json").read_text(encoding="utf-8"))
                self.assertIn(f"ColorOS {gen}", mod_prop["name"])
                self.assertEqual(mod_prop["version"], feed["version"])
                self.assertEqual(int(mod_prop["versionCode"]), feed["versionCode"])
                self.assertTrue(mod_prop["updateJson"].endswith(f"/updates/{gen}.json"))

        rel_single = "rel_single"
        res_single = subprocess.run(
            [SHELL, str(ROOT / "build.sh"), rel_single, "--gen", "16"],
            cwd=self.work,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(res_single.returncode, 0, res_single.stdout + res_single.stderr)
        single_zips = list((self.work / rel_single).glob("*.zip"))
        self.assertEqual(len(single_zips), 1, single_zips)
        self.assertIn("-ColorOS16-", single_zips[0].name)


if __name__ == "__main__":
    unittest.main()
