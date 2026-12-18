#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Select and verify RC01's source or external Go bootstrap."""

import argparse
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
bootstrap_version = runpy.run_path(str(ROOT / "scripts/validate-rc01-go-version.py"))["bootstrap_version"]
BUILD_SYMBOL = "CONFIG_GOLANG_BUILD_BOOTSTRAP"
ROOT_SYMBOL = "CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT"


class BootstrapError(ValueError):
    pass


def safe_path(value):
    """Reject shell/Make/Kconfig metacharacters, aliases and relative paths."""
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", value):
        raise BootstrapError("bootstrap path must be an absolute safe path")
    path = Path(value)
    if path == Path("/") or str(path.resolve()) != value:
        raise BootstrapError("bootstrap path must be canonical and contain no symlinks")
    return path


def check_structure(root):
    for name in ("bin", "pkg", "src"):
        directory = root / name
        if not directory.is_dir() or not directory.resolve().is_relative_to(root):
            raise BootstrapError(f"missing or unsafe bootstrap directory: {name}")
    executable = root / "bin/go"
    if (not executable.is_file() or not os.access(executable, os.X_OK)
            or not executable.resolve().is_relative_to(root)):
        raise BootstrapError("bootstrap bin/go must be an executable within its root")
    return executable


def check(value):
    root = safe_path(str(value))
    executable = check_structure(root)
    env = os.environ.copy()
    # Probe the binary's actual identity and root, without inherited overrides.
    for name in ("GOROOT", "GOHOSTOS", "GOHOSTARCH", "GOOS", "GOARCH", "GOFLAGS", "GODEBUG"):
        env.pop(name, None)
    env.update(GOTOOLCHAIN="local", GOENV="off", GOWORK="off")

    def probe(*arguments):
        result = subprocess.run([str(executable), *arguments], env=env, cwd=root,
                                capture_output=True, text=True, check=True, timeout=30)
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        return result.stdout.strip()

    expected = f"go version go{bootstrap_version(ROOT)} linux/amd64"
    if probe("version") != expected:
        raise BootstrapError(f"bootstrap must report exactly: {expected}")
    identity = probe("env", "GOROOT", "GOHOSTOS", "GOHOSTARCH").splitlines()
    if (len(identity) != 3 or identity[1:] != ["linux", "amd64"]
            or not Path(identity[0]).is_absolute()
            or Path(identity[0]).resolve() != root):
        raise BootstrapError("bootstrap GOROOT or host platform does not match its installation")
    return root


def selected_lines(root):
    return {
        BUILD_SYMBOL: f"# {BUILD_SYMBOL} is not set" if root else f"{BUILD_SYMBOL}=y",
        ROOT_SYMBOL: f'{ROOT_SYMBOL}="{root}"',
    }


def is_symbol(line, symbol):
    return line.startswith(symbol + "=") or line.startswith("# " + symbol + " is not set")


def configure(config, requested_root):
    root = str(check(requested_root)) if requested_root else ""
    path = Path(config)
    lines = path.read_text().splitlines()
    selection = selected_lines(root)
    retained = [line for line in lines if not any(is_symbol(line, symbol) for symbol in selection)]
    path.write_text("\n".join(retained + list(selection.values())) + "\n")


def validate_config(config, requested_root):
    root = str(safe_path(requested_root)) if requested_root else ""
    lines = Path(config).read_text().splitlines()
    for symbol, expected in selected_lines(root).items():
        if [line for line in lines if is_symbol(line, symbol)] != [expected]:
            raise BootstrapError(f"normalized bootstrap selection does not match the request: {symbol}")
    if root:
        check(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version")
    commands.add_parser("check").add_argument("root")
    for name in ("configure", "validate-config"):
        commands.add_parser(name).add_argument("config")
    arguments = parser.parse_args()
    try:
        if arguments.command == "version":
            print(bootstrap_version(ROOT))
        elif arguments.command == "check":
            print(check(arguments.root))
        else:
            action = configure if arguments.command == "configure" else validate_config
            action(arguments.config, os.environ.get("RC01_GO_BOOTSTRAP_ROOT", ""))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"RC01 Go bootstrap: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
