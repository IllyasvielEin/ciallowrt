"""Run the workflow build step with a tiny make executable; never compile firmware."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import re
import json
import shutil
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from clean_env import clean_environ  # noqa: E402
import prepare_fixture as fixture  # noqa: E402


class BuildAttempts(unittest.TestCase):
    def exercise(self, parallel_code, serial_code):
        with tempfile.TemporaryDirectory(prefix="rc01-build-step-") as directory:
            work = Path(directory)
            fake = work / "make"
            fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\"\n"
                            'if [ "$1" = -j4 ]; then exit ' + str(parallel_code)
                            + '; else exit ' + str(serial_code) + '; fi\n')
            fake.chmod(0o755)
            workflow = (ROOT / ".github/workflows/build-rc01.yml").read_text()
            step = workflow.split("      - name: Build firmware", 1)[1].split("      - ", 1)[0]
            command = step.split("run: |", 1)[1]
            result = subprocess.run(["bash", "-e", "-c", command],
                                    cwd=work, env=clean_environ() | {"PATH": str(work) + os.pathsep + os.environ["PATH"]},
                                    capture_output=True, text=True)
            return result, (work / "build.log").read_text()

    def test_parallel_success_does_not_run_serial_retry(self):
        result, log = self.exercise(0, 9)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.strip(), "-j4")

    def test_retry_preserves_both_logs_and_success(self):
        result, log = self.exercise(2, 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.splitlines(), ["-j4", "-j1 V=s"])

    def test_serial_failure_remains_a_failed_job(self):
        result, _ = self.exercise(2, 7)
        self.assertEqual(result.returncode, 7)


class NativeDriverArtifacts(unittest.TestCase):
    """Run the post-build shell, recording validator arguments and actual symbol copies."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-native-artifacts-")
        self.addCleanup(temporary.cleanup)
        self.work = work = Path(temporary.name)
        workflow = (ROOT / ".github/workflows/build-rc01.yml").read_text()
        step = workflow.split("      - name: Verify native driver artifacts and firewall4", 1)[1]
        self.command = textwrap.dedent(step.split("run: |\n", 1)[1].split("          firewall4_dir=", 1)[0])
        shutil.copytree(ROOT / "scripts", work / "scripts", symlinks=True)
        (work / "config").symlink_to(ROOT / "config")
        self.write("scripts/validate-rc01-nand.sh", 'echo "$1" > nand-tree\n')
        self.write("scripts/validate-rc01-honk-kernel.sh", 'echo "$1" > honk-config\n')
        # Intercept only final platform validation. Leave the real scripts
        # available to directory selection, including any other CLI modes.
        self.write("stubs/python3", f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if (len(args) >= 3 and Path(args[-3]).name == "validate-rc01-platform.py"
        and all(Path(arg).is_dir() for arg in args[-2:])):
    print(json.dumps(args[-2:]))
else:
    os.execv(sys.executable, [sys.executable, *args])
""")
        self.write("staging_dir/hostpkg/bin/ucode", "#!/bin/sh\nexit 0\n")
        self.write("staging_dir/toolchain-aarch64/bin/aarch64-linux-musl-readelf",
                   "#!/bin/sh\necho ' .debug_info .debug_line '\n")
        self.write("stubs/make", "#!/bin/sh\nexit 97\n")
        for name in ("version.buildinfo", "rc01-build-metadata.txt", "rc01-images.sha256"):
            self.write("out/" + name, "fixture\n")
        self.write("target/linux/qualcommbe/Makefile", "KERNEL_PATCHVER:=6.18\n")
        self.pin("67", "7.2")
        self.build = Path("build_dir/target-aarch64_cortex-a53_musl/linux-qualcommbe_ipq95xx")

    def write(self, name, body):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        if body.startswith("#!"):
            path.chmod(0o755)
        return path

    def pin(self, sublevel, backports):
        self.write("target/linux/generic/kernel-6.18", f"LINUX_VERSION-6.18 = .{sublevel}\n")
        self.write("package/kernel/mac80211/Makefile", f"PKG_SOURCE_VERSION:={backports}\n")

    def trees(self, sublevel, backports, base=None, variant=None):
        base = base or self.build
        kernel = base / f"linux-6.18.{sublevel}"
        wireless = (base / variant if variant else base) / f"backports-{backports}"
        if sublevel:
            self.write(kernel / "Makefile", f"VERSION = 6\nPATCHLEVEL = 18\nSUBLEVEL = {sublevel}\n")
            self.write(kernel / "scripts/faddr2line", "#!/bin/sh\necho ppe_ds.c:42\n")
            for file in (".config", "vmlinux", "drivers/net/ethernet/qualcomm/ppe/qcom-ppe.ko",
                         "drivers/hwmon/emc2305.ko"):
                self.write(kernel / file, str(kernel))
        if backports:
            self.write(wireless / "versions", f'BACKPORTED_KERNEL_VERSION="v{backports}-0-gabc123"\n')
            for file in ("drivers/net/wireless/ath/ath12k/ath12k.ko",
                         "drivers/net/wireless/ath/ath12k/wifi7/ath12k_wifi7.ko",
                         "net/mac80211/mac80211.ko", "net/wireless/cfg80211.ko"):
                self.write(wireless / file, f"{wireless}\nunsupported-mlo\n")
        return self.work / kernel, self.work / wireless

    def run_step(self):
        env = clean_environ() | {"RUNNER_TEMP": str(self.work / "temp"), "TARGET_DIR": "out",
                                 "PATH": str(self.work / "stubs") + os.pathsep + os.environ["PATH"]}
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", self.command], cwd=self.work,
                              text=True, capture_output=True, env=env, timeout=15)

    def test_only_pinned_trees_supply_validation_and_debug_symbols(self):
        # Change pins without changing directory order. A first-match lookup
        # cannot pass both selections, even on filesystems with unsorted readdir.
        bumped = self.trees("68", "7.3")
        current = self.trees("67", "7.2")
        self.trees("60", "7.1")
        with self.subTest(pin=current[0].name):
            self.assert_selected(*current)
        self.pin("68", "7.3")
        with self.subTest(pin=bumped[0].name):
            self.assert_selected(*bumped)
        # A stale module carrying the diagnostic must not satisfy the marker check.
        wifi7 = bumped[1] / "drivers/net/wireless/ath/ath12k/wifi7/ath12k_wifi7.ko"
        wifi7.write_text("missing marker\n")
        self.assertNotEqual(self.run_step().returncode, 0)

    def assert_selected(self, kernel, wireless):
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        validated = json.loads((self.work / "out/rc01-platform-validation.json").read_text())
        with self.subTest(validation="platform"):
            self.assertEqual([self.work / arg for arg in validated], [kernel, wireless])
        for record, expected in (("nand-tree", kernel), ("honk-config", kernel / ".config")):
            with self.subTest(validation=record):
                self.assertEqual(self.work / (self.work / record).read_text().strip(), expected)
        for module in ("qcom-ppe.ko", "ath12k.ko", "ath12k_wifi7.ko", "mac80211.ko", "cfg80211.ko"):
            with self.subTest(module=module):
                archived = self.work / "temp/rc01-symbols" / module
                expected = kernel if module == "qcom-ppe.ko" else wireless
                self.assertEqual(self.work / archived.read_text().splitlines()[0], expected)

    def test_absent_pin_is_not_replaced_by_an_older_tree(self):
        self.trees("67", "7.2")
        for sublevel, wireless in (("68", "7.2"), ("67", "7.3")):
            with self.subTest(sublevel=sublevel, wireless=wireless):
                self.pin(sublevel, wireless)
                result = self.run_step()
                self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_variant_backports_tree_matches_openwrt_layout(self):
        current = self.trees("67", "7.2", variant="mac80211-regular")
        self.trees("60", "7.1", variant="mac80211-regular")
        self.assert_selected(*current)

    def test_duplicate_pinned_trees_are_ambiguous(self):
        self.trees("67", "7.2")
        other = Path("build_dir/target-aarch64_generic_musl/linux-qualcommbe_ipq95xx")
        for sublevel, wireless in (("67", None), (None, "7.2")):
            with self.subTest(sublevel=sublevel, wireless=wireless):
                self.trees(sublevel, wireless, other)
                result = self.run_step()
                shutil.rmtree(self.work / other)
                self.assertNotEqual(result.returncode, 0, result.stdout)


class WorkflowContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/build-rc01.yml").read_text()

    def test_actions_are_pinned_and_checkout_does_not_store_credentials(self):
        actions = re.findall(r"uses: (actions/\S+)", self.text)
        self.assertGreaterEqual(len(actions), 9)
        for action in actions:
            self.assertRegex(action, r"^actions/[\w-]+(?:/(?:restore|save))?@[0-9a-f]{40}$")
        checkout = self.text.split("uses: actions/checkout@", 1)[1].split("      - ", 1)[0]
        self.assertIn("persist-credentials: false", checkout)

    def test_dispatch_and_setup_go_use_pinned_feeds(self):
        inputs = self.text.split("    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(set(re.findall(r"^      (\w+):$", inputs, re.M)), {"go_bootstrap", "cold_cache"})
        fetch = self.text.index("prepare-rc01.sh --feeds-only")
        setup = self.text.index("actions/setup-go@")
        configure = self.text.index("prepare-rc01.sh --skip-feeds")
        self.assertLess(fetch, setup)
        self.assertLess(setup, configure)
        for field in ("golang-bootstrap/Makefile", "GO_VERSION_MAJOR_MINOR", "GO_VERSION_PATCH"):
            self.assertIn(field, self.text[fetch:setup])
        self.assertIn("steps.feeds.outputs.bootstrap", self.text[setup:configure])
        self.assertIn("cache: false", self.text[setup:configure])
        self.assertIn("GOTOOLCHAIN=local go env GOROOT", self.text[setup:configure])
        self.assertIn("get_source_date_epoch.sh", self.text[configure:])

    def test_verified_images_only(self):
        self.assertIn("rc01-layout.py --check-generated", self.text)
        self.assertLess(self.text.index("verify-rc01-images.py"), self.text.index("Upload verified images"))
        self.assertNotIn("unverified-images", self.text)
        self.assertNotIn("secrets.", self.text)

    def test_source_checks_use_the_verified_patched_firewall4_download(self):
        before = self.text.split("      - name: Build firmware", 1)[0]
        step = before.split("      - name: Run source-level regression checks", 1)[1].split("      - ", 1)[0]
        self.assertIn("export RC01_FIREWALL4_SOURCE=", step)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            package = work / "package/network/config/firewall4"
            (package / "patches").mkdir(parents=True)
            (package / "patches/01-fix.patch").write_text("--- a/fw4\n+++ b/fw4\n@@ -1 +1 @@\n-old\n+new\n")
            (work / "scripts").symlink_to(ROOT / "scripts")
            (work / "dl").mkdir()
            (work / "fw4").write_text("old\n")
            archive = work / "dl/firewall4-test.tar.zst"
            with tarfile.open(archive, "w") as tar:
                tar.add(work / "fw4", arcname="firewall4-test/fw4")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            (package / "Makefile").write_text("PKG_MIRROR_HASH:=" + digest + "\n")
            fixture.executable(work / "make", 'test "$6" = val.PKG_SOURCE\necho firewall4-test.tar.zst\n')
            env = clean_environ() | {"PATH": directory + os.pathsep + os.environ["PATH"],
                                     "RUNNER_TEMP": directory}
            start = step.index("fw4=package/network/config/firewall4")
            command = step[start:step.index("\n\n", start)] + '\ncat "$RC01_FIREWALL4_SOURCE/fw4"'
            result = subprocess.run(["bash", "-euc", command], cwd=work, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.rstrip().endswith("new"))
            archive.write_bytes(b"invalid")
            result = subprocess.run(["bash", "-euc", command], cwd=work, env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAILED", result.stdout)

    def test_image_verifier_runs_and_propagates_failure_through_tee(self):
        step = self.text.split("      - name: Verify partition layout and image budget", 1)[1].split("      - ", 1)[0]
        command = step.split("run: |", 1)[1]
        with tempfile.TemporaryDirectory(prefix="rc01-verify-step-") as directory:
            work = Path(directory)
            (work / "config").symlink_to(ROOT / "config")
            (work / "rc01-layout.json").symlink_to(ROOT / "config/rc01/layout.json")
            (work / "scripts").mkdir()
            (work / "scripts/verify-rc01-images.py").write_text(
                "import os, sys\nassert sys.argv[1:] == [os.environ['TARGET_DIR']]\n"
                "print('verifier called')\nsys.exit(int(os.environ['VERIFY_STATUS']))\n")
            for status in (0, 7):
                result = subprocess.run(["bash", "-e", "-c", command], cwd=work, capture_output=True, text=True,
                                        env=clean_environ() | {"TARGET_DIR": directory, "VERIFY_STATUS": str(status)})
                self.assertIn("verifier called", result.stdout, result.stderr)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual((work / "rc01-image-validation.json").read_text(), "verifier called\n")

    def test_repository_identity_is_independent_of_owner(self):
        command = next(line.strip() for line in self.text.splitlines() if 'echo "repository=' in line)
        result = subprocess.check_output(["sh", "-c", command], text=True,
                                         env=clean_environ() | {"GITHUB_REPOSITORY": "private-fixture-owner/custom-name"})
        self.assertEqual(result.strip(), "repository=ciallowrt")

    def test_only_completed_cache_producers_save_after_validation_failure(self):
        steps = self.text.split("\n      - name: ")[1:]
        restores = [step for step in steps if "uses: actions/cache/restore@" in step]
        saves = [step for step in steps if "uses: actions/cache/save@" in step]
        self.assertGreaterEqual(len(restores), 6)
        self.assertEqual(len(restores), len(saves))
        for restore in restores:
            name = re.search(r"^        id: (\w+)$", restore, re.M)[1]
            self.assertIn("if: inputs.cold_cache != true", restore)
            self.assertIn(f"path: &{name}_paths ", restore)
            save, = [s for s in saves if f"path: *{name}_paths" in s]
            self.assertIn("!cancelled()", save)
            self.assertIn("inputs.cold_cache != true", save)
            self.assertIn(f"steps.{name}.outputs.cache-hit != 'true'", save)
            self.assertIn("key: ${{ steps." + name + ".outputs.cache-primary-key }}", save)
            producer = {"downloads": "download", "busybox": "regressions"}.get(name, "build")
            self.assertIn(f"steps.{producer}.outcome == 'success'", save)
            self.assertLess(self.text.index(f"        id: {producer}\n"), self.text.index(save))
            for step in (restore, save):
                self.assertIn("continue-on-error: true", step)

    def test_cache_identity_and_honk_toolchain(self):
        self.assertGreaterEqual(self.text.count("uses: actions/cache/restore@"), 6)
        self.assertNotIn("uses: actions/cache@", self.text)
        for prefix in ("rc01-dl-${{ runner.os }}-", "rc01-ccache-v3-", "rc01-staging-v2-",
                       "rc01-busybox-v2-", "rc01-honk-cargo-v2-", "rc01-gobuild-v1-"):
            self.assertIn(prefix, self.text)
        for line in self.text.splitlines():
            if line.strip().startswith("key: rc01-"):
                self.assertNotIn("github.run_id", line, "cache keys must stay deterministic to avoid 10 GB eviction")
        self.assertIn("CCACHE_NOHASHDIR:", self.text)
        self.assertNotIn("CCACHE_COMPILERCHECK:", self.text)
        self.assertIn("config/rc01/patches/**", self.text)
        self.assertIn("steps.honk.outputs.archive_sha256", self.text)
        self.assertIn("aarch64-unknown-linux-musl", self.text)
        self.assertIn("rust-src,llvm-tools", self.text)
        self.assertIn("validate-rc01-honk-kernel.sh", self.text)

    def test_staging_is_independent_of_package_feeds_and_bootstrap(self):
        cache = self.text.split("        id: staging\n", 1)[1].split("      - ", 1)[0]
        self.assertIn("staging_dir/host\n", cache)
        self.assertIn("staging_dir/toolchain-*", cache)
        for source in ("tools/**", "toolchain/**", "include/**", "rules.mk", "target/linux/generic/",
                       "target/linux/qualcommbe/Makefile", "defconfig/qualcommbe-rc01.config"):
            self.assertIn(source, cache)
        for unrelated in ("feeds.conf", "go_bootstrap", "hostpkg", "restore-keys:"):
            self.assertNotIn(unrelated, cache)
        refresh = self.text.split("name: Refresh restored staging timestamps", 1)[1].split("      - ", 1)[0]
        self.assertIn("steps.staging.outputs.cache-hit == 'true'", refresh)
        self.assertNotIn("hostpkg", refresh)

    def test_busybox_key_tracks_its_build_recipe_only(self):
        key, = [line for line in self.text.splitlines() if "key: rc01-busybox-" in line]
        recipe = "scripts/rc01-host-busybox.sh"
        for source in ("package/utils/busybox/**", "scripts/patch-kernel.sh", recipe):
            self.assertIn(source, key)
        self.assertNotIn("scripts/rc01-verify-inputs.sh", key)
        self.assertIn(recipe, (ROOT / "scripts/rc01-verify-inputs.sh").read_text())
        self.assertIn("CONFIG_FEATURE_PREFER_APPLETS is not set", (ROOT / recipe).read_text())

    def test_build_metadata_records_feed_commits_and_patch_digests(self):
        for text in ("for feed in packages luci routing nikki daeuniverse", "git -C \"feeds/$feed\" rev-parse HEAD",
                     "sha256sum \"$patch\"", "source_commit=$(git rev-parse HEAD)"):
            self.assertIn(text, self.text)

    def test_artifact_name_has_no_variant_suffix(self):
        self.assertIn("name: rc01-identity-preserved-dhcp-complete-${{ github.run_number }}\n", self.text)


FAKE_FIREWALL4_MODULE = r'''
import json, os, unittest
from pathlib import Path
NAME = Path(__file__).stem
SOURCE = os.environ.get("RC01_FIREWALL4_SOURCE")


@unittest.skipUnless(SOURCE, "set RC01_FIREWALL4_SOURCE to the firewall4 source tree")
class FakeFirewall4(unittest.TestCase):
    def test_records_environment(self):
        Path(os.environ["RC01_FAKE_MARKERS"], NAME + ".json").write_text(json.dumps(
            {key: os.environ.get(key) for key in ("BUSYBOX", "UCODE", "RC01_FIREWALL4_SOURCE")}))
        if os.environ.get("RC01_FAKE_SKIP") == NAME:
            self.skipTest("simulated missing firewall4 input")
        self.assertNotEqual(os.environ.get("RC01_FAKE_FAIL"), NAME)
'''


class Firewall4RegressionStep(unittest.TestCase):
    """Execute the post-build firewall4 regression commands from the workflow.

    Every tests/rc01/test_firewall4_*.py module is replaced by a fake that records
    its environment, so the step's real selection, environment and skip handling
    are exercised without a firmware build. The guard against silently skipped
    firewall4 cases must live in the workflow step itself.
    """

    @classmethod
    def setUpClass(cls):
        cls.modules = sorted(path.stem for path in (ROOT / "tests/rc01").glob("test_firewall4_*.py"))
        workflow = (ROOT / ".github/workflows/build-rc01.yml").read_text()
        after_build = workflow.split("      - name: Build firmware", 1)[1]
        commands = []
        for step in after_build.split("\n      - name: ")[1:]:
            if "RC01_FIREWALL4_SOURCE" not in step or "run: |" not in step:
                continue
            lines = step.split("run: |\n", 1)[1].splitlines()
            block = []
            for line in lines:
                if line.strip() and not line.startswith(" " * 10):
                    break
                block.append(line[10:])
            start = next(i for i, line in enumerate(block) if "firewall4" in line)
            commands.append("\n".join(block[start:]))
        cls.commands = commands

    def run_step(self, **knobs):
        with tempfile.TemporaryDirectory(prefix="rc01-fw4-step-") as directory:
            work = Path(directory)
            firewall4 = work / "build_dir/target-aarch64_cortex-a53_musl/firewall4-2025.01.01"
            (firewall4 / "root/usr/share/ucode").mkdir(parents=True)
            (firewall4 / "root/usr/share/ucode/fw4.uc").write_text("// fw4\n")
            ucode = work / "staging_dir/hostpkg/bin/ucode"
            ucode.parent.mkdir(parents=True)
            ucode.write_text("#!/bin/sh\nexit 0\n")
            ucode.chmod(0o755)
            busybox = work / "host/busybox"
            busybox.parent.mkdir()
            busybox.write_text("#!/bin/sh\nexit 0\n")
            busybox.chmod(0o755)
            tests = work / "tests/rc01"
            tests.mkdir(parents=True)
            for path in (ROOT / "tests/rc01").iterdir():
                if path.is_file() and not path.name.startswith("test_"):
                    shutil.copy2(path, tests / path.name)
            for name in self.modules:
                (tests / (name + ".py")).write_text(FAKE_FIREWALL4_MODULE)
            (work / "scripts").symlink_to(ROOT / "scripts")
            (work / "config").symlink_to(ROOT / "config")
            stubs = work / "stubs"
            stubs.mkdir()
            (stubs / "make").write_text("#!/bin/sh\necho 'firmware make must not run here' >&2\nexit 97\n")
            (stubs / "make").chmod(0o755)
            markers = work / "markers"
            markers.mkdir()
            (work / "runner-temp").mkdir()
            env = clean_environ() | {"PATH": str(stubs) + os.pathsep + os.environ["PATH"],
                                     "BUSYBOX": str(busybox), "RC01_FAKE_MARKERS": str(markers),
                                     "RUNNER_TEMP": str(work / "runner-temp")}
            env |= {"RC01_FAKE_" + key.upper(): value for key, value in knobs.items()}
            results = []
            for command in self.commands:
                results.append(subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail",
                                               "-c", command], cwd=work, env=env,
                                              capture_output=True, text=True, timeout=120))
            recorded = {path.stem: json.loads(path.read_text()) for path in markers.glob("*.json")}
            return results, recorded, {"source": str(firewall4), "ucode": str(ucode), "busybox": str(busybox)}

    def test_post_build_step_exists_for_firewall4_modules(self):
        self.assertIn("test_firewall4_bridge", self.modules)
        self.assertIn("test_firewall4_restart", self.modules)
        self.assertTrue(self.commands, "no post-build step sets RC01_FIREWALL4_SOURCE")

    def test_every_firewall4_module_runs_with_busybox_ucode_and_source(self):
        results, recorded, expected = self.run_step()
        for result in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(recorded), self.modules,
                         "post-build CI must execute every tests/rc01/test_firewall4_*.py module")
        for name, env in recorded.items():
            with self.subTest(module=name):
                self.assertEqual(Path(env["RC01_FIREWALL4_SOURCE"]).resolve(),
                                 Path(expected["source"]).resolve())
                self.assertEqual(Path(env["UCODE"]).resolve(), Path(expected["ucode"]).resolve())
                self.assertEqual(env["BUSYBOX"], expected["busybox"])

    def test_a_skipped_firewall4_case_fails_the_step(self):
        for name in self.modules:
            with self.subTest(module=name):
                results, recorded, _ = self.run_step(skip=name)
                self.assertIn(name, recorded, "the skipped module must still have been executed")
                self.assertTrue(any(result.returncode for result in results),
                                f"skipped firewall4 case in {name} must fail CI instead of passing silently")

    def test_a_failing_firewall4_case_fails_the_step(self):
        for name in self.modules:
            with self.subTest(module=name):
                results, recorded, _ = self.run_step(fail=name)
                self.assertIn(name, recorded)
                self.assertTrue(any(result.returncode for result in results))


class ConfigValidation(unittest.TestCase):
    def config(self, extra=""):
        return (ROOT / "defconfig/qualcommbe-rc01.config").read_text() + extra

    def validate(self, text):
        with tempfile.TemporaryDirectory(prefix="rc01-config-") as directory:
            return fixture.ValidationProject(directory).validate(text)

    def test_required_selection_passes_without_any_dae_feed(self):
        self.assertIn("CONFIG_JSON_CYCLONEDX_SBOM=y", self.config().splitlines())
        result = self.validate(self.config())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("dae", result.stdout)

    def test_router_tool_default_is_overridden(self):
        base = (ROOT / "defconfig/qualcommbe-rc01.config").read_text().splitlines()
        self.assertIn("# CONFIG_PACKAGE_luci-app-router-tool is not set", base)

    def test_router_tool_dae_daed_and_every_ui_or_btf_form_are_rejected(self):
        for package in ("luci-app-router-tool", "luci-i18n-router-tool-zh-cn",
                        "dae", "daed", "daed-geoip", "daed-geosite", "luci-app-dae", "luci-app-daed",
                        "luci-app-daede", "luci-i18n-daed-zh-cn", "vmlinux-btf", "vmlinux-btf-builtin"):
            for value in ("y", "m"):
                with self.subTest(package=package, value=value):
                    result = self.validate(self.config(f"CONFIG_PACKAGE_{package}={value}\n"))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Unwanted package selected: {package}", result.stderr)

    def test_target_default_qos_and_duplicate_xiaomi_control_are_rejected(self):
        # RC01 excludes these packages even when the target selects them by default.
        target = (ROOT / "target/linux/qualcommbe/Makefile").read_text()
        target += (ROOT / "target/linux/qualcommbe/ipq95xx/target.mk").read_text()
        base = (ROOT / "defconfig/qualcommbe-rc01.config").read_text().splitlines()
        for package in ("qca-ppe-qos", "luci-app-qca-ppe-qos", "luci-i18n-qca-ppe-qos-zh-cn",
                        "sqm-scripts", "luci-app-xiaomi-control", "luci-i18n-xiaomi-control-zh-cn",
                        "luci-app-xiaomi-controller", "luci-i18n-xiaomi-controller-zh-cn",
                        "ath11k-firmware-ipq9574-ddwrt"):
            with self.subTest(package=package):
                if package in target:
                    self.assertIn(f"# CONFIG_PACKAGE_{package} is not set", base)
                result = self.validate(self.config(f"CONFIG_PACKAGE_{package}=y\n"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"Unwanted package selected: {package}", result.stderr)

    def test_tcp_bbr_is_required(self):
        without_bbr = self.config().replace("CONFIG_PACKAGE_kmod-tcp-bbr=y\n", "")
        result = self.validate(without_bbr)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Required symbol is not enabled: CONFIG_PACKAGE_kmod-tcp-bbr", result.stderr)

    def test_config_checks_match_whole_lines_and_report_in_policy_order(self):
        text = self.config("CONFIG_PACKAGE_dae-extra=y\nCONFIG_PACKAGE_dae=n\n")
        self.assertEqual(self.validate(text).returncode, 0)
        bad = text + "CONFIG_PACKAGE_kmod-sched=y\nCONFIG_PACKAGE_dae=m\nCONFIG_PACKAGE_dae=n\n"
        result = self.validate(bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr.strip(), "Unwanted package selected: dae")
        result = self.validate(bad.replace("CONFIG_TARGET_qualcommbe=y\n", "CONFIG_TARGET_qualcommbe=yy\n"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr.strip(), "Required symbol is not enabled: CONFIG_TARGET_qualcommbe")

    def test_kmod_sched_is_rejected(self):
        for value in ("y", "m"):
            with self.subTest(value=value):
                result = self.validate(self.config(f"CONFIG_PACKAGE_kmod-sched={value}\n"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Unwanted package selected: kmod-sched", result.stderr)

    def test_full_debug_info_is_part_of_the_base_configuration(self):
        base = (ROOT / "defconfig/qualcommbe-rc01.config").read_text().splitlines()
        self.assertIn("CONFIG_KERNEL_DEBUG_INFO=y", base)
        self.assertIn("# CONFIG_KERNEL_DEBUG_INFO_REDUCED is not set", base)
        self.assertNotIn("CONFIG_KERNEL_DEBUG_INFO_REDUCED=y", base)

    def test_debug_info_is_required_and_reduced_debug_info_rejected(self):
        self.assertEqual(self.validate(self.config()).returncode, 0)
        without = "".join(line for line in self.config().splitlines(True) if line != "CONFIG_KERNEL_DEBUG_INFO=y\n")
        result = self.validate(without)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Required symbol is not enabled: CONFIG_KERNEL_DEBUG_INFO", result.stderr)
        result = self.validate(self.config("CONFIG_KERNEL_DEBUG_INFO_REDUCED=y\n"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("crash symbols need full debug information", result.stderr)

    def test_a_daede_feed_is_neither_required_nor_configured(self):
        self.assertNotIn("CONFIG_FEED_daede", (ROOT / "defconfig/qualcommbe-rc01.config").read_text())
        self.assertNotIn("CONFIG_FEED_daede", (ROOT / "scripts/validate-rc01-config.sh").read_text())


if __name__ == "__main__":
    unittest.main()
