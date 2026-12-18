"""honk, always built: configuration, controlled patch, validators, first boot and CI contract; offline."""
from pathlib import Path
import hashlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clean_env import clean_environ  # noqa: E402
import prepare_fixture as fixture  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE_CONFIG = ROOT / "defconfig/qualcommbe-rc01.config"
PATCH = ROOT / "config/rc01/patches/honk/100-rc01-honk-source.patch"
UPSTREAM = ROOT / "tests/rc01/fixtures/daeuniverse/honk"


class HonkConfiguration(unittest.TestCase):
    def test_defconfig_selects_kernel_features_and_packages(self):
        settings = {}
        for line in BASE_CONFIG.read_text().splitlines():
            match = re.fullmatch(r"(?:# )?(CONFIG_[\w-]+)(?:=(.*)| is not set)", line)
            if match:
                self.assertNotIn(match[1], settings)
                settings[match[1]] = match[2] or "n"
        for name in ("DEBUG_INFO_BTF", "BPF_EVENTS", "NETKIT", "CGROUPS", "CGROUP_BPF"):
            self.assertEqual(settings["CONFIG_KERNEL_" + name], "y")
        for name in ("BPF_STREAM_PARSER", "XDP_SOCKETS"):
            self.assertEqual(settings["CONFIG_KERNEL_" + name], "n")
        for name in ("honk", "luci-app-honk", "luci-lib-daeuniverse", "luci-i18n-daeuniverse-zh-cn",
                     "kmod-veth", "kmod-sched-bpf", "kmod-nft-queue", "kmod-nfnetlink-queue",
                     "libstdcpp", "v2ray-geoip", "v2ray-geosite"):
            self.assertEqual(settings["CONFIG_PACKAGE_" + name], "y")
        self.assertEqual(settings["CONFIG_FEED_daeuniverse"], "m")
        self.assertEqual(settings["CONFIG_PACKAGE_vmlinux-btf"], "n")

    def test_real_validator_requires_builtin_honk_and_source_feed(self):
        with tempfile.TemporaryDirectory() as work:
            project = fixture.ValidationProject(work)
            config = BASE_CONFIG.read_text() + (
                'CONFIG_GOLANG_BUILD_BOOTSTRAP=y\nCONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT=""\n')
            result = project.validate(config)
            self.assertEqual(result.returncode, 0, result.stderr)
            for line in ("CONFIG_PACKAGE_honk=m", "# CONFIG_PACKAGE_honk is not set"):
                result = project.validate(config.replace("CONFIG_PACKAGE_honk=y", line))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Required symbol is not enabled: CONFIG_PACKAGE_honk", result.stderr)
            result = project.validate(config.replace("CONFIG_FEED_daeuniverse=m", "CONFIG_FEED_daeuniverse=y"))
            self.assertIn("daeuniverse binary feed", result.stderr)
            project.link("other")
            self.assertIn("pinned daeuniverse source feed", project.validate(config).stderr)


class HonkPatchContract(unittest.TestCase):
    def test_pinned_recipe_uses_tag_archive_kernel_btf_and_original_build_script(self):
        with tempfile.TemporaryDirectory() as work:
            feed = Path(work)
            shutil.copytree(UPSTREAM, feed / "honk")
            subprocess.run(["git", "init", "-q"], cwd=feed, check=True)
            fixture.git(feed, "apply", "--check", PATCH)
            fixture.git(feed, "apply", PATCH)
            fixture.git(feed, "apply", "--reverse", "--check", PATCH)
            recipe = (feed / "honk/Makefile").read_text()
            self.assertIn("PKG_RELEASE:=2\n", recipe)
            self.assertNotIn("+vmlinux-btf", recipe)
            for text in ("HONK_SRC:=", "define Build/Prepare", "$(if $(HONK_"):
                self.assertNotIn(text, recipe)
            for text in ('HONK_SRC="$(PKG_BUILD_DIR)"', 'sh "$(PKG_DIR)/build.sh"', "+kmod-veth",
                         "+kmod-sched-bpf", "+kmod-nft-queue", "+kmod-nfnetlink-queue"):
                self.assertIn(text, recipe)

            (feed / "rules.mk").write_text("BUILD_DIR:=/build\nINCLUDE_DIR:=$(TOPDIR)\n")
            (feed / "package.mk").write_text("")
            (feed / "print.mk").write_text(
                "print:\n\t@echo '$(PKG_BUILD_DIR)' '$(PKG_SOURCE)' '$(PKG_SOURCE_URL)' '$(PKG_HASH)'\n")
            output = subprocess.check_output(["make", "-s", "-f", "honk/Makefile", "-f", "print.mk",
                                              f"TOPDIR={feed}", "print"], cwd=feed, text=True)
            self.assertEqual(output.split(), [
                "/build/honk-0.1.0-beta.7", "honk-0.1.0_beta7.tar.gz",
                "https://codeload.github.com/daeuniverse/honk/tar.gz/v0.1.0-beta.7?",
                "0b262b2021b8de2f2bf69359e1184c6d8f279a55f3d076cc9acfd94d05f194e9"])


class HonkArchive(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.files = {
            "rust-toolchain.toml": '[toolchain]\nchannel = "1.99.1"\n',
            "crates/honk-ebpf/rust-toolchain.toml": '[toolchain]\nchannel="nightly-2026-10-21"\n',
            ".github/ci/pins.env": "BPF_LINKER_VERSION=0.12.0\nBPF_LINKER_SHA256=" + "b" * 64 +
                                   "\nIGNORED=$(touch executed)\n",
        }

    def extract(self, expected=None):
        archive = self.work / "honk.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name, text in self.files.items():
                info = tarfile.TarInfo("honk-1/" + name)
                info.size = len(text.encode())
                tar.addfile(info, io.BytesIO(text.encode()))
        self.digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        return subprocess.run([sys.executable, "-B", ROOT / "scripts/rc01-honk-toolchain.py",
                               archive, "v1", expected or self.digest], cwd=self.work, capture_output=True, text=True)

    def test_pins_come_from_verified_archive_without_executing_env(self):
        result = self.extract()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(dict(line.split("=", 1) for line in result.stdout.splitlines()),
                         {"archive_sha256": self.digest, "stable": "1.99.1", "nightly": "nightly-2026-10-21",
                          "linker_version": "0.12.0", "linker_sha256": "b" * 64})
        self.assertFalse((self.work / "executed").exists())

    def test_bad_digest_rejected_before_parsing(self):
        self.files.clear()
        result = self.extract("0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 mismatch", result.stderr)

    def test_missing_ambiguous_or_malformed_pins_publish_nothing(self):
        original = self.files.copy()
        for name, text in (("rust-toolchain.toml", '[toolchain]\nchannel="stable"'),
                           ("crates/honk-ebpf/rust-toolchain.toml", '[toolchain]\nchannel="nightly"'),
                           (".github/ci/pins.env", "BPF_LINKER_VERSION=0.12.0\n"),
                           (".github/ci/pins.env", original[".github/ci/pins.env"] + "BPF_LINKER_VERSION=0.13.0\n"),
                           (".github/ci/pins.env", original[".github/ci/pins.env"].replace("b" * 64, "bad"))):
            with self.subTest(name=name, text=text):
                self.files = original | {name: text}
                result = self.extract()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")


class HonkKernelValidation(unittest.TestCase):
    SCRIPT = ROOT / "scripts/validate-rc01-honk-kernel.sh"
    BUILTIN = "BPF BPF_SYSCALL BPF_JIT BPF_EVENTS NET_SCHED NETKIT CGROUPS CGROUP_BPF NET_CLS_ACT NET_XGRESS DEBUG_INFO_BTF NET_NS NF_TABLES_INET".split()
    EITHER = "VETH NF_TABLES NFT_CT NFT_QUEUE NETFILTER_NETLINK_QUEUE NET_SCH_INGRESS NET_CLS_BPF".split()

    @classmethod
    def setUpClass(cls):
        if not (shutil.which("objcopy") and shutil.which("readelf")):
            raise unittest.SkipTest("objcopy and readelf are required to make and read an ELF with a .BTF section")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-honk-kernel-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        payload = self.work / "payload"
        payload.write_bytes(b"BTF fixture\n")
        self.elf = {}
        for name, rename in (("btf", ["--rename-section", ".data=.BTF"]), ("plain", [])):
            self.elf[name] = self.work / f"vmlinux-{name}"
            subprocess.run(["objcopy", "-I", "binary", "-O", "elf64-little", "-B", "i386:x86-64", *rename,
                            str(payload), str(self.elf[name])], check=True)

    def config(self, drop=(), extra="", modules=("m",) * 7):
        lines = [f"CONFIG_{s}=y" for s in self.BUILTIN if s not in drop]
        lines += [f"CONFIG_{s}={kind}" for s, kind in zip(self.EITHER, modules) if s not in drop]
        return "\n".join(lines) + "\n" + extra

    def run_script(self, config, vmlinux="btf"):
        path = self.work / "kernel.config"
        path.write_text(config)
        return subprocess.run(["sh", str(self.SCRIPT), str(path), str(self.elf[vmlinux])], capture_output=True, text=True)

    def test_modules_and_builtin_options_with_a_btf_section_pass(self):
        for modules in (("m",) * 7, ("y",) * 7):
            result = self.run_script(self.config(modules=modules))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("honk kernel prerequisites and vmlinux BTF verified", result.stdout)

    def test_each_builtin_option_must_be_y(self):
        for symbol in self.BUILTIN:
            for text in (self.config(drop=(symbol,)), self.config(drop=(symbol,), extra=f"CONFIG_{symbol}=m\n"),
                         self.config(drop=(symbol,), extra=f"# CONFIG_{symbol} is not set\n")):
                with self.subTest(symbol=symbol, text=text.splitlines()[-1]):
                    result = self.run_script(text)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"CONFIG_{symbol}=y", result.stderr)

    def test_each_module_option_needs_y_or_m(self):
        for symbol in self.EITHER:
            for extra in ("", f"# CONFIG_{symbol} is not set\n", f"CONFIG_{symbol}=n\n"):
                with self.subTest(symbol=symbol, extra=extra):
                    result = self.run_script(self.config(drop=(symbol,), extra=extra))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"CONFIG_{symbol}=y or =m", result.stderr)

    def test_reduced_debug_info_and_a_missing_btf_section_are_rejected(self):
        result = self.run_script(self.config(extra="CONFIG_DEBUG_INFO_REDUCED=y\n"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DEBUG_INFO_REDUCED", result.stderr)
        result = self.run_script(self.config(), "plain")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no BTF section", result.stderr)

    def test_unwanted_kernel_features_disabled(self):
        for symbol in ("BPF_STREAM_PARSER", "XDP_SOCKETS"):
            self.assertEqual(self.run_script(self.config(extra=f"# CONFIG_{symbol} is not set\n")).returncode, 0)
            for value in ("y", "m"):
                result = self.run_script(self.config(extra=f"CONFIG_{symbol}={value}\n"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(symbol, result.stderr)


class HonkFirstBoot(unittest.TestCase):
    SOURCE = ROOT / "config/rc01/files/etc/uci-defaults/89-rc01-bypass"
    UPSTREAM_DEFAULTS = UPSTREAM / "files/honk.uci-defaults"
    STUBS = r'''board_name() { printf '%s\n' "$RC01_TEST_BOARD"; }
config_load() { :; }
config_foreach() { :; }
'''
    # Stateful UCI: set/get of honk.config.enabled in a file, every call logged; batch input is discarded.
    UCI = r'''uci() {
    printf 'uci %s\n' "$*" >> "$RC01_TEST_UCI_LOG"
    case "$1:$2" in
        -q:batch) cat > /dev/null ;;
        -q:get) [ ! -f "$RC01_TEST_STATE" ] || { grep -q . "$RC01_TEST_STATE" && cat "$RC01_TEST_STATE"; } ;;
        -q:set) printf '%s\n' "${3#*=}" > "$RC01_TEST_STATE" ;;
        *) : ;;
    esac
    return 0
}
'''

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-honk-first-boot-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.log = self.work / "uci.log"
        self.state = self.work / "enabled"
        self.init = self.work / "init"
        self.init.mkdir()
        (self.init / "honk").write_text("#!/bin/sh\nprintf 'honk %s\\n' \"$*\" >> \"$RC01_TEST_UCI_LOG\"\n")
        (self.init / "honk").chmod(0o755)

    def run_script(self, source, board="xiaomi,be10000", config_exists=True, **extra):
        config = self.work / "config-honk"
        if config_exists:
            config.write_text("config honk 'config'\n")
        source = source.replace("/etc/config/honk", str(config)).replace("/etc/init.d/", str(self.init) + "/")
        source = source.replace("/tmp/honk-autostart", str(self.work / "honk-autostart"))
        env = clean_environ() | {"RC01_TEST_BOARD": board, "RC01_TEST_UCI_LOG": str(self.log),
                            "RC01_TEST_STATE": str(self.state)} | extra
        result = subprocess.run(["sh"], input=source, text=True, capture_output=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def bypass(self, **options):
        source = self.SOURCE.read_text()
        self.assertEqual(source.count(". /lib/functions.sh"), 1)
        self.run_script(source.replace(". /lib/functions.sh", self.STUBS + self.UCI), **options)
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_honk_is_disabled_and_committed_when_the_package_is_installed(self):
        calls = self.bypass()
        self.assertIn("uci -q set honk.config.enabled=0", calls)
        self.assertEqual(calls[-1], "uci -q commit honk")
        self.assertEqual(self.state.read_text().strip(), "0")
        self.assertEqual([c for c in calls if "honk" in c and "enabled=1" in c], [])

    def test_nothing_is_written_without_the_honk_package_or_on_another_board(self):
        calls = self.bypass(config_exists=False)
        self.assertEqual([c for c in calls if " honk" in c], [])
        self.assertFalse(self.state.exists())
        self.log.unlink(missing_ok=True)
        self.assertEqual(self.bypass(board="other,board"), [])

    def test_package_autostart_keeps_the_disabled_value_and_enables_the_init_link(self):
        self.bypass()
        defaults = self.UPSTREAM_DEFAULTS.read_text()
        self.log.unlink()
        self.run_script(self.UCI + defaults)
        calls = self.log.read_text().splitlines()
        self.assertNotIn("uci -q set honk.config.enabled=1", calls)
        self.assertEqual([c for c in calls if c.startswith("uci -q set")], [])
        self.assertEqual(self.state.read_text().strip(), "0")
        self.assertIn("honk enable", calls)

    def test_fresh_image_without_the_bypass_value_is_also_disabled_by_the_package(self):
        self.run_script(self.UCI + self.UPSTREAM_DEFAULTS.read_text())
        self.assertEqual(self.state.read_text().strip(), "0")


@unittest.skipUnless(shutil.which("mksquashfs") and shutil.which("unsquashfs"), "needs squashfs-tools")
class HonkImage(unittest.TestCase):
    def test_shipped_files_required(self):
        spec = importlib.util.spec_from_file_location("images", ROOT / "scripts/verify-rc01-images.py")
        images = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(images)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / "root"
            platform = ROOT / "package/emortal/rc01-platform/files"
            for name, src in {
                "etc/init.d/rc01-pstore": platform / "rc01-pstore.init",
                "etc/rc.d/S12rc01-pstore": platform / "rc01-pstore.init",
                "usr/share/rc01/layout.json": ROOT / "config/rc01/layout.json",
                "lib/upgrade/rc01-layout.sh": platform / "rc01-layout.sh",
                "lib/upgrade/rc01.sh": platform / "rc01.sh",
                "usr/share/ucode/rc01/platform.uc": platform / "platform.uc",
                "lib/upgrade/platform.sh": ROOT / "target/linux/qualcommbe/ipq95xx/base-files/lib/upgrade/platform.sh",
            }.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, root / name)

            def verify():
                image = Path(work) / "root.squashfs"
                subprocess.run(["mksquashfs", root, image, "-noappend", "-processors", "1", "-quiet"],
                               capture_output=True, check=True)
                images.verify_runtime_payload(image.read_bytes())

            required = ("usr/bin/honk-core", "etc/config/honk", "etc/uci-defaults/89-rc01-bypass",
                        "etc/uci-defaults/90-honk-autostart")
            for name in required:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("fixture")
            verify()
            for name in required:
                (root / name).unlink()
                with self.subTest(missing=name), self.assertRaisesRegex(images.VerificationError, name):
                    verify()
                (root / name).write_text("fixture")
