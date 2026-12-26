"""Wireless patch replay has one source of truth; pinned LuCI is reused offline.

Both scripts/rc01-verify-inputs.sh and tests/rc01/wireless_replay.py run in a
sandbox tree whose mac80211 patch directories hold order-sensitive fake
patches. Network access is replaced by recording git/curl stubs, so the
local feeds/luci reuse is observed rather than inferred from the script text.
"""
from pathlib import Path
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from clean_env import clean_environ

ROOT = Path(__file__).resolve().parents[2]
MAC80211 = ROOT / "package/kernel/mac80211"
LUCI_URL = "https://github.com/immortalwrt/luci.git"
UCODE_URL = "https://github.com/ucode-lang/ucode.git"
LUCI_RESOURCES = "modules/luci-base/htdocs/luci-static/resources"
# Directories RC01 never needs; any file naming several of them carries its
# own copy of the mac80211 patch-directory list.
UNRELATED_GROUPS = ("ath5k", "ath9k", "ath10k", "rt2x00", "mt7601u", "mwl", "brcm", "rtl")
GIT = shutil.which("git")
try:
    from compression import zstd
except ImportError:
    zstd = None


def qualcommbe_patch_groups():
    """Ordered patch directories that mac80211 Build/Patch applies on qualcommbe."""
    text = (MAC80211 / "Makefile").read_text()
    body = text.split("define Build/Patch\n", 1)[1].split("\nendef", 1)[0]
    groups = []
    for line in body.splitlines():
        match = re.search(r"\$\(call PatchDir,\$\(PKG_BUILD_DIR\),\$\(PATCH_DIR\)/([\w.-]+),", line)
        if not match:
            continue
        if "$(if" in line:
            # Only the qualcommax NSS overlay is conditional; qualcommbe never selects it.
            if "CONFIG_TARGET_qualcommax" not in line:
                raise AssertionError(f"unknown conditional mac80211 patch directory: {line.strip()}")
            continue
        groups.append(match[1])
    return groups


def git(*args, cwd=None):
    env = {"GIT_AUTHOR_NAME": "rc01", "GIT_AUTHOR_EMAIL": "rc01@invalid", "GIT_COMMITTER_NAME": "rc01",
           "GIT_COMMITTER_EMAIL": "rc01@invalid", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    return subprocess.run([GIT, *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def commit_repo(path, files):
    path.mkdir(parents=True)
    git("init", "-q", cwd=path)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git("add", "-A", cwd=path)
    git("commit", "-q", "-m", "fixture", cwd=path)
    return git("rev-parse", "HEAD", cwd=path)


def write_tar(path, prefix, files, mode, unsafe=False):
    with tarfile.open(path, mode) as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if unsafe:
            link = tarfile.TarInfo(f"{prefix}/outside")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../escape"
            archive.addfile(link)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stub(path, text):
    path.write_text(text)
    path.chmod(0o755)


class Sandbox:
    """A minimal tree for the replay scripts with order-sensitive fake patches."""

    def __init__(self, directory, luci, archive_case="valid"):
        self.root = Path(directory)
        tree = self.tree = self.root / "tree"
        for name in ("scripts", "tests/rc01"):
            shutil.copytree(ROOT / name, tree / name, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(MAC80211, tree / "package/kernel/mac80211", symlinks=True,
                        ignore=lambda folder, names: ["patches"] if Path(folder) == MAC80211 else [])
        (tree / "dl").mkdir()
        self.expected, self.excluded = self.write_patches(tree / "package/kernel/mac80211/patches")
        archive = tree / "dl/backports-7.2.tar.zst"
        backports = write_tar(archive, "backports-7.2", {"rc01-order.log": "start\n"},
                              "w:zst" if zstd else "w", unsafe=archive_case == "unsafe")
        if not zstd and shutil.which("zstd"):
            archive.write_bytes(subprocess.check_output(["zstd", "-qc"], input=archive.read_bytes()))
            backports = hashlib.sha256(archive.read_bytes()).hexdigest()
        if archive_case == "corrupt":
            archive.write_bytes(archive.read_bytes()[:8])
            backports = hashlib.sha256(archive.read_bytes()).hexdigest()
        elif archive_case == "bad-hash":
            backports = "0" * 64
        recipe = tree / "package/kernel/mac80211/Makefile"
        text, count = re.subn(r"(?m)^PKG_HASH:=\S+$", "PKG_HASH:=" + backports, recipe.read_text())
        assert count == 1 and "PKG_SOURCE_VERSION:=7.2\n" in text
        recipe.write_text(text)
        kernel = write_tar(tree / "dl/linux-6.18.67.tar.xz", "linux-6.18.67", {"README": "fixture\n"}, "w:xz")
        (tree / "target/linux/generic").mkdir(parents=True)
        (tree / "target/linux/qualcommbe").mkdir()
        (tree / "target/linux/qualcommbe/Makefile").write_text("KERNEL_PATCHVER:=6.18\n")
        (tree / "target/linux/generic/kernel-6.18").write_text(
            f"LINUX_VERSION-6.18 = .67\nLINUX_KERNEL_HASH-6.18.67 = {kernel}\n")
        (tree / "package/utils/busybox").mkdir(parents=True)
        (tree / "package/utils/busybox/Makefile").write_text("PKG_VERSION:=1.38.0\nPKG_HASH:=" + "0" * 64 + "\n")

        repos = self.root / "remotes"
        ucode = commit_repo(repos / "ucode", {"CMakeLists.txt": "project(ucode C)\n"})
        (tree / "package/utils/ucode").mkdir(parents=True)
        (tree / "package/utils/ucode/Makefile").write_text(f"PKG_SOURCE_VERSION:={ucode}\n")
        self.pinned = {"validation.js": "'pinned validation';\n", "form.js": "'pinned form';\n"}
        self.pin = commit_repo(repos / "luci", {f"{LUCI_RESOURCES}/{name}": text
                                                for name, text in self.pinned.items()})
        feeds = (ROOT / "config/rc01/feeds.conf").read_text()
        feeds, count = re.subn(r"(?m)^(src-git luci \S+\^)[0-9a-f]{40}$", r"\g<1>" + self.pin, feeds)
        assert count == 1
        (tree / "config/rc01").mkdir(parents=True)
        (tree / "config/rc01/feeds.conf").write_text(feeds)
        remotes = {UCODE_URL: "file://" + str(repos / "ucode")}
        if luci == "upstream-only":
            remotes[LUCI_URL] = "file://" + str(repos / "luci")
        elif luci == "stale-local":
            commit_repo(tree / "feeds/luci", {f"{LUCI_RESOURCES}/{name}": "'stale';\n"
                                              for name in self.pinned})
            remotes[LUCI_URL] = "file://" + str(repos / "luci")
        else:
            git("clone", "-q", str(repos / "luci"), str(tree / "feeds/luci"))
            if luci == "dirty-local":
                (tree / f"feeds/luci/{LUCI_RESOURCES}/validation.js").write_text("'uncommitted';\n")

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.log = self.root / "network.log"
        self.log.write_text("")
        stub(bin_dir / "git", f"""#!{sys.executable}
import json, os, re, sys
if sys.argv[1:2] == ["apply"]:
    with open({str(self.root / "apply.log")!r}, "a") as log:
        log.write("apply\\n")
args = []
for arg in sys.argv[1:]:
    if re.match(r"(https?|git|ssh)://|git@", arg):
        with open(os.environ["RC01_FAKE_NETWORK_LOG"], "a") as log:
            log.write("git " + arg + "\\n")
        target = json.loads(os.environ["RC01_FAKE_REMOTES"]).get(arg)
        if not target:
            sys.exit("fatal: network access disabled for " + arg)
        arg = target
    args.append(arg)
os.execv({GIT!r}, [{GIT!r}] + args)
""")
        stub(bin_dir / "curl", '#!/bin/sh\necho "curl $*" >> "$RC01_FAKE_NETWORK_LOG"\nexit 7\n')
        if not zstd and not shutil.which("zstd"):
            stub(bin_dir / "zstd", "#!/bin/sh\nexec cat\n")
        elif not shutil.which("zstd"):
            # GNU tar invokes an external decompressor with the frame on stdin.
            stub(bin_dir / "zstd", f"""#!{sys.executable}
from compression import zstd
import sys
from pathlib import Path
files = [arg for arg in sys.argv[1:] if not arg.startswith("-")]
data = Path(files[0]).read_bytes() if files else sys.stdin.buffer.read()
sys.stdout.buffer.write(zstd.decompress(data))
""")
        stub(bin_dir / "cmake", "#!/bin/sh\nexit 0\n")
        stub(bin_dir / "make", "#!/bin/sh\necho 'make must not run' >&2\nexit 97\n")
        busybox = self.root / "busybox"
        stub(busybox, "#!/bin/sh\nexit 0\n")
        self.env = clean_environ() | {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "RC01_CACHED_BUSYBOX": str(busybox), "RC01_FAKE_NETWORK_LOG": str(self.log),
            "RC01_FAKE_REMOTES": json.dumps(remotes), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "rc01", "GIT_AUTHOR_EMAIL": "rc01@invalid",
            "GIT_COMMITTER_NAME": "rc01", "GIT_COMMITTER_EMAIL": "rc01@invalid"}

    def decoder_path(self, external):
        tools = self.root / "tools"
        tools.mkdir()
        names = ["sh", "dirname", "mkdir", "rm", "sed", "head", "sha256sum", "cp", "tar", "cat",
                 "xz", "python3", "git", "git-upload-pack", "cmake", "curl", "nproc"]
        if external:
            names.append("zstd")
        for name in names:
            (tools / name).symlink_to(shutil.which(name, path=self.env["PATH"]))
        self.env["PATH"] = str(tools)

    @staticmethod
    def write_patches(patches):
        """One chained patch set per Build/Patch directory, plus excluded decoys."""
        expected, excluded = [], []
        for group in qualcommbe_patch_groups():
            directory = patches / group
            directory.mkdir(parents=True)
            if group == "subsys":
                names = ["020-subsys-late.patch", "010-subsys-early.patch"]
                (directory / "series").write_text("# 030-subsys-unlisted.patch\n" + "\n".join(names) + "\n")
                excluded.append(directory / "030-subsys-unlisted.patch")
            else:
                names = [f"001-{group}-first.patch", f"002-{group}-second.patch"]
            expected += [f"{group}/{name}" for name in names]
        nss = patches / "ath11k-nss"
        nss.mkdir()
        excluded.append(nss / "001-ath11k-nss.patch")
        lines = ["start"]
        for entry in expected:
            body = "".join(" " + line + "\n" for line in lines)
            (patches / entry).write_text(
                f"--- a/rc01-order.log\n+++ b/rc01-order.log\n@@ -1,{len(lines)} +1,{len(lines) + 1} @@\n"
                f"{body}+{entry}\n")
            lines.append(entry)
        for path in excluded:
            marker = "rc01-excluded-" + path.stem
            path.write_text(f"--- /dev/null\n+++ b/{marker}\n@@ -0,0 +1 @@\n+{path.name}\n")
        return expected, [path.stem for path in excluded]

    def verify_inputs(self):
        work = self.root / "work"
        result = subprocess.run(["sh", str(self.tree / "scripts/rc01-verify-inputs.sh"), str(work)],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=300)
        return result, work

    def replay(self):
        work = self.root / "replay"
        result = subprocess.run([sys.executable, "-B", str(self.tree / "tests/rc01/wireless_replay.py"),
                                 str(self.tree / "dl/backports-7.2.tar.zst"), str(work)],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=300)
        return result, work / "backports-7.2"

    def exported(self, work):
        names = ("LUCI_VALIDATION_JS", "LUCI_FORM_JS", "RC01_WIRELESS_SOURCE")
        output = subprocess.check_output(
            ["sh", "-c", '. "$1/env.sh" && printf "%s\\n" ' + " ".join(f'"${name}"' for name in names),
             "sh", str(work)], env=self.env, text=True)
        return dict(zip(names, output.splitlines()))


@unittest.skipUnless(GIT, "git is required for the replay sandbox")
class WirelessReplaySource(unittest.TestCase):
    def assert_replayed(self, source, expected, excluded):
        self.assertEqual((source / "rc01-order.log").read_text().splitlines(), ["start"] + expected)
        for name in excluded:
            self.assertFalse((source / ("rc01-excluded-" + name)).exists(), name)

    def test_scripts_do_not_each_carry_a_patch_directory_list(self):
        owners = []
        for base in ("scripts", "tests/rc01", "config/rc01"):
            for path in sorted((ROOT / base).rglob("*")):
                if not path.is_file() or path.name == Path(__file__).name or "fixtures" in path.parts:
                    continue
                try:
                    text = path.read_text()
                except UnicodeDecodeError:
                    continue
                if sum(bool(re.search(r"\b" + group + r"\b", text)) for group in UNRELATED_GROUPS) >= 3:
                    owners.append(str(path.relative_to(ROOT)))
        self.assertLessEqual(len(owners), 1,
                             f"mac80211 patch directories are enumerated separately in {owners}")

    def test_verify_inputs_and_replay_apply_the_build_patch_selection(self):
        with tempfile.TemporaryDirectory(prefix="rc01-replay-contract-") as directory:
            sandbox = Sandbox(directory, "upstream-only")
            result, work = sandbox.verify_inputs()
            source = work / "src/backports-7.2"
            self.assertTrue((source / "rc01-order.log").exists(), result.stdout + result.stderr)
            self.assert_replayed(source, sandbox.expected, sandbox.excluded)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(Path(sandbox.exported(work)["RC01_WIRELESS_SOURCE"]).resolve(), source.resolve())
            result, source = sandbox.replay()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assert_replayed(source, sandbox.expected, sandbox.excluded)
            self.assertEqual((sandbox.root / "apply.log").read_text().splitlines(), ["apply", "apply"])

    def test_failed_batch_still_reports_the_first_bad_patch(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Sandbox(directory, "pinned-local")
            bad = sandbox.tree / "package/kernel/mac80211/patches" / sandbox.expected[2]
            bad.write_text(bad.read_text().replace(" start\n", " wrong\n"))
            result, work = sandbox.verify_inputs()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"failed {bad}", result.stderr)
            self.assertFalse((work / "env.sh").exists())

    @unittest.skipUnless(zstd or shutil.which("zstd"), "need Python 3.14 or zstd to create a real frame")
    def test_zstd_extraction_with_and_without_external_decoder(self):
        for external in ((True, False) if zstd else (True,)):
            for case in ("valid", "bad-hash", "corrupt", "unsafe"):
                with tempfile.TemporaryDirectory(prefix="rc01-zstd-") as directory:
                    sandbox = Sandbox(directory, "pinned-local", case)
                    sandbox.decoder_path(external)
                    path = sandbox.env["PATH"]
                    self.assertEqual(bool(shutil.which("zstd", path=path)), external)
                    if not external:
                        self.assertIsNone(shutil.which("unzstd", path=path))
                    for entry in ("verify_inputs", "replay"):
                        with self.subTest(external=external, case=case, entry=entry):
                            result, output = getattr(sandbox, entry)()
                            source = output / "src/backports-7.2" if entry == "verify_inputs" else output
                            if case == "valid":
                                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                                self.assert_replayed(source, sandbox.expected, sandbox.excluded)
                                continue
                            self.assertNotEqual(result.returncode, 0, result.stdout)
                            if entry == "verify_inputs":
                                self.assertFalse((output / "env.sh").exists())
                            if case == "bad-hash":
                                self.assertRegex(result.stderr, r"(?i)hash|sha256|digest")
                            self.assertFalse((source / "outside").is_symlink())


@unittest.skipUnless(GIT, "git is required for the replay sandbox")
class PinnedUcodeReuse(unittest.TestCase):
    def test_verified_archive_avoids_fetch_and_bad_digest_falls_back_to_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Sandbox(directory, "pinned-local")
            recipe = sandbox.tree / "package/utils/ucode/Makefile"
            pin = recipe.read_text().strip().split(":=")[1]
            name = "ucode-2026.01.02~" + pin[:8]
            archive = sandbox.tree / "dl" / (name + ".tar.zst")
            digest = write_tar(archive, name, {"CMakeLists.txt": "archive\n"}, "w:zst" if zstd else "w")
            recipe.write_text(recipe.read_text() + f"PKG_SOURCE_DATE:=2026-01-02\nPKG_MIRROR_HASH:={digest}\n")
            result, work = sandbox.verify_inputs()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(UCODE_URL, sandbox.log.read_text())
            source = work / "ucode/src/CMakeLists.txt"
            self.assertEqual(source.read_text(), "archive\n")
            archive.write_bytes(b"invalid")
            result, _ = sandbox.verify_inputs()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("git " + UCODE_URL, sandbox.log.read_text())
            self.assertEqual(source.read_text(), "project(ucode C)\n")


@unittest.skipUnless(GIT, "git is required for the replay sandbox")
class PinnedLuciReuse(unittest.TestCase):
    def prepare(self, mode):
        directory = tempfile.TemporaryDirectory(prefix="rc01-luci-reuse-")
        self.addCleanup(directory.cleanup)
        sandbox = Sandbox(directory.name, mode)
        result, work = sandbox.verify_inputs()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr
                         + sandbox.log.read_text())
        exported = sandbox.exported(work)
        contents = {name: Path(exported[key]).read_text() for name, key in
                    (("validation.js", "LUCI_VALIDATION_JS"), ("form.js", "LUCI_FORM_JS"))}
        return sandbox, contents, sandbox.log.read_text().splitlines()

    def test_matching_local_feed_is_used_without_network(self):
        sandbox, contents, network = self.prepare("pinned-local")
        self.assertEqual(contents, sandbox.pinned)
        self.assertFalse([line for line in network if "luci" in line], network)

    def test_local_feed_provides_committed_pinned_files_not_worktree_edits(self):
        sandbox, contents, network = self.prepare("dirty-local")
        self.assertEqual(contents, sandbox.pinned)
        self.assertFalse([line for line in network if "luci" in line], network)

    def test_local_feed_without_the_pin_falls_back_to_the_pinned_remote(self):
        sandbox, contents, network = self.prepare("stale-local")
        self.assertEqual(contents, sandbox.pinned)
        self.assertIn("git " + LUCI_URL, network)


if __name__ == "__main__":
    unittest.main()
