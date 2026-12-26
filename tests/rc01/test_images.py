"""Boot/flash regression fixtures; no router access or firmware flashing."""
import io
import tarfile
import gzip
import hashlib
import importlib.util
import mmap
from pathlib import Path
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("rc01_images", ROOT / "scripts/verify-rc01-images.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)
DTC = shutil.which("dtc")

DTB_SOURCE = '''/dts-v1/;
/ {
    #address-cells = <1>; #size-cells = <0>;
    compatible = "xiaomi,be10000", "qcom,ipq9574";
    reserved-memory {
        #address-cells = <2>; #size-cells = <2>; ranges;
        tzapp@49b00000 { reg = <0 0x49b00000 0 0x600000>; no-map; };
        bootloader@4a100000 { reg = <0 0x4a100000 0 0x400000>; no-map; };
        secure@48000000 { reg = <0 0x48000000 0 0x100000>; no-map; };
        ramoops@90000000 { compatible = "ramoops"; reg = <0 0x90000000 0 0x100000>; no-map; };
    };
    controller: fan-controller@2f {
        compatible = "microchip,emc2301", "microchip,emc2305";
        reg = <0x2f>;
        #address-cells = <1>; #size-cells = <0>; #pwm-cells = <3>;
        fan: fan@0 { reg = <0>; pwms = <&controller 26000 0 1>; #cooling-cells = <2>; };
    };
    ppe {
        compatible = "qcom,ipq9574-ppe";
        ethernet-dma {
            interrupt-names = "rxdesc_1", "rxdesc_2", "rxdesc_3",
                              "rxfill_1", "rxfill_2", "rxfill_3",
                              "txcmpl_1", "txcmpl_2", "txcmpl_3";
            interrupts = <0 332 4>, <0 333 4>, <0 334 4>,
                         <0 356 4>, <0 357 4>, <0 358 4>,
                         <0 364 4>, <0 365 4>, <0 366 4>;
        };
    };
    thermal-zones {
        nss-top-thermal {
            polling-delay = <1000>;
            trips {
                nss-top-critical { temperature = <125000>; type = "critical"; };
                base: fan-base { temperature = <0>; hysteresis = <0>; type = "active"; };
                warm: fan-warm { temperature = <50000>; hysteresis = <3000>; type = "active"; };
                hot: fan-hot { temperature = <60000>; hysteresis = <3000>; type = "active"; };
                full: fan-full { temperature = <70000>; hysteresis = <3000>; type = "active"; };
            };
            cooling-maps {
                fan-base { trip = <&base>; cooling-device = <&fan 3 3>; };
                fan-warm { trip = <&warm>; cooling-device = <&fan 5 5>; };
                fan-hot { trip = <&hot>; cooling-device = <&fan 7 7>; };
                fan-full { trip = <&full>; cooling-device = <&fan 10 10>; };
            };
        };
    };
};
'''


def write_squashfs_header(blob):
    blob[:4] = b"hsqs"
    struct.pack_into("<Q", blob, 40, len(blob))


def rootfs(size=4096):
    blob = bytearray(size)
    write_squashfs_header(blob)
    return bytes(blob)


DIR = "sysupgrade-xiaomi_be10000/"
KERNEL, ROOTFS, CONTROL = (DIR + name for name in ("kernel", "root", "CONTROL"))
MEMBERS = (DIR, KERNEL, ROOTFS)
TAR_CASES = [
    (MEMBERS, True), (MEMBERS + (CONTROL,), True),
    ((KERNEL, ROOTFS), False), ((DIR, ROOTFS), False), ((DIR, KERNEL), False),
    (("sysupgrade-other/", KERNEL, ROOTFS), False),
    ((DIR, KERNEL, "sysupgrade-other/root"), False),
    ((DIR, "sysupgrade-/kernel", ROOTFS), False),
    ((DIR, DIR + "nested/kernel", ROOTFS), False),
    *((MEMBERS + (extra,), False) for extra in
      (DIR, KERNEL, ROOTFS, "sysupgrade-other/", DIR + "nested/", DIR + "other")),
    (MEMBERS + (CONTROL, CONTROL), False),
]


def write_upgrade(path, members, kernel, root):
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in members:
            member = tarfile.TarInfo(name)
            if name.endswith("/"):
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            else:
                data = {"kernel": kernel, "root": root}.get(name.split("/")[-1], b"control")
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))


class Sysupgrade(unittest.TestCase):
    def test_oversized_image_is_rejected(self):
        # The budget check reads only the header and length. Leave the payload pages untouched.
        with mmap.mmap(-1, 200 * 1024 * 1024) as root:
            write_squashfs_header(root)
            with self.assertRaisesRegex(images.VerificationError, "32 MiB"):
                images.image_budget(b"x" * 1000000, root)

    def test_members(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "upgrade.tar"
            for members, valid in TAR_CASES:
                with self.subTest(members=members):
                    write_upgrade(path, members, b"fit", rootfs())
                    if valid:
                        self.assertEqual(images.read_sysupgrade(path), (b"fit", rootfs()))
                    else:
                        with self.assertRaises(images.VerificationError):
                            images.read_sysupgrade(path)


class KernelImage(unittest.TestCase):
    def test_bounded_header_reader_checks_length_and_gzip_trailer(self):
        data = b"K" * 64 + bytes(1024 * 1024)
        compressed = gzip.compress(data)
        with mock.patch.object(images, "MAX_KERNEL_BYTES", len(data)):
            self.assertEqual(images.kernel_header(compressed), (data[:64], len(data)))
            for invalid in (gzip.compress(data[:63]), compressed + gzip.compress(b"x")):
                with self.assertRaisesRegex(images.VerificationError, "decompressed kernel size"):
                    images.kernel_header(invalid)
            with self.assertRaises(gzip.BadGzipFile):
                images.kernel_header(compressed[:-8] + bytes(8))
            with self.assertRaises(EOFError):
                images.kernel_header(compressed[:-1])


class Ramoops(unittest.TestCase):
    def setUp(self):
        self.tree = object.__new__(images.Fdt)
        self.tree.reservations = []
        self.node = "/reserved-memory/ramoops@90000000"
        self.tree.nodes = {
            "/reserved-memory": {"#address-cells": struct.pack(">I", 2), "#size-cells": struct.pack(">I", 2)},
            self.node: {"reg": struct.pack(">4I", 0, 0x90000000, 0, 0x100000),
                        "compatible": b"ramoops\0", "no-map": b""},
        }

    def test_missing_reservation(self):
        del self.tree.nodes[self.node]
        with self.assertRaisesRegex(images.VerificationError, "ramoops reservation"):
            images.verify_kernel_memory(self.tree, 0x41000000, 1)

    def test_overlap_with_other_reservations(self):
        other = "/reserved-memory/other@8ff80000"
        self.tree.nodes[other] = {"reg": struct.pack(">4I", 0, 0x8ff80000, 0, 0x100000)}
        with self.assertRaisesRegex(images.VerificationError, "ramoops overlaps.*other"):
            images.verify_kernel_memory(self.tree, 0x41000000, 1)
        del self.tree.nodes[other]
        self.tree.reservations.append((0x90080000, 0x1000))
        with self.assertRaisesRegex(images.VerificationError, "ramoops overlaps.*FDT reserve map"):
            images.verify_kernel_memory(self.tree, 0x41000000, 1)

    def test_kernel_footprint(self):
        images.verify_kernel_memory(self.tree, 0x8fe00000, 0x200000)
        with self.assertRaisesRegex(images.VerificationError, "kernel footprint overlaps.*ramoops"):
            images.verify_kernel_memory(self.tree, 0x8fe00000, 0x200001)


@unittest.skipUnless(DTC, "dtc is required for FIT fixtures")
class Images(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rc01-test-")
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)

    def compile(self, source, name):
        dts, dtb = self.work / (name + ".dts"), self.work / (name + ".dtb")
        dts.write_text(source)
        subprocess.run([DTC, "-I", "dts", "-O", "dtb", "-o", str(dtb), str(dts)],
                       check=True, capture_output=True)
        return dtb

    def fit(self, *, alias=True, load="0x41000000", board="xiaomi,be10000", extra=""):
        dtb = self.compile(DTB_SOURCE.replace("xiaomi,be10000", board), "board")
        kernel = bytearray(4096)
        kernel[56:60] = b"ARM\x64"
        struct.pack_into("<QQ", kernel, 8, 0, 0x200000)
        compressed = self.work / "Image.gz"
        compressed.write_bytes(gzip.compress(bytes(kernel), mtime=0))
        its = self.work / "image.its"
        cmd = ["sh", str(ROOT / "scripts/mkits.sh"), "-A", "arm64", "-C", "gzip",
               "-a", load, "-e", load, "-v", "6.18.60", "-k", str(compressed),
               "-d", str(dtb), "-D", "xiaomi_be10000", "-c", "config@al02-c4", "-o", str(its)]
        if alias:
            cmd += ["-b", "config@al02-c6"]
        subprocess.run(cmd, check=True, capture_output=True)
        source = its.read_text()
        # mkimage fills these values in production. Fixtures use independently
        # computed hashes so malformed FITs can also be constructed deliberately.
        for name, payload in (("kernel-1", compressed.read_bytes()), ("fdt-1", dtb.read_bytes())):
            for suffix, value in (("1", struct.pack(">I", zlib.crc32(payload))),
                                  ("2", hashlib.sha1(payload).digest())):
                source += f'\n&{{/images/{name}/hash-{suffix}}} {{ value = [{value.hex(" ")}]; }};\n'
        return self.compile(source + extra, "fit").read_bytes()

    def test_aliases_boot_same_payload(self):
        result, tree = images.verify_fit(self.fit())
        self.assertIn("xiaomi,be10000", tree.strings("/", "compatible"))
        self.assertEqual(result["fit_configs"], list(images.CONFIGS))

    def test_fan_pwm_modes_references_and_cells_are_validated(self):
        valid = "pwms = <&controller 26000 0 1>;"
        variants = {
            "missing": "",
            "open-drain": "pwms = <&controller 26000 0 0>;",
            "inverted": "pwms = <&controller 26000 1 1>;",
            "wrong-frequency-argument": "pwms = <&controller 19530 0 1>;",
            "wrong-controller": "pwms = <0x12345 26000 0 1>;",
            "too-few-cells": "pwms = <&controller 26000 0>;",
            "too-many-cells": "pwms = <&controller 26000 0 1 1>;",
        }
        for label, value in variants.items():
            with self.subTest(label=label):
                blob = self.compile(DTB_SOURCE.replace(valid, value), label).read_bytes()
                with self.assertRaises(images.VerificationError):
                    images.verify_thermal_dtb(images.Fdt(blob))

    def test_fan_controller_and_bus_must_be_available(self):
        variants = [
            DTB_SOURCE.replace("controller: fan-controller@2f {",
                               'controller: fan-controller@2f { status = "disabled";'),
            DTB_SOURCE.replace("controller: fan-controller@2f {",
                               'i2c { status = "disabled"; controller: fan-controller@2f {')
                      .replace("    thermal-zones {", "    };\n    thermal-zones {"),
            DTB_SOURCE.replace('"microchip,emc2301", "microchip,emc2305"',
                               '"microchip,emc2301"'),
            DTB_SOURCE.replace("#pwm-cells = <3>", "#pwm-cells = <2>"),
            DTB_SOURCE.replace("fan: fan@0 { reg = <0>", "fan: fan@0 { reg = <1>"),
            DTB_SOURCE.replace("#cooling-cells = <2>", "#cooling-cells = <1>"),
        ]
        for index, source in enumerate(variants):
            with self.subTest(index=index):
                blob = self.compile(source, f"fan-device-{index}").read_bytes()
                with self.assertRaises(images.VerificationError):
                    images.verify_thermal_dtb(images.Fdt(blob))

    def test_three_ds_rings_have_matching_irqs(self):
        blob = self.compile(DTB_SOURCE, "ppe-valid").read_bytes()
        images.verify_ppe_dtb(images.Fdt(blob))
        result, _ = images.verify_fit(self.fit())
        self.assertEqual(result["ppe_ds_irq_rings"], 3)

    def test_missing_invalid_or_disabled_ds_irq_resources_are_rejected(self):
        variants = {
            "wrong-soc": DTB_SOURCE.replace("qcom,ipq9574-ppe", "qcom,ipq5332-ppe"),
            "missing-ring-three": DTB_SOURCE.replace('"rxdesc_3"', '"not-rxdesc_3"'),
            "duplicate-name": DTB_SOURCE.replace('"rxdesc_3"', '"rxdesc_2"'),
            "wrong-third-ring-irq": DTB_SOURCE.replace("<0 334 4>", "<0 335 4>"),
            "wrong-trigger": DTB_SOURCE.replace("<0 366 4>", "<0 366 1>"),
            "missing-third-ring-cells": DTB_SOURCE.replace(", <0 358 4>", ""),
            "disabled-edma": DTB_SOURCE.replace("ethernet-dma {", 'ethernet-dma { status = "disabled";'),
            "disabled-ppe": DTB_SOURCE.replace("    ppe {", '    ppe { status = "disabled";'),
        }
        for name, source in variants.items():
            with self.subTest(name=name):
                blob = self.compile(source, name).read_bytes()
                with self.assertRaises(images.VerificationError):
                    images.verify_ppe_dtb(images.Fdt(blob))

    def test_c4_only_is_rejected(self):
        with self.assertRaisesRegex(images.VerificationError, "config@al02-c6"):
            images.verify_fit(self.fit(alias=False))

    def test_alias_cannot_select_another_dtb(self):
        blob = self.fit(extra='\n&{/configurations/config@al02-c4} { fdt = "another-board"; };\n')
        with self.assertRaisesRegex(images.VerificationError, "different payloads"):
            images.verify_fit(blob)

    def test_wrong_board_is_rejected(self):
        with self.assertRaisesRegex(images.VerificationError, "not RC01"):
            images.verify_fit(self.fit(board="xiaomi,be10000-pro"))

    def test_wrong_arm64_alignment_is_rejected(self):
        with self.assertRaisesRegex(images.VerificationError, "alignment"):
            images.verify_fit(self.fit(load="0x41080000"))

    def test_kernel_avoids_each_actual_reserved_region(self):
        for load in ("0x48000000", "0x49a00000", "0x4a000000", "0x90000000"):
            with self.subTest(load=load), self.assertRaisesRegex(images.VerificationError, "reserved memory"):
                images.verify_fit(self.fit(load=load))
        images.verify_fit(self.fit(load="0x47e00000"))  # Adjacent boundary is valid.

    def test_fdt_reserve_map_also_blocks_kernel_overlap(self):
        source = DTB_SOURCE.replace('/dts-v1/;', '/dts-v1/; /memreserve/ 0x42000000 0x200000;')
        tree = images.Fdt(self.compile(source, "reserve-map").read_bytes())
        with self.assertRaisesRegex(images.VerificationError, "FDT reserve map"):
            images.verify_kernel_memory(tree, 0x42000000, 1)
        images.verify_kernel_memory(tree, 0x42200000, 1)

    def test_default_must_select_c4(self):
        with self.assertRaisesRegex(images.VerificationError, "default must be C4"):
            images.verify_fit(self.fit(extra='&{/configurations} { default = "config@al02-c6"; };'))

    def test_hash_corruption_is_rejected(self):
        blob = self.fit()
        digest = images.Fdt(blob).prop("/images/kernel-1/hash-2", "value")
        pos = blob.index(digest)
        damaged = blob[:pos] + bytes([blob[pos] ^ 1]) + blob[pos + 1:]
        with self.assertRaisesRegex(images.VerificationError, "hash mismatch"):
            images.verify_fit(damaged)

    def test_small_image_keeps_writable_budget(self):
        result = images.image_budget(self.fit(), rootfs())
        self.assertGreaterEqual(result["minimum_estimated_data_leb_bytes"], images.MIN_DATA_BYTES)

    def test_duplicate_alias_is_rejected_by_generator(self):
        result = subprocess.run(["sh", str(ROOT / "scripts/mkits.sh"), "-A", "arm64", "-C", "gzip",
                                 "-a", "0x41000000", "-e", "0x41000000", "-v", "test", "-k", "/dev/null",
                                 "-c", "config@al02-c4", "-b", "config@al02-c4", "-o", str(self.work / "bad.its")],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate", result.stderr)

    def factory(self, kernel, root):
        table = bytearray(b"\xff" * images.LEB)
        for number, name in enumerate((b"kernel", b"rootfs", b"rootfs_data")):
            record = bytearray(172)
            struct.pack_into(">III", record, 0, 1, 1, 0)
            record[12] = 1
            struct.pack_into(">H", record, 14, len(name))
            record[16:16 + len(name)] = name
            record[144] = int(number == 2)
            struct.pack_into(">I", record, 168, images.ubi_crc(record[:168]))
            table[number * 172:(number + 1) * 172] = record

        def block(vol_id, number, payload):
            out = bytearray(b"\xff" * images.PEB)
            ec = bytearray(64); ec[:4] = b"UBI#"; ec[4] = 1
            struct.pack_into(">II", ec, 16, 2048, 4096)
            struct.pack_into(">I", ec, 60, images.ubi_crc(ec[:60]))
            vid = bytearray(64); vid[:4] = b"UBI!"; vid[4] = 1; vid[5] = 1
            struct.pack_into(">II", vid, 8, vol_id, number)
            struct.pack_into(">I", vid, 60, images.ubi_crc(vid[:60]))
            out[:64] = ec; out[2048:2112] = vid; out[4096:4096 + len(payload)] = payload
            return bytes(out)

        payload = block(0x7FFFEFFF, 0, table) + block(0x7FFFEFFF, 1, table)
        payload += block(0, 0, kernel)
        for offset in range(0, len(root), images.LEB):
            payload += block(1, offset // images.LEB, root[offset:offset + images.LEB])
        path = self.work / "factory.ubi"; path.write_bytes(payload)
        return path

    def test_factory_and_sysupgrade_match(self):
        kernel, root = self.fit(), rootfs()
        result = images.verify_factory(self.factory(kernel, root), kernel, root)
        self.assertEqual(result["ubi_volume_ids"]["rootfs"], 1)

    def test_factory_crc_failure_is_rejected(self):
        kernel, root = self.fit(), rootfs()
        path = self.factory(kernel, root)
        blob = bytearray(path.read_bytes()); blob[10] ^= 1; path.write_bytes(blob)
        with self.assertRaisesRegex(images.VerificationError, "EC CRC"):
            images.verify_factory(path, kernel, root)

    def test_factory_payload_mismatch_is_rejected(self):
        kernel, root = self.fit(), rootfs()
        path = self.factory(kernel, root)
        with self.assertRaisesRegex(images.VerificationError, "payload mismatch"):
            images.verify_factory(path, kernel, root[:-1] + b"x")

    def test_factory_uses_logical_order_and_requires_the_whole_payload(self):
        kernel = self.fit()
        root = rootfs(images.LEB + 1024)[:-1] + b"x"
        path = self.factory(kernel, root)
        blob, size = path.read_bytes(), images.PEB
        head, first, last = blob[:-2 * size], blob[-2 * size:-size], blob[-size:]
        path.write_bytes(head + last + first)
        images.verify_factory(path, kernel, root)
        for name, blocks in (("missing first", last), ("missing last", first),
                             ("duplicate", first + last + first), ("partial", first + last[:-1]),
                             ("bad padding", first + last[:-1] + b"x")):
            with self.subTest(name=name), self.assertRaises(images.VerificationError):
                path.write_bytes(head + blocks)
                images.verify_factory(path, kernel, root)

    def test_sysupgrade_zero_padding_is_distinct_from_ubi_erased_padding(self):
        kernel, root = self.fit(), rootfs(4097)
        path = self.factory(kernel, root)
        padded = root + b"\0" * 1023
        images.verify_factory(path, kernel, padded)
        with self.assertRaisesRegex(images.VerificationError, "rootfs padding"):
            images.verify_factory(path, kernel, padded[:-1] + b"x")
        # Never strip meaningful trailing zeroes from the filesystem itself.
        damaged = bytearray(path.read_bytes())
        damaged[3 * images.PEB + 4096 + len(root) - 1] = 1
        path.write_bytes(damaged)
        with self.assertRaisesRegex(images.VerificationError, "payload mismatch"):
            images.verify_factory(path, kernel, padded)

    @unittest.skipUnless(shutil.which("ubinize"), "ubinize is required for real packaging regression")
    def test_real_ubinize_and_sysupgrade_scripts_match_for_unaligned_rootfs(self):
        kernel = self.fit()
        kernel_path = self.work / "kernel"
        kernel_path.write_bytes(kernel)
        env = os.environ | {"TOPDIR": str(ROOT), "SOURCE_DATE_EPOCH": "1793618500"}
        for size in [4097, images.LEB + 1]:
            root = rootfs(size)
            root_path = self.work / "root"
            root_path.write_bytes(root)
            factory = self.work / "real-factory.ubi"
            upgrade = self.work / "real-sysupgrade.bin"
            for command in [
                ["sh", str(ROOT / "scripts/ubinize-image.sh"), "--kernel", str(kernel_path),
                 "--rootfs", str(root_path), str(factory), "-p", "128KiB", "-m", "2048"],
                ["sh", str(ROOT / "scripts/sysupgrade-tar.sh"), "--board", "xiaomi_be10000",
                 "--kernel", str(kernel_path), "--rootfs", str(root_path), str(upgrade)],
            ]:
                subprocess.run(command, env=env, check=True, capture_output=True)
            actual_kernel, actual_root = images.read_sysupgrade(upgrade)
            self.assertEqual(actual_root, root + b"\0" * ((-size) % 1024))
            images.verify_factory(factory, actual_kernel, actual_root)


if __name__ == "__main__":
    unittest.main()
