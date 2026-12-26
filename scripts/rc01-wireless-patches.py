"""Optionally unpack backports, then replay the qualcommbe mac80211 Build/Patch series."""
from pathlib import Path
import argparse
import os
import re
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAC80211 = ROOT / "package/kernel/mac80211"


def extract(archive, source):
    def backports_member(member, destination):
        # The release contains only directories and regular files under one root.
        parts = Path(member.name).parts
        if (parts[:1] != (source.name,) or ".." in parts or
                not (member.isdir() or member.isfile())):
            raise tarfile.FilterError(f"unsafe backports member: {member.name!r}")
        return tarfile.data_filter(member, destination)

    with tempfile.TemporaryDirectory(dir=source.parent) as staging:
        mode = "r:zst"
        if shutil.which("zstd"):
            raw = Path(staging) / "backports.tar"
            with archive.open("rb") as compressed, raw.open("wb") as output:
                subprocess.run(["zstd", "-dc"], stdin=compressed, stdout=output, check=True)
            archive, mode = raw, "r:"
        with tarfile.open(archive, mode) as tar:
            tar.extractall(staging, filter=backports_member)
            # tarfile also stops on a bad header after a valid member. Require
            # the two zero end blocks and read through the Zstandard checksum.
            tar.fileobj.seek(tar.offset)
            padding = 0
            while block := tar.fileobj.read(65536):
                if block.strip(b"\0"):
                    raise tarfile.ReadError("invalid backports tar trailer")
                padding += len(block)
            if padding < 2 * tarfile.BLOCKSIZE or padding % tarfile.BLOCKSIZE:
                raise tarfile.ReadError("truncated backports tar trailer")
        (Path(staging) / source.name).rename(source)


def patches():
    recipe = (MAC80211 / "Makefile").read_text()
    body = recipe.split("define Build/Patch\n", 1)[1].split("\nendef", 1)[0]
    for line in body.splitlines():
        if "$(call PatchDir," not in line or "$(CONFIG_TARGET_qualcommax)" in line:
            continue
        group = re.match(r"\s*\$\(call PatchDir,\$\(PKG_BUILD_DIR\),\$\(PATCH_DIR\)/([\w.-]+),", line)
        if not group:
            raise SystemExit(f"unsupported mac80211 PatchDir: {line.strip()}")
        directory = MAC80211 / "patches" / group[1]
        series = directory / "series"
        if series.is_file() and series.stat().st_size:
            for entry in series.read_text().splitlines():
                name = entry.split("#", 1)[0].strip()
                if name:
                    yield directory / name
        else:
            yield from sorted(directory.glob("*.patch"))


def apply(source, batch, log):
    # Prevent git apply from filtering paths by the outer firmware checkout.
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(source.resolve().parent))
    for patch in batch:
        print(patch.relative_to(ROOT), file=log)
    log.flush()
    result = subprocess.run(["git", "apply", "--verbose", "--whitespace=nowarn", *batch],
                            cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT)
    return result.returncode == 0


def replay_individually(source, series, log):
    for patch in series:
        if not apply(source, [patch], log):
            raise SystemExit(f"failed {patch}, see {log.name}")


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--archive", type=Path, help="SHA-256 verified backports .tar.zst")
parser.add_argument("source", type=Path)
parser.add_argument("log_path", type=Path)
args = parser.parse_args()
source, log_path = args.source, args.log_path
if args.archive:
    extract(args.archive, source)

series = list(patches())
with log_path.open("w") as log:
    if not args.archive:
        replay_individually(source, series, log)
    elif series and not apply(source, series, log):
        # A failed batch may have applied a prefix. Diagnose on a fresh copy
        # without retrying against the partially patched tree.
        with tempfile.TemporaryDirectory(dir=source.parent) as work:
            clean = Path(work) / source.name
            extract(args.archive, clean)
            replay_individually(clean, series, log)
        raise SystemExit(f"batch replay failed, see {log_path}")
print(f"{len(series)} patches replayed fuzz=0: {source}")
