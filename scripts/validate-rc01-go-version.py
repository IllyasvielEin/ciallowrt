#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Match the built Go compiler to the Go recipes of the pinned packages feed."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RECIPES = Path("feeds/packages/lang/golang")


class GoVersionError(ValueError):
    pass


def field(recipe, name):
    values = re.findall(rf"^{re.escape(name)}[ \t]*:?=[ \t]*([^\n]*)$", recipe, re.M)
    if len(values) != 1:
        raise GoVersionError(f"missing or duplicate Go recipe field: {name}")
    return values[0].strip()


def recipe(root, name):
    path = root / RECIPES / name
    if path.is_symlink() or not path.is_file():
        raise GoVersionError(f"missing or unsafe Go recipe: {name}")
    return path.read_text()


def release(text):
    version = field(text, "GO_VERSION_MAJOR_MINOR") + "." + field(text, "GO_VERSION_PATCH")
    if not re.fullmatch(r"1\.[0-9]+\.[0-9]+", version):
        raise GoVersionError("invalid Go release")
    return version


def bootstrap_version(root):
    return release(recipe(root, "golang-bootstrap/Makefile"))


def versions(root):
    default = field(recipe(root, "golang-values.mk"), "GO_DEFAULT_VERSION")
    if not re.fullmatch(r"1\.[0-9]+", default):
        raise GoVersionError("invalid GO_DEFAULT_VERSION")
    compiler = recipe(root, f"golang{default}/Makefile")
    version = release(compiler)
    if (not version.startswith(default + ".") or field(compiler, "GO_VERSION_RC")
            or field(compiler, "GO_BOOTSTRAP_VERSION") != "bootstrap"):
        raise GoVersionError("Go compiler or bootstrap selection differs from the default chain")
    return {"version": version, "bootstrap": bootstrap_version(root)}


def check(root):
    version = versions(root)["version"]
    default = version.rsplit(".", 1)[0]
    binary = root / f"staging_dir/hostpkg/lib/go-{default}/bin/go"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise GoVersionError("the built Go compiler is missing or not executable")
    env = os.environ.copy()
    for name in ("GOROOT", "GOHOSTOS", "GOHOSTARCH", "GOOS", "GOARCH", "GOFLAGS", "GODEBUG"):
        env.pop(name, None)
    env.update(GOTOOLCHAIN="local", GOENV="off", GOWORK="off")

    def probe(*arguments):
        result = subprocess.run([str(binary), *arguments], cwd=root, env=env,
                                text=True, capture_output=True, check=True, timeout=30)
        return result.stdout.strip()

    actual = probe("version")
    if actual != f"go version go{version} linux/amd64":
        raise GoVersionError("built Go compiler version/platform does not match the pinned Go recipe")
    identity = probe("env", "GOROOT", "GOHOSTOS", "GOHOSTARCH").splitlines()
    if (len(identity) != 3 or identity[1:] != ["linux", "amd64"]
            or not Path(identity[0]).is_absolute()
            or Path(identity[0]).resolve() != binary.parent.parent.resolve()):
        raise GoVersionError("built Go compiler root or host platform differs from its installation")
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        print(check(root))
    except (GoVersionError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"RC01 Go compiler acceptance failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
