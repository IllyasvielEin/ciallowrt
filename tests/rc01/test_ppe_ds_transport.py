"""Compile the prepared PPE Direct Switch index transport against host stubs.

ppe_ds_sync_locked(), ppe_ds_poll() and ppe_ds_poll_retry() come from the
replayed qualcommbe patches (or RC01_KERNEL_SOURCE). Seeded defects in the
extracted source prove that each scenario observes the behaviour it names.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from test_ds_lifecycle import declaration
from test_flowtable import function, ppe_source

ROOT = Path(__file__).resolve().parents[2]
PPE_DS = "drivers/net/ethernet/qualcomm/ppe/ppe_ds.c"
PPE_DS_API = "include/linux/soc/qcom/ppe-ds.h"
FUNCTIONS = ("ppe_ds_read", "ppe_ds_write", "ppe_ds_mask", "ppe_ds_ring_sample",
             "ppe_ds_sync_locked", "qcom_ppe_ds_sync", "qcom_ppe_ds_refill_ready",
             "ppe_ds_refill", "ppe_ds_complete", "ppe_ds_poll_retry", "ppe_ds_poll")
SCENARIOS = ("idle", "reo-only", "tcl-only", "edma-progress", "wrap", "bounds",
             "refill-short", "tx-deferred", "more-reo")
# (scenario expected to catch it, pattern in the prepared source, replacement)
DEFECTS = {
    "unwrapped-up-count": ("wrap", r"\(reo_prod - ds->tx_prod\) &\s*\(ds->cfg\.reo2ppe_count - 1\)",
                           "(reo_prod - ds->tx_prod)"),
    "unbounded-reo-producer": ("bounds", r"reo_prod >= ds->cfg\.reo2ppe_count \|\|", ""),
    "redundant-tx-producer-write": ("idle", r"if \(reo_prod != ds->tx_prod\)", "if (1)"),
    "no-tx-deferred-timer": ("tx-deferred", r"if \(retry_rx \|\| defer_tx\)", "if (retry_rx)"),
    "restarting-retry-timer": ("refill-short", r"return HRTIMER_NORESTART;", "return HRTIMER_RESTART;"),
    "lost-refill-short": ("refill-short", r"WRITE_ONCE\(ds->refill_short, count < needed\);",
                          "WRITE_ONCE(ds->refill_short, false);"),
    "ignored-more-reo": ("more-reo", r"\|\|\s*\(ds->cfg\.ops->more_reo && ds->cfg\.ops->more_reo\(ds->cfg\.priv\)\)",
                         ""),
}


class PreparedTransport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = shutil.which("cc")
        if not cls.compiler:
            raise AssertionError("PPE DS transport regression requires host cc")
        cls.temp = tempfile.TemporaryDirectory(prefix="rc01-ppe-ds-transport-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.path = Path(cls.temp.name)
        (cls.path / "src").mkdir()
        source = ppe_source(cls.path / "src", PPE_DS)
        api = ppe_source(cls.path / "src", PPE_DS_API)
        types = "".join(declaration(api, name, True) for name in
                        ("qcom_ppe_ds_buffer", "qcom_ppe_ds_ops", "qcom_ppe_ds_config"))
        types += "".join(line + "\n" for line in re.findall(r"(?m)^#define PPE_DS_\w+[ \t]+[^\n\\]+$", source))
        types += "".join(declaration(source, name, True) for name in
                         ("ppe_ds_ring_stats", "ppe_ds_irq", "ppe_ds_provider", "qcom_ppe_ds"))
        cls.types = types
        cls.functions = "".join(function(source, name) for name in FUNCTIONS)

    def build(self, functions, name):
        directory = self.path / name
        directory.mkdir()
        (directory / "prepared_types.inc").write_text(self.types)
        (directory / "prepared_functions.inc").write_text(functions)
        executable = directory / "ppe-ds-transport"
        result = subprocess.run(
            [self.compiler, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
             "-Wno-unused-parameter", "-I", str(directory),
             str(ROOT / "tests/rc01/ppe_ds_transport_harness.c"), "-o", str(executable)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return executable

    def run_case(self, executable, scenario):
        return subprocess.run([str(executable), scenario], capture_output=True, text=True, timeout=10)

    def test_prepared_transport_scenarios(self):
        executable = self.build(self.functions, "prepared")
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                result = self.run_case(executable, scenario)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.strip(), "host-ppe-ds-transport:ok")

    def test_seeded_defects_are_detected(self):
        for name, (scenario, pattern, replacement) in DEFECTS.items():
            with self.subTest(defect=name):
                mutated, count = re.subn(pattern, replacement, self.functions)
                self.assertEqual(count, 1, f"defect {name} no longer matches the prepared source")
                result = self.run_case(self.build(mutated, name), scenario)
                self.assertNotEqual(result.returncode, 0, f"{scenario} accepted defect {name}")
                self.assertIn("expectation failed", result.stderr)


if __name__ == "__main__":
    unittest.main()
