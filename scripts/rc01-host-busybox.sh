#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Configure and build the already verified and patched test-host source.
set -eu
TREE=$(cd "$(dirname "$0")/.." && pwd)
src=$1

# Target applet/ash defaults from the package's Config-defaults.in
# (IPV6 on, TARGET_bcm53xx/SMALL_FLASH/LOW_MEMORY_FOOTPRINT off),
# as Build/Configure would see them for RC01.
awk '/^config BUSYBOX_DEFAULT_/ { sym = substr($2, 17); seen = 0; next }
     /^[ \t]+default .* if SMALL_FLASH \|\| LOW_MEMORY_FOOTPRINT$/ { next }
     /^[ \t]+default / && !seen { seen = 1; sub(/^[ \t]+default /, "")
       if ($0 ~ / if TARGET_bcm53xx$/) v = "n"; else { sub(/ if IPV6$/, ""); v = $0 }
       if (v == "n") print "# CONFIG_" sym " is not set"; else print "CONFIG_" sym "=" v }' \
  "$TREE/package/utils/busybox/Config-defaults.in" |
  # Test-host deviation: without this, applets such as timeout exec their
  # own ip/ping instead of the PATH stubs (real host routing/ICMP).
  sed 's/^CONFIG_FEATURE_PREFER_APPLETS=y$/# CONFIG_FEATURE_PREFER_APPLETS is not set/' \
  > "$src/.config"
yes n | make -s -C "$src" oldconfig >/dev/null
make -s -C "$src" -j"$(nproc)" >/dev/null
