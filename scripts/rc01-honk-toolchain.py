#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Emit Actions outputs from the verified honk archive without sourcing pins.env."""
import hashlib
from pathlib import Path
import re
import sys
import tarfile
import tomllib


def pins(archive, tag, expected):
    with Path(archive).open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != expected:
            raise ValueError("honk archive SHA-256 mismatch")
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r:gz") as tar:
            def read(path):
                member = tar.getmember(f"honk-{tag.removeprefix('v')}/{path}")
                if not member.isfile():
                    raise ValueError(f"expected regular file: {path}")
                return tar.extractfile(member).read().decode()

            stable = tomllib.loads(read("rust-toolchain.toml"))["toolchain"]["channel"]
            nightly = tomllib.loads(read("crates/honk-ebpf/rust-toolchain.toml"))["toolchain"]["channel"]
            env = read(".github/ci/pins.env")

    def linker(field):
        values = re.findall(rf"^BPF_LINKER_{field}=(.*)$", env, re.M)
        if len(values) != 1:
            raise ValueError(f"missing or duplicate BPF_LINKER_{field}")
        return values[0]

    version, sha = linker("VERSION"), linker("SHA256")
    release = r"[0-9]+\.[0-9]+\.[0-9]+"
    if not (re.fullmatch(release, stable) and re.fullmatch(r"nightly-[0-9]{4}-[0-9]{2}-[0-9]{2}", nightly)
            and re.fullmatch(release, version) and re.fullmatch("[0-9a-f]{64}", sha)):
        raise ValueError("invalid honk toolchain pin")
    return {"archive_sha256": digest, "stable": stable, "nightly": nightly,
            "linker_version": version, "linker_sha256": sha}


if __name__ == "__main__":
    for key, value in pins(*sys.argv[1:]).items():
        print(f"{key}={value}")
