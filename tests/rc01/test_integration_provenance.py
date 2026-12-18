"""Reject false ancestry claims using an actual Git DAG."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("provenance", ROOT / "scripts/rc01-source-metadata.py")
provenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provenance)


class IntegrationProvenance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="rc01-ancestry-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "Fixture", "GIT_COMMITTER_NAME": "Fixture",
                    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
        self.git("init", "-q")
        tree = self.git("mktree", input="")
        base = self.git("commit-tree", tree, input="base\n")
        self.local = self.git("commit-tree", tree, "-p", base, input="local\n")
        self.upstream = self.git("commit-tree", tree, "-p", base, input="upstream\n")
        self.merge = self.git("commit-tree", tree, "-p", self.local, "-p", self.upstream,
                              input="integrate\n")
        self.git("update-ref", "HEAD", self.merge)
        self.document = {"schema": 2,
                         "integration": {"mode": "upstream-merges-with-local-overrides",
                                         "imported_head": self.upstream}}

    def git(self, *args, input=None):
        return subprocess.check_output(["git", *args], input=input, text=True,
                                       cwd=self.root, env=self.env).strip()

    def verify(self):
        return provenance.integration_metadata(self.document, self.root)

    def test_actual_merge_proves_upstream_ancestry_but_not_hardware(self):
        result = self.verify()
        self.assertEqual(result["source_head"], self.merge)
        self.assertTrue(result["ancestry_verified"])
        self.assertEqual(result["physical_acceptance"], "not-performed")

    def test_unmerged_upstream_cannot_be_claimed_by_metadata(self):
        self.git("update-ref", "HEAD", self.local)
        with self.assertRaisesRegex(ValueError, "ancestry"):
            self.verify()

    def test_short_ref_rejected(self):
        self.document["integration"]["imported_head"] = self.upstream[:12]
        with self.assertRaisesRegex(ValueError, "full commit"):
            self.verify()

    def test_only_target_changes_collide_with_declared_overrides(self):
        path = "ipq9570-be10000.dts"
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "rc01-platform-sources.json").write_text(json.dumps(
            {"local_overrides": [{"paths": [path]}]}))
        (self.root / path).write_text("changed")
        self.git("add", path)
        changed = self.git("commit-tree", self.git("write-tree"), "-p", self.merge,
                           input="board change\n")
        def check(base, target):
            return subprocess.check_output(
                ["sh", ROOT / "scripts/check-rc01-upstream.sh", base, target],
                text=True, cwd=self.root, env=self.env)
        self.assertNotIn("[COLLISION]", check(changed, self.merge))
        self.assertIn("[COLLISION] " + path, check(self.merge, changed))


class MetadataSummary(unittest.TestCase):
    def test_dnsmasq_summary_tracks_the_structured_build_record(self):
        with tempfile.TemporaryDirectory(prefix="rc01-summary-") as temporary:
            path = Path(temporary) / "metadata.json"
            for release in (12, 13):
                record = {
                    "integration_proof": {"mode": "upstream-merges-with-local-overrides",
                                          "ancestry_verified": True},
                    "kernel": {"version": "6.18.60", "sha256": "a" * 64},
                    "wireless": {"version": "7.2", "release": 51},
                    "software": {"ipq-wifi": {"release": 7, "source_commit": "b" * 40},
                                 "dnsmasq": {"version": "2.93", "release": release,
                                             "zero_length_fix": "c" * 40}}}
                path.write_text(json.dumps(record))
                output = subprocess.check_output(
                    [sys.executable, "-B", str(ROOT / "scripts/rc01-source-metadata.py"),
                     "--summary", str(path)], text=True)
                values = dict(line.split("=", 1) for line in output.splitlines())
                self.assertEqual(values["dnsmasq"], "2.93-r" + str(release) + "@" + "c" * 40)
                self.assertNotIn("dnsmasq=", (ROOT / ".github/workflows/build-rc01.yml").read_text())
