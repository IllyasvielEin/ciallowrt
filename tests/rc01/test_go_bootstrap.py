# SPDX-License-Identifier: GPL-2.0-only
"""Exercise bootstrap verification and the pinned Make calls without downloads."""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_fixture  # noqa: E402
from clean_env import clean_environ  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/rc01-go-bootstrap.py"
PATCH = ROOT / "config/rc01/patches/golang/100-rc01-local-toolchain.patch"
FIXTURES = ROOT / "tests/rc01/fixtures/go"
spec = importlib.util.spec_from_file_location("rc01_go_bootstrap", SCRIPT)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)
GO_VALIDATOR = ROOT / "scripts/validate-rc01-go-version.py"
compiler_spec = importlib.util.spec_from_file_location("rc01_go_version", GO_VALIDATOR)
compiler = importlib.util.module_from_spec(compiler_spec)
compiler_spec.loader.exec_module(compiler)

# This executable computes its own root and records the environment actually
# received by subprocesses; no mock stands in for the Go command invocation.
GO_FIXTURE = r'''#!/bin/sh
set -eu
root="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
printf '%s|%s|%s|%s\n' "$GOTOOLCHAIN" "$GOENV" "${GOROOT-unset}" "$*" >> "$RC01_GO_TEST_LOG"
case "$*" in
    version) printf '%s\n' "${RC01_TEST_VERSION:-go version go1.24.13 linux/amd64}" ;;
    'env GOROOT GOHOSTOS GOHOSTARCH')
        printf '%s\n' "${RC01_TEST_REPORTED_ROOT:-$root}" "${RC01_TEST_HOST_OS:-linux}" "${RC01_TEST_HOST_ARCH:-amd64}" ;;
    *) exit 2 ;;
esac
'''.encode()


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-go-test-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.log = self.work / "go-invocations"
        self.environment = mock.patch.dict(os.environ, {
            "RC01_GO_TEST_LOG": str(self.log), "GOTOOLCHAIN": "auto",
            "GOENV": "/untrusted/goenv", "GOROOT": "/untrusted/root",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

        shutil.copytree(FIXTURES, self.work / "feeds/packages")
        root = mock.patch.object(bootstrap, "ROOT", self.work)
        root.start()
        self.addCleanup(root.stop)

    def make_root(self):
        root = self.work / "go"
        for name in ("bin", "pkg", "src"):
            (root / name).mkdir(parents=True)
        (root / "bin/go").write_bytes(GO_FIXTURE)
        (root / "bin/go").chmod(0o755)
        return root

    def test_version_follows_feed_and_probe_ignores_host_overrides(self):
        root = self.make_root()
        self.assertEqual(bootstrap.check(root), root)
        self.assertEqual(self.log.read_text().splitlines(), [
            "local|off|unset|version", "local|off|unset|env GOROOT GOHOSTOS GOHOSTARCH",
        ])
        recipe = self.work / compiler.RECIPES / "golang-bootstrap/Makefile"
        recipe.write_text(recipe.read_text().replace("PATCH:=13", "PATCH:=14"))
        with self.assertRaisesRegex(bootstrap.BootstrapError, "go1.24.14"):
            bootstrap.check(root)

    def test_wrong_version_platform_and_reported_root_are_rejected(self):
        root = self.make_root()
        variants = (
            {"RC01_TEST_VERSION": "go version go1.24.12 linux/amd64"},
            {"RC01_TEST_VERSION": "go version go1.24.13 linux/arm64"},
            {"RC01_TEST_HOST_OS": "darwin"}, {"RC01_TEST_HOST_ARCH": "arm64"},
            {"RC01_TEST_REPORTED_ROOT": str(self.work)},
        )
        for environment in variants:
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                with self.assertRaises(bootstrap.BootstrapError):
                    bootstrap.check(root)
        self.assertTrue(self.log.exists())

    def test_unsafe_paths_and_nonexecutable_binary_rejected_before_probe(self):
        root = self.make_root()
        alias = self.work / "alias"
        alias.symlink_to(root, target_is_directory=True)
        (root / "bin/go").chmod(0o644)
        for value in (root, alias, "/", "relative/path", str(self.work) + "/../unsafe",
                      str(self.work) + "/a b", str(self.work) + "/$(command)"):
            with self.subTest(path=value), self.assertRaises(bootstrap.BootstrapError):
                bootstrap.check(value)
        self.assertFalse(self.log.exists())

    def test_configuration_switches_external_to_source_and_checks_normalized_result(self):
        root = self.make_root()
        config = self.work / ".config"
        config.write_text('CONFIG_UNRELATED=y\nCONFIG_GOLANG_BUILD_BOOTSTRAP=y\n'
                          'CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="/stale"\n')
        bootstrap.configure(config, str(root))
        self.assertEqual(config.read_text(), 'CONFIG_UNRELATED=y\n'
                         '# CONFIG_GOLANG_BUILD_BOOTSTRAP is not set\n'
                         f'CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="{root}"\n')
        bootstrap.validate_config(config, str(root))
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.validate_config(config, "")
        with mock.patch.object(bootstrap, "check", side_effect=AssertionError("source must not probe Go")):
            bootstrap.configure(config, "")
            bootstrap.validate_config(config, "")
        self.assertEqual(config.read_text(), 'CONFIG_UNRELATED=y\nCONFIG_GOLANG_BUILD_BOOTSTRAP=y\n'
                         'CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT=""\n')

    def test_invalid_external_configuration_cannot_fall_back_or_modify_config(self):
        root = self.make_root()
        config = self.work / ".config"
        original = 'CONFIG_GOLANG_BUILD_BOOTSTRAP=y\nCONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT=""\n'
        config.write_text(original)
        with mock.patch.dict(os.environ, {"RC01_TEST_VERSION": "wrong"}):
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.configure(config, str(root))
        self.assertEqual(config.read_text(), original)
        bootstrap.configure(config, str(root))
        expected = config.read_text()
        for invalid in (expected + 'CONFIG_GOLANG_BUILD_BOOTSTRAP=y\n',
                        expected.replace('# CONFIG_GOLANG_BUILD_BOOTSTRAP is not set', 'CONFIG_GOLANG_BUILD_BOOTSTRAP=y'),
                        expected.replace(str(root), str(self.work / "elsewhere"))):
            config.write_text(invalid)
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.validate_config(config, str(root))
        config.write_text(expected)
        shutil.rmtree(root / "src")
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.validate_config(config, str(root))

    def test_prepare_selects_before_defconfig_and_rechecks_afterwards(self):
        root = self.make_root()
        stale = 'CONFIG_GOLANG_BUILD_BOOTSTRAP=y\nCONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="/stale"\n'
        project = prepare_fixture.make_project(self.work, defconfig=stale)

        def prepare(extra):
            # Test-owned variables are passed explicitly; run_prepare drops inherited RC01_*.
            return prepare_fixture.run_prepare(project, sys.executable, {"RC01_GO_TEST_LOG": str(self.log)} | extra)

        for selected in (str(root), ""):
            with self.subTest(selected=selected):
                result, events = prepare({"RC01_GO_BOOTSTRAP_ROOT": selected})
                self.assertEqual(result.returncode, 0, result.stderr)
                bootstrap.validate_config(project / ".config", selected)
                steps = [event for event in events if event in ("feeds update -i", "defconfig", "validate", "recipe-parse")]
                self.assertEqual(steps, ["feeds update -i", "defconfig", "validate", "recipe-parse"])
        result, events = prepare({"RC01_GO_BOOTSTRAP_ROOT": str(root), "RC01_TEST_MANGLE_CONFIG": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("recipe-parse", events)
        result, events = prepare({"RC01_GO_BOOTSTRAP_ROOT": str(root), "RC01_TEST_VERSION": "wrong"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("defconfig", events)


class CompiledGoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-compiled-go-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.log = self.work / "go-invocations"
        self.environment = mock.patch.dict(os.environ, {
            "RC01_GO_TEST_LOG": str(self.log), "GOTOOLCHAIN": "auto",
            "GOENV": "/untrusted/goenv", "GOROOT": "/untrusted/root",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        shutil.copytree(FIXTURES, self.work / "feeds/packages")
        self.recipes = self.work / compiler.RECIPES
        self.install_compiler("1.27", "1.27.3")

    def install_compiler(self, default, version):
        binary = self.work / f"staging_dir/hostpkg/lib/go-{default}/bin/go"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(GO_FIXTURE.replace(b"go1.24.13", ("go" + version).encode()))
        binary.chmod(0o755)

    def test_built_compiler_is_checked_against_real_command_and_pinned_recipe(self):
        self.assertEqual(compiler.check(self.work), "go version go1.27.3 linux/amd64")
        self.assertEqual(self.log.read_text().splitlines(), [
            "local|off|unset|version", "local|off|unset|env GOROOT GOHOSTOS GOHOSTARCH",
        ])
        result = subprocess.run([sys.executable, "-B", str(GO_VALIDATOR), "--root", str(self.work)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "go version go1.27.3 linux/amd64\n")

    def test_different_actual_version_host_or_root_is_rejected(self):
        variants = ({"RC01_TEST_VERSION": "go version go1.27.2 linux/amd64"},
                    {"RC01_TEST_VERSION": "go version go1.27.3 linux/arm64"},
                    {"RC01_TEST_HOST_OS": "darwin"}, {"RC01_TEST_HOST_ARCH": "arm64"},
                    {"RC01_TEST_REPORTED_ROOT": str(self.work)})
        for environment in variants:
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                with self.assertRaises(compiler.GoVersionError):
                    compiler.check(self.work)

    def test_unreviewed_recipe_chain_never_executes_go(self):
        recipe = self.recipes / "golang1.27/Makefile"
        original = recipe.read_text()
        for old, new in (("GO_VERSION_MAJOR_MINOR:=1.27", "GO_VERSION_MAJOR_MINOR:=1.28"),
                         ("GO_VERSION_PATCH:=3", "GO_VERSION_PATCH:=3rc1"),
                         ("GO_VERSION_RC:=", "GO_VERSION_RC:=rc1"),
                         ("GO_BOOTSTRAP_VERSION:=bootstrap", "GO_BOOTSTRAP_VERSION:=1.24")):
            with self.subTest(change=new):
                self.assertIn(old, original)
                recipe.write_text(original.replace(old, new))
                with self.assertRaises(compiler.GoVersionError):
                    compiler.check(self.work)
        recipe.write_text(original)
        bootstrap_recipe = self.recipes / "golang-bootstrap/Makefile"
        bootstrap_recipe.write_text(bootstrap_recipe.read_text().replace("PATCH:=13", "PATCH:=rc"))
        with self.assertRaises(compiler.GoVersionError):
            compiler.check(self.work)
        bootstrap_recipe.unlink()
        with self.assertRaises(compiler.GoVersionError):
            compiler.check(self.work)
        self.assertFalse(self.log.exists())

    def test_default_version_selects_both_recipe_and_staged_binary(self):
        values = self.recipes / "golang-values.mk"
        values.write_text(values.read_text().replace("GO_DEFAULT_VERSION:=1.27", "GO_DEFAULT_VERSION:=1.28"))
        recipe = self.recipes / "golang1.28/Makefile"
        recipe.parent.mkdir()
        recipe.write_text((self.recipes / "golang1.27/Makefile").read_text().replace("1.27", "1.28"))
        self.install_compiler("1.28", "1.28.3")
        self.assertEqual(compiler.check(self.work), "go version go1.28.3 linux/amd64")
        self.assertEqual(compiler.versions(self.work), {"version": "1.28.3", "bootstrap": "1.24.13"})


class LocalToolchainPatch(unittest.TestCase):
    """The Go patch on pristine copies of the pinned recipes, with real make calls."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-go-patch-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.checkout = self.work / "packages"
        self.golang = self.checkout / "lang/golang"
        self.golang.mkdir(parents=True)
        self.originals = {}
        for name in ("golang-compiler.mk", "golang-host-build.mk", "golang-values.mk"):
            self.originals[name] = (FIXTURES / "lang/golang" / name).read_text()
            (self.golang / name).write_text(self.originals[name])
        subprocess.run(["git", "init", "--quiet", str(self.checkout)], check=True)

    def git_apply(self, *arguments):
        return subprocess.run(["git", "-C", str(self.checkout), "apply", *arguments, str(PATCH)],
                              capture_output=True, text=True)

    def test_patch_is_exact_and_reversible(self):
        self.assertEqual(self.git_apply("--check").returncode, 0)
        self.assertEqual(self.git_apply().returncode, 0)
        expected = dict(self.originals)
        expected["golang-compiler.mk"] = expected["golang-compiler.mk"].replace(
            "\t$(2) $(BASH) make.bash", "\t$(2) GOTOOLCHAIN=local $(BASH) make.bash")
        expected["golang-host-build.mk"] = expected["golang-host-build.mk"].replace(
            "\tGOENV=off\n", "\tGOENV=off \\\n\tGOTOOLCHAIN=local\n")
        for name, text in expected.items():
            self.assertEqual((self.golang / name).read_text(), text)
        self.assertEqual(self.git_apply("--reverse", "--check").returncode, 0)
        # Applied twice is refused, which is why prepare-rc01.sh tests the inverse first.
        self.assertNotEqual(self.git_apply("--check").returncode, 0)

    def test_local_toolchain_in_actual_make_calls(self):
        self.assertEqual(self.git_apply().returncode, 0)
        source = self.work / "compiler/src"
        source.mkdir(parents=True)
        (source / "make.bash").write_text(
            'printf "compiler|%s|%s|%s\\n" "$GOTOOLCHAIN" "$GOPROXY" "$GOSUMDB" >> "$RC01_TEST_CALLS"\n')
        (self.golang / "golang-build.sh").write_text(
            'printf "host|%s|%s|%s|%s\\n" "$GOTOOLCHAIN" "$GOENV" "$GOPROXY" "$GOSUMDB" >> "$RC01_TEST_CALLS"\n')
        makefile = self.work / "Makefile"
        makefile.write_text(f'''GO_INCLUDE_DIR:={self.golang}
BASH:=/bin/bash
include $(GO_INCLUDE_DIR)/golang-compiler.mk
include $(GO_INCLUDE_DIR)/golang-host-build.mk
.PHONY: all
all:
\t$(call GoCompiler/Default/Make,{source.parent},GOTOOLCHAIN=auto)
\t$(call GoHost/Host/Compile)
''')
        calls = self.work / "calls"
        env = clean_environ() | {"GOTOOLCHAIN": "auto", "GOENV": "/bad/goenv", "RC01_TEST_CALLS": str(calls),
                            "GOPROXY": "https://proxy.golang.org", "GOSUMDB": "sum.golang.org"}
        result = subprocess.run(["make", "--no-print-directory", "-f", str(makefile)],
                                cwd=self.work, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.read_text().splitlines(), [
            "compiler|local|https://proxy.golang.org|sum.golang.org",
            "host|local|off|https://proxy.golang.org|sum.golang.org",
        ])

    def test_changed_call_site_fails_the_check_and_leaves_both_files_unpatched(self):
        compiler_mk = self.golang / "golang-compiler.mk"
        compiler_mk.write_text(compiler_mk.read_text().replace("$(BASH) make.bash", "$(BASH) changed.bash"))
        before = {name: (self.golang / name).read_bytes() for name in self.originals}
        self.assertNotEqual(self.git_apply("--check").returncode, 0)
        self.assertNotEqual(self.git_apply().returncode, 0)
        self.assertEqual({name: (self.golang / name).read_bytes() for name in self.originals}, before)


if __name__ == "__main__":
    unittest.main()
