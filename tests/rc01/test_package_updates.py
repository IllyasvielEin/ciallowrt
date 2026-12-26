"""Pinned feeds, controlled patches and their application by prepare-rc01.sh; offline."""
from pathlib import Path
import os
import subprocess
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_fixture as fixture  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "config/rc01/patches"
PREPARE = (ROOT / "scripts/prepare-rc01.sh").read_text()
FEEDS = dict(re.fullmatch(r"src-git (\S+) \S+\^([0-9a-f]{40})", line).groups()
             for line in (ROOT / "config/rc01/feeds.conf").read_text().splitlines() if line)


def variable(text, name):
    values = [line.split(":=", 1)[1] for line in text.splitlines() if line.startswith(name + ":=")]
    if len(values) != 1:
        raise AssertionError(f"expected one {name}, got {values}")
    return values[0]


def patch_list():
    block = re.search(r"rc01_patches='([^']*)'", PREPARE)[1]
    return [tuple(line.split(":", 1)) for line in block.splitlines()]


class PinnedFeeds(unittest.TestCase):
    def test_deferred_index_scans_the_patched_source_once(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "source").mkdir()
            (work / "source/Makefile").write_text("upstream\n")
            (work / "feeds.conf").write_text(f"src-cpy demo {work}/source\n")
            fixture.executable(work / "gmake", """
                case "$*" in
                    -v) echo 'GNU Make 4.4' ;;
                    *SCAN_TARGET=packageinfo*) cat feeds/demo/Makefile >> scans ;;
                esac
            """)
            env = os.environ | {"TOPDIR": directory, "PATH": directory + os.pathsep + os.environ["PATH"]}

            def update(*options):
                return subprocess.run([ROOT / "scripts/feeds", "update", *options], env=env,
                                      cwd=work, text=True, capture_output=True)

            self.assertEqual(update("-a", "-n").returncode, 0)
            self.assertEqual((work / "feeds/demo/Makefile").read_text(), "upstream\n")
            self.assertFalse((work / "scans").exists())
            (work / "feeds/demo/Makefile").write_text("patched\n")
            self.assertEqual(update("-i").returncode, 0)
            self.assertEqual((work / "scans").read_text(), "patched\n")
            self.assertEqual(update("-a").returncode, 0)
            self.assertEqual((work / "scans").read_text(), "patched\nupstream\n")
            self.assertNotEqual(update("-i", "-n").returncode, 0)
            (work / "source").rename(work / "missing")
            self.assertNotEqual(update("-a", "-n").returncode, 0)

    def test_every_feed_line_is_a_full_commit_pin_and_only_the_daeuniverse_feed_remains_of_dae(self):
        lines = (ROOT / "config/rc01/feeds.conf").read_text().splitlines()
        for line in lines:
            self.assertRegex(line, r"^src-git [a-z0-9_-]+ https://\S+\.git\^[0-9a-f]{40}$")
        self.assertEqual(set(FEEDS), {"packages", "luci", "routing", "nikki", "daeuniverse"})
        self.assertEqual(FEEDS["daeuniverse"], "2feceaca37f9f54754a95a574a86220f508854ac")
        self.assertEqual(len(lines), len(FEEDS))
        self.assertNotIn("daede", (ROOT / "config/rc01/feeds.conf").read_text())

    def test_prepare_lists_each_patch_once_for_a_pinned_feed(self):
        listed = patch_list()
        patches = {p.relative_to(ROOT).as_posix() for p in PATCHES.glob("*/*.patch")}
        self.assertEqual({patch for _, patch in listed}, patches)
        self.assertEqual(len(listed), len(patches))
        for feed, _ in listed:
            self.assertIn(feed, FEEDS)

    def test_prepare_has_no_resolver_replay_or_dae_inputs(self):
        for text in ("software-sources", ".rc01-sources", "RC01_WITH_DAE", "RC01_UPDATE_MODE",
                     "RC01_REPLAY", "dae.config", "daede"):
            self.assertNotIn(text, PREPARE)
        for text in ("scripts/feeds update -a", "feeds.conf"):
            self.assertIn(text, PREPARE)


class PrepareAppliesControlledPatches(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rc01-prepare-patches-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.project = fixture.make_project(self.work)

    def prepare(self):
        return fixture.run_prepare(self.project, sys.executable)

    def recipe(self, feed, path):
        return (self.project / "feeds" / feed / path).read_text()

    def test_every_patch_is_checked_then_applied_before_the_package_index_is_built(self):
        result, events = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(events.index("feeds update -a -n"), events.index("feeds update -i"))
        self.assertIn("GOTOOLCHAIN=local", self.recipe("packages", "lang/golang/golang-compiler.mk"))
        self.assertIn("GOTOOLCHAIN=local", self.recipe("packages", "lang/golang/golang-host-build.mk"))
        tailscale = self.recipe("packages", "net/tailscale/Makefile")
        mihomo = self.recipe("nikki", "mihomo-meta/Makefile")
        self.assertEqual(variable(tailscale, "PKG_RELEASE"), "1")
        self.assertRegex(variable(mihomo, "PKG_SOURCE_VERSION"), r"^[0-9a-f]{40}$")
        self.assertIn("SOURCE_DATE_EPOCH", variable(mihomo, "PKG_BUILD_TIME"))
        # Applied patches stay uncommitted so the feed remains at its pinned HEAD.
        self.assertEqual(variable(self.recipe("daeuniverse", "honk/Makefile"), "PKG_RELEASE"), "2")
        for feed in ("packages", "nikki", "daeuniverse"):
            self.assertEqual(fixture.git(self.project / "feeds" / feed, "rev-parse", "HEAD"), FEEDS_FIXTURE(self.project)[feed])

    def test_split_prepare_fetches_once_and_checks_pins_before_setup(self):
        def run(flag):
            return fixture.run_prepare(self.project, sys.executable, args=[flag])

        result, events = run("--feeds-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, ["feeds update -a -n"])
        self.assertFalse((self.project / ".config").exists())
        result, events = run("--skip-feeds")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(event.startswith("feeds update -a") for event in events))
        self.assertEqual(events.count("feeds update -i"), 1)
        self.assertIn("validate", events)
        self.assertTrue(any("install -p daeuniverse honk luci-app-honk" in e for e in events))

    def test_feed_drift_stops_both_prepare_stages(self):
        pins = FEEDS_FIXTURE(self.project)
        for name in pins:
            feed = self.project / "feeds" / name
            fixture.git(feed, "commit", "--allow-empty", "-m", "unpinned")
            for flag in ("--feeds-only", "--skip-feeds"):
                with self.subTest(feed=name, flag=flag):
                    result, events = fixture.run_prepare(self.project, sys.executable, args=[flag])
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Feed {name} is not at its pinned commit", result.stderr)
                    self.assertNotIn("feeds update -i", events)
            fixture.git(feed, "checkout", "--detach", pins[name])

    def test_bootstrap_modes_replace_previous_settings_before_validation(self):
        base = self.project / "defconfig/qualcommbe-rc01.config"
        base.write_text('CONFIG_GOLANG_BUILD_BOOTSTRAP=y\nCONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="/old"\n')
        for mode, expected in (
            ("external", ['# CONFIG_GOLANG_BUILD_BOOTSTRAP is not set', 'CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="/go"']),
            ("source", ['CONFIG_GOLANG_BUILD_BOOTSTRAP=y', 'CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT=""']),
        ):
            env = {"RC01_GO_BOOTSTRAP_MODE": mode, "RC01_GO_BOOTSTRAP_ROOT": "/go"}
            result, events = fixture.run_prepare(self.project, sys.executable, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertLess(events.index("defconfig"), events.index("validate"))
            self.assertEqual((self.project / ".config").read_text().splitlines(), expected)

    def test_honk_recipe_drift_stops_prepare(self):
        recipe = self.project / "feeds/daeuniverse/honk/Makefile"
        recipe.write_text(recipe.read_text().replace("PKG_RELEASE:=1", "PKG_RELEASE:=5"))
        result, events = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("patch does not apply", result.stderr)
        self.assertNotIn("feeds update -i", events)

    def test_second_run_recognises_applied_patches_and_changes_nothing(self):
        self.assertEqual(self.prepare()[0].returncode, 0)
        before = {p: p.read_bytes() for p in (self.project / "feeds").rglob("*") if p.is_file() and ".git" not in p.parts}
        result, _ = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("Already applied"), len(patch_list()))
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_feed_not_at_its_pinned_commit_is_rejected_before_any_patch(self):
        feed = self.project / "feeds/packages"
        (feed / "extra").write_text("moves HEAD\n")
        fixture.git(feed, "add", "-A")
        fixture.git(feed, "commit", "--quiet", "-m", "unpinned")
        result, events = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not at its pinned commit", result.stderr)
        self.assertNotIn("GOTOOLCHAIN=local", self.recipe("packages", "lang/golang/golang-compiler.mk"))
        self.assertNotIn("feeds update -i", events)

    def test_patch_that_does_not_apply_fails_check_without_touching_that_recipe(self):
        path = self.project / "feeds/nikki/mihomo-meta/Makefile"
        drifted = path.read_text().replace("PKG_BUILD_PARALLEL:=1", "PKG_BUILD_PARALLEL:=0")
        self.assertNotEqual(drifted, path.read_text())
        path.write_text(drifted)
        result, events = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("patch does not apply", result.stderr)
        self.assertEqual(path.read_text(), drifted)
        self.assertNotIn("feeds update -i", events)
        self.assertNotIn("defconfig", events)


def FEEDS_FIXTURE(project):
    conf = (project / "config/rc01/feeds.conf").read_text()
    return dict(re.fullmatch(r"src-git (\S+) \S+\^([0-9a-f]{40})", line).groups() for line in conf.splitlines())


if __name__ == "__main__":
    unittest.main()
