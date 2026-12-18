PART_NAME=firmware
REQUIRE_IMAGE_METADATA=1

RAMFS_COPY_BIN='fw_printenv fw_setenv head cmp sha256sum tr mktemp'
RAMFS_COPY_DATA='/etc/fw_env.config /var/lock/fw_printenv.lock /tmp/sysinfo/board_name /lib/upgrade/rc01-layout.sh /usr/share/rc01/layout.json'

platform_check_image() {
	case "$(board_name)" in
	xiaomi,be10000)
		rc01_check_image "$1" || return 74
		return 0
		;;
	linksys,ln6001)
		ln6001_preflight "$1" || {
			echo "LN6001 A/B preflight failed" >&2
			return 1
		}
		return 0
		;;
	*)
		return 0
		;;
	esac
}

platform_do_upgrade() {
	case "$(board_name)" in
	8devices,kiwi-dvk|\
	nokia,beacon-10)
		CI_KERNPART="0:HLOS"
		CI_ROOTPART="rootfs"
		emmc_do_upgrade "$1"
		;;
	arista,c-460|\
	askey,sbe1v1k)
		CI_KERNPART="0:HLOS"
		CI_ROOTPART="rootfs"
		CI_DATAPART="rootfs_data"
		emmc_do_upgrade "$1"
		;;
	linksys,ln6001)
		ln6001_do_upgrade "$1" || return 1
		;;
	xiaomi,be10000)
		# Recheck inside the upgrade ramfs before the first NAND write.
		rc01_check_layout || { nand_do_upgrade_failed; exit 1; }
		nand_do_upgrade "$1"
		exit 1
		;;
	xiaomi,be7000|\
	xiaomi,be7000-es|\
	xiaomi,be10000-es)
		nand_do_upgrade "$1"
		;;
	*)
		default_do_upgrade "$1"
		;;
	esac
}

platform_copy_config() {
	case "$(board_name)" in
	8devices,kiwi-dvk|\
	nokia,beacon-10|\
	arista,c-460|\
	askey,sbe1v1k)
		emmc_copy_config
		;;
	esac
}
