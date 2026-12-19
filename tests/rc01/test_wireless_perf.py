"""QCN9274 monitor/DS IRQ separation and idle DS completion statistics.

Offline, the ath12k patch series is replayed for wifi7/ppe_ds.c and for the
QCN9274 ring-mask table (upstream baseline below, pinned to the mac80211
PKG_HASH). With RC01_WIRELESS_SOURCE the prepared backports tree is read.
"""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from test_flowtable import function

ROOT = Path(__file__).resolve().parents[2]
WIRELESS = os.environ.get("RC01_WIRELESS_SOURCE")
ATH12K_PATCHES = ROOT / "package/kernel/mac80211/patches/ath12k"
HW = "drivers/net/wireless/ath/ath12k/wifi7/hw.c"
PPE_DS = "drivers/net/wireless/ath/ath12k/wifi7/ppe_ds.c"
GROUPS = 11  # ATH12K_EXT_IRQ_GRP_NUM_MAX
TABLE = "ath12k_wifi7_hw_ring_mask_qcn9274"
# backports-7.2 wifi7/hw.c lines 186-257, unchanged by the current series.
BASELINE_HASH = "6ec76a4cb0988b5382b2fc5053610a56ada90b8ef6a5a4f2807cd433badb9454"
BASELINE = """#define ATH12K_TX_RING_MASK_0 0x1
#define ATH12K_TX_RING_MASK_1 0x2
#define ATH12K_TX_RING_MASK_2 0x4
#define ATH12K_TX_RING_MASK_3 0x8
#define ATH12K_TX_RING_MASK_4 0x10

#define ATH12K_RX_RING_MASK_0 0x1
#define ATH12K_RX_RING_MASK_1 0x2
#define ATH12K_RX_RING_MASK_2 0x4
#define ATH12K_RX_RING_MASK_3 0x8

#define ATH12K_RX_ERR_RING_MASK_0 0x1

#define ATH12K_RX_WBM_REL_RING_MASK_0 0x1

#define ATH12K_REO_STATUS_RING_MASK_0 0x1

#define ATH12K_HOST2RXDMA_RING_MASK_0 0x1

#define ATH12K_RX_MON_RING_MASK_0 0x1
#define ATH12K_RX_MON_RING_MASK_1 0x2
#define ATH12K_RX_MON_RING_MASK_2 0x4

#define ATH12K_TX_MON_RING_MASK_0 0x1
#define ATH12K_TX_MON_RING_MASK_1 0x2

#define ATH12K_RX_MON_STATUS_RING_MASK_0 0x1
#define ATH12K_RX_MON_STATUS_RING_MASK_1 0x2
#define ATH12K_RX_MON_STATUS_RING_MASK_2 0x4

static const struct ath12k_hw_ring_mask ath12k_wifi7_hw_ring_mask_qcn9274 = {
	.tx  = {
		ATH12K_TX_RING_MASK_0,
		ATH12K_TX_RING_MASK_1,
		ATH12K_TX_RING_MASK_2,
		ATH12K_TX_RING_MASK_3,
	},
	.rx_mon_dest = {
		0, 0, 0, 0,
		0, 0, 0, 0,
		ATH12K_RX_MON_RING_MASK_0,
		ATH12K_RX_MON_RING_MASK_1,
		ATH12K_RX_MON_RING_MASK_2,
	},
	.rx = {
		0, 0, 0, 0,
		ATH12K_RX_RING_MASK_0,
		ATH12K_RX_RING_MASK_1,
		ATH12K_RX_RING_MASK_2,
		ATH12K_RX_RING_MASK_3,
	},
	.rx_err = {
		0, 0, 0,
		ATH12K_RX_ERR_RING_MASK_0,
	},
	.rx_wbm_rel = {
		0, 0, 0,
		ATH12K_RX_WBM_REL_RING_MASK_0,
	},
	.reo_status = {
		0, 0, 0,
		ATH12K_REO_STATUS_RING_MASK_0,
	},
	.host2rxdma = {
		0, 0, 0,
		ATH12K_HOST2RXDMA_RING_MASK_0,
	},
	.tx_mon_dest = {
		0, 0, 0,
	},
};

"""


def patch_sections(patch, source):
    """Return the diff sections of one patch that modify source."""
    return [part for part in re.split(r"(?m)(?=^--- (?:a/|/dev/null))", patch.read_text())
            if re.search(r"^\+\+\+ b/" + re.escape(source) + r"(?:\s|$)", part, re.M)]


def wireless_source(path, source):
    """Prepared source, or the ath12k series replayed for this one file."""
    if WIRELESS:
        return (Path(WIRELESS) / source).read_text()
    for patch in sorted(ATH12K_PATCHES.glob("*.patch")):
        selected = patch_sections(patch, source)
        if selected:
            subprocess.run(["patch", "-s", "--batch", "--fuzz=0", "-p1"],
                           input="".join(selected), text=True, cwd=path,
                           capture_output=True, check=True)
    return (path / source).read_text()


def hunks(section):
    for match in re.finditer(r"(?ms)^@@[^\n]*@@([^\n]*)\n(.*?)(?=^@@|\Z)", section):
        old, new = [], []
        for line in match[2].splitlines(True):
            if line.startswith("\\"):
                continue
            tag, text = line[:1], line[1:]
            if tag in (" ", "-"):
                old.append(text)
            if tag in (" ", "+"):
                new.append(text)
        yield match[1], "".join(old), "".join(new), match[2]


def ring_mask_source():
    """The prepared QCN9274 ring-mask table (offline: baseline + series hunks)."""
    if WIRELESS:
        return (Path(WIRELESS) / HW).read_text()
    recipe = (ROOT / "package/kernel/mac80211/Makefile").read_text()
    pin = re.search(r"^PKG_HASH:=(\S+)$", recipe, re.M)[1]
    if pin != BASELINE_HASH:
        raise AssertionError("backports changed: refresh BASELINE from the new wifi7/hw.c")
    text = BASELINE
    for patch in sorted(ATH12K_PATCHES.glob("*.patch")):
        for section in patch_sections(patch, HW):
            for header, old, new, body in hunks(section):
                if text.count(old) == 1 and old.strip():
                    text = text.replace(old, new)
                elif TABLE in header or TABLE in body or "RX_MON_RING_MASK" in body:
                    raise AssertionError(f"{patch.name}: hunk on {TABLE} does not apply to the "
                                         "baseline; verify with RC01_WIRELESS_SOURCE")
    return text


def ring_mask(source, name=TABLE):
    match = re.search(r"(?ms)^static const struct ath12k_hw_ring_mask " + re.escape(name)
                      + r" = \{\n(.*?)^\};", source)
    if not match:
        raise AssertionError(f"missing {name}")
    body = re.sub(r"/\*.*?\*/|//[^\n]*", "", match[1], flags=re.S)
    table = {}
    for field, values in re.findall(r"\.(\w+)\s*=\s*\{(.*?)\}", body, re.S):
        slots, index = ["0"] * GROUPS, 0
        for item in (value.strip() for value in values.split(",")):
            if not item:
                continue
            designated = re.fullmatch(r"\[\s*(\d+)\s*\]\s*=\s*(\S+)", item)
            if designated:
                index, item = int(designated[1]), designated[2]
            if index >= GROUPS:
                raise AssertionError(f"{name}.{field} overflows {GROUPS} groups")
            slots[index] = "0" if re.fullmatch(r"0x0+|0", item) else item
            index += 1
        table[field] = slots
    return table


def overrides():
    data = json.loads((ROOT / "scripts/rc01-platform-sources.json").read_text())
    return {path for entry in data["local_overrides"] for path in entry["paths"]}


class MonitorRingMask(unittest.TestCase):
    """rx_mon_dest leaves the wrapped MSI vectors shared with DS/TX group 0."""

    @classmethod
    def setUpClass(cls):
        cls.table = ring_mask(ring_mask_source())
        cls.baseline = ring_mask(BASELINE)

    def test_baseline_matches_the_pinned_upstream_layout(self):
        self.assertEqual(self.baseline["rx_mon_dest"][8:], ["ATH12K_RX_MON_RING_MASK_0",
                                                            "ATH12K_RX_MON_RING_MASK_1",
                                                            "ATH12K_RX_MON_RING_MASK_2"])

    def test_monitor_destinations_move_to_groups_4_to_6(self):
        self.assertEqual(self.table["rx_mon_dest"],
                         ["0"] * 4 + ["ATH12K_RX_MON_RING_MASK_0", "ATH12K_RX_MON_RING_MASK_1",
                                      "ATH12K_RX_MON_RING_MASK_2"] + ["0"] * 4)

    def test_tx_and_reo_rx_groups_are_unchanged(self):
        self.assertEqual(self.table["tx"][:4], ["ATH12K_TX_RING_MASK_%d" % i for i in range(4)])
        self.assertEqual(self.table["rx"][4:8], ["ATH12K_RX_RING_MASK_%d" % i for i in range(4)])
        for field, slots in self.baseline.items():
            if field != "rx_mon_dest":
                with self.subTest(field=field):
                    self.assertEqual(self.table[field], slots)

    def test_wrapped_groups_8_to_10_are_empty(self):
        for field, slots in self.table.items():
            with self.subTest(field=field):
                self.assertEqual(slots[8:], ["0"] * 3)


class IdleCompletionStatistics(unittest.TestCase):
    """Compile the real ath12k_wifi7_ds_service() against recording stubs."""

    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("cc")
        if not compiler:
            raise AssertionError("DS service regression requires host cc")
        cls.temp = tempfile.TemporaryDirectory(prefix="rc01-ds-service-")
        cls.addClassCleanup(cls.temp.cleanup)
        path = Path(cls.temp.name)
        (path / "src").mkdir()
        source = wireless_source(path / "src", PPE_DS)
        (path / "prepared_ds_service.inc").write_text(function(source, "ath12k_wifi7_ds_service"))
        cls.executable = path / "ds-service"
        result = subprocess.run(
            [compiler, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
             "-Wno-unused-parameter", "-Wno-unused-label", "-I", str(path),
             str(ROOT / "tests/rc01/ds_service_harness.c"), "-o", str(cls.executable)],
            capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stderr)

    def case(self, name):
        result = subprocess.run([str(self.executable), name], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "host-ds-service:ok")

    def test_empty_ring_skips_counter_updates_but_still_flushes_and_syncs(self):
        self.case("empty")

    def test_ack_and_drop_update_every_counter_and_refill(self):
        self.case("ack-drop")

    def test_ack_only_does_not_touch_the_drop_counter(self):
        self.case("ack-only")

    def test_bad_cookie_without_completion_keeps_fault_handling(self):
        self.case("fault-only")


class LocalOverrideRegistration(unittest.TestCase):
    def test_new_93x_ath12k_patches_are_tracked_local_overrides(self):
        patches = sorted(ATH12K_PATCHES.glob("93*.patch"))
        self.assertTrue(patches, "monitor IRQ and DS statistics changes belong in new 93x patches")
        tracked = overrides()
        for patch in patches:
            with self.subTest(patch=patch.name):
                self.assertIn(str(patch.relative_to(ROOT)), tracked)

    def test_patches_carrying_this_contract_are_tracked(self):
        tracked = overrides()
        carriers = []
        for patch in sorted(ATH12K_PATCHES.glob("*.patch")):
            if patch.name.startswith("906-"):
                continue
            text = patch.read_text()
            if ((patch_sections(patch, HW) and "RX_MON_RING_MASK" in text)
                    or (patch_sections(patch, PPE_DS) and "ath12k_wifi7_ds_service" in text)):
                carriers.append(patch)
        self.assertTrue(carriers, "no ath12k patch changes the QCN9274 monitor mask or DS service")
        for patch in carriers:
            with self.subTest(patch=patch.name):
                self.assertIn(str(patch.relative_to(ROOT)), tracked)


if __name__ == "__main__":
    unittest.main()
