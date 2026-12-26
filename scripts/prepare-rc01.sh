#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu
umask 022

cd "$(dirname "$0")/.."
root="$PWD"
python3 -B scripts/rc01-layout.py --check-generated

# honk (daeuniverse eBPF proxy, runtime unverified) is always built; the old
# switch is rejected rather than silently ignored.
[ -z "${RC01_WITH_HONK+x}" ] || { echo 'RC01_WITH_HONK was removed; honk is always built' >&2; exit 1; }

# Feeds are pinned to full commit IDs in config/rc01/feeds.conf; nothing is
# resolved to a newer revision at build time.
case "$#:${1-}" in
	0:|1:--feeds-only)
		cp config/rc01/feeds.conf feeds.conf
		./scripts/feeds update -a -n
		;;
	1:--skip-feeds) cmp config/rc01/feeds.conf feeds.conf ;;
	*) echo "Usage: $0 [--feeds-only|--skip-feeds]" >&2; exit 2 ;;
esac

# Controlled patches, one "<feed>:<patch>" per line. Each one must apply
# cleanly to the pinned checkout of its feed; any mismatch stops the build.
# New controlled patches are added here.
rc01_patches='packages:config/rc01/patches/golang/100-rc01-local-toolchain.patch
packages:config/rc01/patches/packages/100-tailscale-1.104.6.patch
nikki:config/rc01/patches/packages/110-mihomo-1.19.35.patch
nikki:config/rc01/patches/packages/120-nikki-init-credentials.patch
nikki:config/rc01/patches/packages/130-nikki-block-direct-proxy.patch
daeuniverse:config/rc01/patches/honk/100-rc01-honk-source.patch'

# Check all feed HEADs in both stages, including before setup-go reads its input.
while read -r kind feed source || [ -n "${kind-}${feed-}${source-}" ]; do
	[ "$kind" = src-git ] && printf '%s\n' "$source" | grep -Eq '\^[0-9a-f]{40}$' &&
		[ "$(git -C "feeds/$feed" rev-parse HEAD)" = "${source##*^}" ] || {
		echo "Feed $feed is not at its pinned commit" >&2; exit 1
	}
done < config/rc01/feeds.conf
[ "${1-}" != --feeds-only ] || exit 0

for entry in $rc01_patches; do
	feed="${entry%%:*}"
	patch="$root/${entry#*:}"
	if git -C "feeds/$feed" apply --reverse --check "$patch" 2>/dev/null; then
		echo "Already applied to $feed: ${entry#*:}"
		continue
	fi
	git -C "feeds/$feed" apply --check "$patch"
	git -C "feeds/$feed" apply "$patch"
	echo "Applied to $feed: ${entry#*:}"
done

./scripts/feeds update -i
./scripts/feeds uninstall -a
# Install the selected roots and their dependencies, rather than indexing
# every unrelated UI/audio package into this device's Kconfig namespace.
./scripts/feeds install mihomo-meta
./scripts/feeds install luci luci-ssl luci-i18n-base-zh-cn htop zram-swap \
	luci-app-nikki luci-i18n-nikki-zh-cn \
	luci-proto-wireguard luci-app-tailscale-community luci-i18n-tailscale-community-zh-cn \
	luci-app-cpufreq luci-i18n-cpufreq-zh-cn conntrack iperf3 pciutils usbutils

# Only honk and its LuCI page; the feed's dae, luci-app-dae, vmlinux-btf and
# vmlinux-btf-builtin stay uninstalled (honk's recipe no longer depends on
# vmlinux-btf, see the controlled patch).
./scripts/feeds install -p daeuniverse honk luci-app-honk luci-lib-daeuniverse \
	luci-i18n-daeuniverse-zh-cn

# Nikki's stable and alpha providers have symmetric CONFLICTS. Keeping both
# installed in the build package index creates a Kconfig dependency cycle.
./scripts/feeds uninstall mihomo-alpha

mkdir -p files
cp -a config/rc01/files/. files/
chmod 755 files/etc/uci-defaults/89-rc01-bypass
# Local builds default to source unless an external GOROOT was supplied.
mode="${RC01_GO_BOOTSTRAP_MODE:-${RC01_GO_BOOTSTRAP_ROOT:+external}}"
case "${mode:-source}" in
	external)
		bootstrap='# CONFIG_GOLANG_BUILD_BOOTSTRAP is not set'
		goroot="${RC01_GO_BOOTSTRAP_ROOT:?external bootstrap requires a Go root}"
		;;
	source)
		bootstrap='CONFIG_GOLANG_BUILD_BOOTSTRAP=y'
		goroot=''
		;;
	*) echo "Invalid Go bootstrap mode: $mode" >&2; exit 1 ;;
esac
sed -E '/^(# )?CONFIG_GOLANG_(BUILD_BOOTSTRAP|EXTERNAL_BOOTSTRAP_ROOT)(=| is not set)/d' \
	defconfig/qualcommbe-rc01.config > .config
printf '%s\nCONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT="%s"\n' "$bootstrap" "$goroot" >> .config
make defconfig
grep -Fqx "$bootstrap" .config
grep -Fqx "CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT=\"$goroot\"" .config
sh scripts/validate-rc01-config.sh .config
# Parse expanded install recipes before spending time compiling a toolchain.
for package in rc01-platform rc01-rgb rc01-netled; do
	make -C "package/emortal/$package" TOPDIR="$PWD" -n compile >/dev/null
done
