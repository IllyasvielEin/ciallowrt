"""Black-box checks for the same local and CI unittest launcher."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class RegressionRunner(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.tests = self.root / "tests/rc01"
        self.tests.mkdir(parents=True)
        (self.root / "scripts").mkdir()
        script = Path(__file__).resolve().parents[2] / "scripts/test-rc01.py"
        self.assertTrue(script.is_file(), "missing RC01 test runner")
        shutil.copy2(script, self.root / "scripts")

    def run_tests(self):
        return subprocess.run([sys.executable, "-B", "scripts/test-rc01.py", "-j", "2"],
                              cwd=self.root, capture_output=True, text=True, timeout=30)

    def test_discovers_new_modules_and_shares_the_shell_fixture(self):
        for name in ("test_runtime", "test_status", "test_new"):
            (self.tests / f"{name}.py").write_text(
                "import os, unittest\nfrom pathlib import Path\n"
                "class Check(unittest.TestCase):\n"
                "    def test_one(self):\n"
                "        Path(__name__).write_text(str(os.getpid()))\n")
        (self.tests / "testskip.py").write_text('import unittest\nraise unittest.SkipTest("missing input")\n')
        result = self.run_tests()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 4 tests", result.stderr)
        self.assertIn("missing input", result.stderr)
        self.assertIn("skipped=1", result.stderr)
        self.assertEqual((self.root / "test_runtime").read_text(), (self.root / "test_status").read_text())
        self.assertTrue((self.root / "test_new").is_file())

    def test_empty_suite_import_error_and_failure_do_not_pass(self):
        for code, message in (("", "No tests"), ('raise RuntimeError("bad import")', "bad import"),
                              ("import unittest\nclass Fail(unittest.TestCase):\n"
                               "    def test_one(self): self.fail('bad assertion')", "bad assertion")):
            with self.subTest(message=message):
                (self.tests / "test_new.py").write_text(code)
                result = self.run_tests()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
