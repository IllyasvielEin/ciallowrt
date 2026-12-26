"""Exercise read-only preflight and fan fault handling against fake sysfs."""
from pathlib import Path
from functools import cache
import os
import struct
import json
import shlex
import shutil
from test_images import MEMBERS, TAR_CASES, rootfs, write_upgrade
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / "package/emortal/rc01-platform/files"
LAYOUT = json.loads((ROOT / 'config/rc01/layout.json').read_text())
BUSYBOX = os.environ.get("BUSYBOX") or shutil.which("busybox")
DTC, FDTGET = shutil.which("dtc"), shutil.which("fdtget")


# Expected map semantics shared with the ucode collector comparison.
ENV_MAP_CASES = [
    ("canonical", "/dev/mtd12 0x0 0x10000 0x20000 2", True),
    ("bare-hex", "/dev/mtd12 0 10000 20000 2", True),
    ("uppercase", "/dev/mtd12 0X0 0X10000 0X20000 0X2", True),
    ("decimal-looking-size-is-hex", "/dev/mtd12 0 65536 131072 2", False),
    ("wrong-device", "/dev/mtd13 0 0x10000 0x20000 2", False),
    ("wrong-offset", "/dev/mtd12 1 0x10000 0x20000 2", False),
    ("wrong-size", "/dev/mtd12 0 0x40000 0x20000 2", False),
    ("wrong-erase", "/dev/mtd12 0 0x10000 0x40000 2", False),
    ("wrong-range", "/dev/mtd12 0 0x10000 0x20000 3", False),
    ("partial-number", "/dev/mtd12 0 0x10000junk 0x20000 2", False),
    ("overflow-size", "/dev/mtd12 0 0x10000000000010000 0x20000 2", False),
    ("overflow-offset", "/dev/mtd12 18446744073709551616 0x10000 0x20000 2", False),
    ("attached-comment", "/dev/mtd12 0 0x10000 0x20000 2#comment", True),
    ("comment-before-fields", "/dev/mtd12#comment 0 0x10000 0x20000 2", False),
    ("missing-number", "/dev/mtd12 0 0x10000 0x20000", False),
    ("redundant", "/dev/mtd12 0 0x10000 0x20000 2\n/dev/mtd12 0 0x10000 0x20000 2", False),
    ("split-entry", "/dev/mtd12 0 0x10000\n0x20000 2", False),
]


class Runtime(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rc01-runtime-test-")
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.env = os.environ | {"RC01_SYSFS": str(self.work / "sys"), "RC01_FAN_LIBRARY": "1",
                                 "RC01_PROC": str(self.work / "proc"),
                                 "RC01_LAYOUT_FILE": str(FILES / 'rc01-layout.sh'),
                                 "RC01_ENV_CONFIG": str(self.work / "fw_env.config")}

    def write(self, name, value):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value) + "\n")
        return path

    def shell(self, library, command, shell=None):
        return subprocess.run((shell or ["sh"]) + ["-c", f'. "{FILES / library}"; {command}'], env=self.env,
                              capture_output=True, text=True)

    def fan(self):
        self.write("sys/class/hwmon/hwmon8/name", "emc2305")
        self.write("sys/class/hwmon/hwmon8/pwm1", 77)
        self.write("sys/class/hwmon/hwmon8/fan1_input", 960)
        self.write("sys/class/hwmon/hwmon8/fan1_fault", 0)
        self.write("sys/class/thermal/thermal_zone7/type", "nss-top-thermal")
        self.write("sys/class/thermal/thermal_zone7/temp", 45000)
        device = self.work / "sys/devices/i2c-4/4-002f"; device.mkdir(parents=True)
        (self.work / "sys/class/hwmon/hwmon8/device").symlink_to(device)

    def layout(self):
        lines = ['dev: size erasesize name']
        for key, part in LAYOUT['partitions'].items():
            index = {'rootfs': 41, 'appsblenv': 12}.get(key, part['index'] + 100)
            lines.append(f'mtd{index}: {part["bytes"]:08x} 00020000 "{part["name"]}"')
            for field, value in {'name': part['name'], 'offset': part['offset'], 'size': part['bytes'],
                                 'erasesize': 131072, 'writesize': 2048, 'bad_blocks': 0, 'ecc_failures': 0}.items():
                self.write(f'sys/class/mtd/mtd{index}/{field}', value)
        self.write('proc/mtd', '\n'.join(lines))
        self.write("sys/class/ubi/ubi0/mtd_num", 41)
        self.write("sys/class/ubi/ubi0_0/name", "kernel")
        self.write("sys/class/ubi/ubi0_1/name", "rootfs")
        self.write("sys/class/ubi/ubi0_2/name", "rootfs_data")
        self.write("fw_env.config", "/dev/mtd12 0x0 0x10000 0x20000 2")

    def preflight(self, crc=True, shell=None):
        mock = """fw_printenv() {
            [ "$FW_ENV_STRICT_CRC" = 1 ] && [ "$#" = 0 ] || return 1
            echo machid="${MACHID:-8050301}"
            echo "$EXTRA_ENV"
        }; """ if crc else 'fw_printenv() { echo machid=8050301; return 1; }; '
        return self.shell("rc01.sh", mock + "rc01_check_layout", shell=shell)

    def test_bootloader_environment(self):
        self.layout()
        for value, ok in (("config_name=config@al02-c6", True), ("config_name=bad", False),
                          ("config_name=config@al02-c4=bad", False), ("other=config_name=bad", True)):
            self.env["EXTRA_ENV"] = value
            self.assertEqual(self.preflight().returncode == 0, ok)
        self.env["MACHID"] = "bad"
        self.assertIn("unexpected bootloader machid", self.preflight().stderr)

    def test_fan_discovery_does_not_depend_on_bus_or_hwmon_number(self):
        self.fan()
        result = self.shell("rc01-fan-guard", "rc01_fan_find && rc01_fan_sample")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_stopped_fan_is_a_fault(self):
        self.fan(); self.write("sys/class/hwmon/hwmon8/fan1_input", 0)
        self.assertNotEqual(self.shell("rc01-fan-guard", "rc01_fan_find && rc01_fan_sample").returncode, 0)

    def test_missing_or_malformed_temperature_is_a_fault(self):
        self.fan(); self.write("sys/class/thermal/thermal_zone7/temp", "not-a-temperature")
        self.assertNotEqual(self.shell("rc01-fan-guard", "rc01_fan_find && rc01_fan_sample").returncode, 0)

    def test_monitor_latches_full_speed_after_repeated_tach_failures(self):
        self.fan()
        command = '''logger() { printf '%s\\n' "$*"; }
        ticks=0
        sleep() {
            ticks=$((ticks + 1))
            [ "$ticks" -le 4 ] || return 1
            if [ "$ticks" -ge 2 ]; then printf '0\\n' > "$RC01_SYSFS/class/hwmon/hwmon8/fan1_input"; fi
        }
        rc01_fan_main
        '''
        result = self.shell("rc01-fan-guard", command)
        self.assertIn("full-speed floor latched", result.stdout)
        self.assertEqual((self.work / "sys/class/hwmon/hwmon8/pwm1").read_text().strip(), "255")

    def test_layout_accepts_renumbered_mtd_and_uppercase_names(self):
        self.layout()
        result = self.preflight()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_environment_map_comments_and_tool_numeric_semantics(self):
        for shell in [None, BUSYBOX] if BUSYBOX else [None]:
            for name, comment, _, expected, result in environment_map_results(shell):
                with self.subTest(case=name, comment=comment, shell=shell):
                    self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_wrong_environment_size_is_rejected(self):
        self.layout(); self.write("fw_env.config", "/dev/mtd12 0x0 0x40000 0x20000 2")
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_invalid_crc_is_rejected(self):
        self.layout()
        self.assertNotEqual(self.preflight(crc=False).returncode, 0)

    def test_stock_dual_slot_layout_is_rejected(self):
        self.layout(); self.write("sys/class/mtd/mtd41/size", 60 * 1024 * 1024)
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_wrong_start_with_correct_size_is_rejected(self):
        self.layout(); self.write('sys/class/mtd/mtd41/offset', 24641536)
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_identity_partition_must_be_at_the_new_location(self):
        self.layout(); self.write('sys/class/mtd/mtd124/offset', 150470656)
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_identity_bad_block_or_uncorrectable_ecc_is_rejected(self):
        for node, field in [('mtd124', 'bad_blocks'), ('mtd123', 'ecc_failures')]:
            with self.subTest(node=node, field=field):
                self.layout(); self.write(f'sys/class/mtd/{node}/{field}', 1)
                self.assertNotEqual(self.preflight().returncode, 0)

    def test_rootfs_bad_block_reserve_is_enforced(self):
        self.layout(); self.write('sys/class/mtd/mtd41/bad_blocks', 40)
        self.assertEqual(self.preflight().returncode, 0)
        self.write('sys/class/mtd/mtd41/bad_blocks', 41)
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_missing_layout_contract_fails_closed(self):
        self.layout(); self.env['RC01_LAYOUT_FILE'] = str(self.work / 'missing-layout.sh')
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_missing_data_volume_is_rejected(self):
        self.layout(); (self.work / 'sys/class/ubi/ubi0_2/name').unlink()
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_changed_rootfs_volume_id_is_rejected(self):
        self.layout(); self.write("sys/class/ubi/ubi0_1/name", "ubootenv")
        self.assertNotEqual(self.preflight().returncode, 0)

    def test_platform_image_failure_is_not_forceable(self):
        platform = ROOT / "target/linux/qualcommbe/ipq95xx/base-files/lib/upgrade/platform.sh"
        for status, expected in ((0, 0), (1, 74)):
            with self.subTest(status=status):
                command = f'board_name() {{ echo xiaomi,be10000; }}; rc01_check_image() {{ return {status}; }};'
                result = self.shell(platform, command + " platform_check_image image.bin")
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_platform_aborts_before_nand_on_layout_failure(self):
        platform = ROOT / "target/linux/qualcommbe/ipq95xx/base-files/lib/upgrade/platform.sh"
        for status, expected in ((1, "failed"), (0, "nand")):
            result = self.shell(platform, f"""
                board_name() {{ echo xiaomi,be10000; }}
                rc01_check_layout() {{ return {status}; }}
                nand_do_upgrade_failed() {{ echo failed; }}
                nand_do_upgrade() {{ echo nand; }}
                platform_do_upgrade image
                echo completed
            """)
            self.assertEqual((result.returncode, result.stdout.strip()), (1, expected))

    @unittest.skipUnless(BUSYBOX, "BusyBox ash required")
    def test_nand_pipeline_failures_never_report_success(self):
        nand = ROOT / "package/base-files/files/lib/upgrade/nand.sh"
        script = nand.read_text().replace(". /lib/functions.sh", "")
        image = self.work / "upgrade.tar"
        write_upgrade(image, MEMBERS, b"fit", rootfs())
        for failure, expected in (("rootfs", ["rootfs", "failed"]), ("kernel", ["rootfs", "kernel", "failed"]),
                                  ("extract", ["rootfs", "failed"]), ("none", ["rootfs", "kernel", "success"])):
            with self.subTest(failure=failure):
                result = subprocess.run([BUSYBOX, "ash", "-c", script + """
                    sync() { :; }
                    identify_if_gzip() { :; }
                    identify() { echo tar; }
                    identify_tar() { echo squashfs; }
                    find_mtd_index() { :; }
                    nand_find_ubi() { echo ubi0; }
                    nand_find_volume() { echo "$2"; }
                    nand_upgrade_prepare_ubi() { writing=1; }
                    tar() {
                        "$BUSYBOX" tar "$@" || return 1
                        [ "$writing:$FAIL" != 1:extract ]
                    }
                    ubiupdatevol() {
                        cat >/dev/null
                        echo "${1#/dev/}"
                        [ "$1" != "/dev/$FAIL" ]
                    }
                    nand_do_upgrade_success() { echo success; exit 0; }
                    nand_do_upgrade_failed() { echo failed; exit 1; }
                    nand_do_upgrade "$1"
                """, "ash", str(image)], capture_output=True, text=True,
                    env=self.env | {"BUSYBOX": BUSYBOX, "FAIL": failure})
                self.assertEqual(result.stdout.splitlines()[1:], expected, result.stderr)
                self.assertEqual(result.returncode, int(failure != "none"))

    def upgrade_image(self, members=MEMBERS, replace=None, used=4096):
        self.layout()
        dts = """/dts-v1/;
/ {
    images { kernel-1 { data = <1>; }; fdt-1 { data = <2>; }; };
    configurations {
        default = "config@al02-c4";
        config@al02-c4 { kernel = "kernel-1"; fdt = "fdt-1"; };
        config@al02-c6 { kernel = "kernel-1"; fdt = "fdt-1"; };
    };
};"""
        source = self.write("image.dts", dts.replace(*replace) if replace else dts)
        fit = self.work / "kernel.fit"
        subprocess.run([DTC, "-I", "dts", "-O", "dtb", "-o", str(fit), str(source)],
                       check=True, capture_output=True)
        image = self.work / "sysupgrade.bin"
        root = bytearray(rootfs())
        struct.pack_into("<Q", root, 40, used)
        write_upgrade(image, members, fit.read_bytes(), root)
        tools = self.work / "tools"
        tools.mkdir(exist_ok=True)
        for applet in ("awk", "tar", "hexdump"):
            wrapper = tools / applet
            wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(BUSYBOX) + " " + applet + ' "$@"\n')
            wrapper.chmod(0o755)
        command = '. ' + shlex.quote(str(FILES / "rc01.sh")) + '; get_image() { cat "$1"; };'
        command += ' fw_printenv() { [ "$FW_ENV_STRICT_CRC" = 1 ] || return 1; [ "$#" = 0 ] && echo machid=8050301; };'
        command += " rc01_check_image " + shlex.quote(str(image))
        return subprocess.run([BUSYBOX, "ash", "-c", command],
            env=self.env | {"PATH": str(tools) + os.pathsep + os.environ["PATH"]},
            capture_output=True, text=True)

    @unittest.skipUnless(BUSYBOX and DTC and FDTGET, "BusyBox, dtc and fdtget required for upgrade checks")
    def test_busybox_sysupgrade_members(self):
        for members, valid in TAR_CASES:
            with self.subTest(members=members):
                result = self.upgrade_image(members)
                self.assertEqual(result.returncode == 0, valid, result.stderr)
                if not valid:
                    self.assertIn("sysupgrade directory", result.stderr)

    @unittest.skipUnless(BUSYBOX and DTC and FDTGET, "BusyBox, dtc and fdtget required for upgrade checks")
    def test_busybox_fit_and_squashfs(self):
        for replace in (('default = "config@al02-c4"', 'default = "config@al02-c6"'),
                        ('"kernel-1"', '""'), ('"fdt-1"', '"missing"'), ("data = <1>;", "")):
            with self.subTest(replace=replace):
                self.assertNotEqual(self.upgrade_image(replace=replace).returncode, 0)
        for used in (95, 96, 4097, 2**32 + 96):
            with self.subTest(used=used):
                self.assertEqual(self.upgrade_image(used=used).returncode == 0, used == 96)


@cache
def environment_map_results(busybox):
    """Share the fixed shell matrix with the ucode parity test in this process only."""
    runtime = Runtime()
    runtime.setUp()
    try:
        runtime.layout()
        results = []
        for name, entry, expected in ENV_MAP_CASES:
            for comment in ("", " # verified map"):
                mapping = "# header\n\n" + entry + comment
                runtime.write("fw_env.config", mapping)
                result = runtime.preflight(shell=[busybox, "sh"] if busybox else None)
                results.append((name, comment, mapping, expected, result))
        return tuple(results)
    finally:
        runtime.doCleanups()


if __name__ == "__main__":
    unittest.main()
