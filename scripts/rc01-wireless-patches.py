"""Apply the mac80211 Build/Patch series for qualcommbe to unpacked backports."""
from pathlib import Path
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MAC80211 = ROOT / "package/kernel/mac80211"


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


source, log_path = map(Path, sys.argv[1:])
# The default work directory is inside the firmware checkout. Treat backports
# as a standalone tree so git apply does not filter paths by the outer prefix.
env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(source.resolve().parent))
count = 0
with log_path.open("w") as log:
    for patch in patches():
        print(patch.relative_to(ROOT), file=log, flush=True)
        result = subprocess.run(["git", "apply", "--verbose", "--whitespace=nowarn", patch],
                                cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            raise SystemExit(f"failed {patch}, see {log_path}")
        count += 1
print(f"{count} patches replayed fuzz=0: {source}")
