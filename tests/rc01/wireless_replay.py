"""Replay public backports maintenance patches."""
from pathlib import Path
import hashlib
import re
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
archive = Path(sys.argv[1])
work = Path(sys.argv[2]).resolve()
work.mkdir(exist_ok=False)
recipe = (root / "package/kernel/mac80211/Makefile").read_text()
pins = dict(re.findall(r"^(PKG_SOURCE_VERSION|PKG_HASH):=(\S+)$", recipe, re.M))
if hashlib.sha256(archive.read_bytes()).hexdigest() != pins["PKG_HASH"]:
    raise SystemExit("backports archive does not match mac80211 PKG_HASH")
subprocess.run(["tar", "--zstd", "-xf", archive, "-C", work], check=True)
source = work / ("backports-" + pins["PKG_SOURCE_VERSION"])
subprocess.run([sys.executable, "-B", root / "scripts/rc01-wireless-patches.py",
                source, work / "replay.log"], check=True)
