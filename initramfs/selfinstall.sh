# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# Perch on this Chromebook's internal disk: install, reinstall, update and detection. Sourced by
# initramfs/init after init's functions are defined. It defines functions and default settings only.
#
# For init:
#   install_offer     prints "install", "update OLD NEW DISK", "repair DISK", "reinstall" or nothing (command n)
#   repair_perch      from this USB stick: kernel types and boot flags of a Perch that cannot be started
#   perch_installed   sets PI_DISK PI_VERSION PI_SLOT PI_NUM_A PI_NUM_B PI_NUM_P PI_BROKEN; returns 0 when an
#                     internal disk holds a valid Perch (only reads, never writes)
#   install_perch     the ERASE flow, for "Install Perch" and "Reinstall Perch": asks which ISO goes along, then
#                     erases and installs; returns 0 when installed
#   update_perch      try-once update from this USB stick; erases nothing; returns 0 when set
#   install_targets   prints the internal disks Perch can be installed on, one per line
# Uses init's out, outn, log, read_choice (sets CHOICE), save_log, state_unmount, LATE_SAVE, RUN, OWN_DISK,
# OWN_KPART and VERSION (its first word is this Perch's version).
#
# Everything device-specific goes through functions (si_node, si_wait_parts, si_reread, si_drop_caches,
# si_mount_part, si_umount, si_mounts_of, si_reboot) and variables (SI_SYS, SI_DEV, SI_MOUNTS, SI_CGPT),
# so the tests can run the whole flow against image files and a fake sysfs tree.

: "${SI_SYS:=/sys/class/block}"    # sysfs block directory
: "${SI_DEV:=/dev}"                # device files
: "${SI_MOUNTS:=/proc/mounts}"     # mount table
: "${SI_CGPT:=cgpt}"               # GPT tool
: "${SI_K_MIN:=131072}"            # internal kernel partitions: at least 64 MiB (sectors)
: "${SI_P_MIN:=262144}"            # internal PERCH: at least 128 MiB
SI_ALIGN=2048                      # 1 MiB in 512-byte sectors
SI_SPARE=2097152                   # 1 GiB spare on top of the layout
SI_NUM_PERCH=3                     # PERCH partition number on an internal disk
SI_TYPE_KERNEL=FE3A2A5D-4F32-41A7-B725-ACCC3285A309
SI_TYPE_DATA=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
SI_TYPE_ROOTFS=3CB8E202-3B7E-47DD-8A3C-7FF2A13CFCEC
SI_PLAN_OK=0
SI_PLAN_ERR=""

# ------------------------------------------------------------------ device hooks (tests override these)
si_node() { # DISK [NUMBER]: device file of a whole disk, or of its partition NUMBER
	case $1 in *[0-9]) _si_sep=p;; *) _si_sep="";; esac
	if [ -n "$2" ]; then echo "$SI_DEV/$1${_si_sep}$2"; else echo "$SI_DEV/$1"; fi
}

si_partname() { # DISK NUMBER: the kernel's name of that partition
	case $1 in *[0-9]) _si_sep=p;; *) _si_sep="";; esac
	echo "$1${_si_sep}$2"
}

si_wait_parts() { # DISK COUNT: wait until partitions 1..COUNT of DISK exist
	_wp_i=0
	while [ $_wp_i -lt 40 ]; do
		_wp_ok=1; _wp_k=1
		while [ $_wp_k -le "$2" ]; do
			[ -e "$SI_SYS/$(si_partname "$1" "$_wp_k")" ] || _wp_ok=0
			_wp_k=$((_wp_k + 1))
		done
		[ $_wp_ok = 1 ] && return 0
		usleep 250000
		_wp_i=$((_wp_i + 1))
	done
	return 1
}

si_reread() { # DISK: the kernel reads the new partition table
	sync
	blockdev --rereadpt "$(si_node "$1")" 2>>"$LOG"
}

si_drop_caches() {
	sync
	echo 3 > /proc/sys/vm/drop_caches 2>>"$LOG"
}

si_mount_part() { # DISK NUMBER DIR ro|rw: mount a vfat partition of DISK
	mount -t vfat -o "$4,noatime" "$(si_node "$1" "$2")" "$3" 2>>"$LOG"
}

si_umount() { # DIR
	sync
	umount "$1" 2>>"$LOG"
}

si_mounts_of() { # DISK: mount points of the filesystems on DISK, one per line
	awk -v d="$SI_DEV/$1" '$1 == d || $1 ~ ("^" d "p?[0-9]+$") { print $2 }' "$SI_MOUNTS" 2>/dev/null
}

si_reboot() {
	sync
	reboot -f
}

# ------------------------------------------------------------------ small helpers
si_pseudo() { # DISK: devices that are never Perch's disk
	case $1 in
		loop*|ram*|zram*|dm-*|mtdblock*|*boot[0-9]|*rpmb|sr*|fd*|md*) return 0;;
	esac
	return 1
}

si_up() { echo $(( ($1 + SI_ALIGN - 1) / SI_ALIGN * SI_ALIGN )); }    # round up to 1 MiB, in sectors
si_mib() { echo $(( $1 / 2048 )); }                                     # sectors to MiB

si_own_version() { # the first word of VERSION ("0.1.0 (board, ...)" gives 0.1.0)
	set -- $VERSION
	echo "$1"
}

si_vercmp() { # A B: prints 1 when A is newer than B, 0 when equal or older, 2 when not dotted numbers
	case $1 in ''|*[!0-9.]*|.*|*.|*..*) echo 2; return;; esac
	case $2 in ''|*[!0-9.]*|.*|*.|*..*) echo 2; return;; esac
	awk -v a="$1" -v b="$2" 'BEGIN {
		n = split(a, x, "."); m = split(b, y, ".")
		for (i = 1; i <= (n > m ? n : m); i++) {
			p = x[i] + 0; q = y[i] + 0
			if (p > q) { print 1; exit }
			if (p < q) { print 0; exit }
		}
		print 0
	}'
}

si_field() { # NODE NUMBER FLAG: one field of a partition (-b start, -s size, -t type, -l label, -P -T -S flags)
	$SI_CGPT show -i "$2" "$3" "$1" 2>/dev/null
}

si_flags() { # NODE NUMBER: "priority tries successful"
	echo "$(si_field "$1" "$2" -P) $(si_field "$1" "$2" -T) $(si_field "$1" "$2" -S)"
}

si_find() { # NODE FLAG VALUE: the number of the one partition that matches; nothing when none does
	$SI_CGPT find -1 -n "$2" "$3" "$1" 2>/dev/null
}

si_numbers() { # DISK: numbers of the partitions in use
	$SI_CGPT show -q "$(si_node "$1")" 2>/dev/null | awk '$3 ~ /^[0-9]+$/ { print $3 }'
}

si_isos() { # DISK: "NUMBER NAME" of each ISO partition (DEBIAN-ISO, PERCH-ISO, PERCH-ISO-2, ...), in order
	for _si_k in $(si_numbers "$1"); do
		_si_l=$(si_field "$(si_node "$1")" "$_si_k" -l)
		case $_si_l in DEBIAN-ISO|PERCH-ISO|PERCH-ISO-[0-9]*) echo "$_si_k $_si_l";; esac
	done
}

si_disk_line() { # DISK: "/dev/sdb: eMMC disk, model X, 29696 MiB"
	_dl_m=$(cat "$SI_SYS/$1/device/model" "$SI_SYS/$1/device/name" 2>/dev/null | head -n 1 | tr -s ' ')
	_dl_s=$(cat "$SI_SYS/$1/size" 2>/dev/null)
	case $1 in
		mmcblk*) _dl_k=eMMC;;
		nvme*) _dl_k=NVMe;;
		vd*) _dl_k=virtio;;
		*) _dl_k="SATA or SCSI";;
	esac
	echo "$SI_DEV/$1: $_dl_k disk${_dl_m:+, model $_dl_m}, $(si_mib "${_dl_s:-0}") MiB"
}

si_what() { # DISK NUMBER: what is on that partition, in the words of the menu
	_wt_n=$(si_node "$1")
	_wt_t=$(si_field "$_wt_n" "$2" -t)
	_wt_l=$(si_field "$_wt_n" "$2" -l)
	case $_wt_l in PERCH*) echo Perch; return;; esac
	case $_wt_t in "$SI_TYPE_KERNEL"|"$SI_TYPE_ROOTFS") echo ChromeOS; return;; esac
	case $_wt_l in KERN-*|ROOT-*|STATE|OEM|RWFW|reserved|EFI-SYSTEM) echo ChromeOS; return;; esac
	_wt_p=$(si_partname "$1" "$2")
	if [ -f "/mnt/$_wt_p/etc/os-release" ]; then
		_wt_o=$(sed -n 's/^PRETTY_NAME=//p' "/mnt/$_wt_p/etc/os-release" | head -n 1 | tr -d '"')
		[ -n "$_wt_o" ] && { echo "Linux: $_wt_o"; return; }
	fi
	_wt_f=$(blkid -s TYPE -o value "$(si_node "$1" "$2")" 2>/dev/null)
	if [ -n "$_wt_f" ]; then echo "$_wt_f filesystem"; else echo unknown; fi
}

# ------------------------------------------------------------------ which disks
si_is_usb() { # DISK: on USB (its sysfs path has /usb) or removable
	[ -n "$1" ] || return 1
	case $(readlink -f "$SI_SYS/$1" 2>/dev/null) in */usb*) return 0;; esac
	[ "$(cat "$SI_SYS/$1/removable" 2>/dev/null)" = 1 ] && return 0
	return 1
}

si_reason_base() { # DISK: why DISK is not a fixed internal disk; prints nothing when it is one
	si_pseudo "$1" && { echo "not a disk"; return; }
	[ -e "$SI_SYS/$1/partition" ] && { echo "a partition"; return; }
	case $(cat "$SI_SYS/$1/size" 2>/dev/null) in
		''|*[!0-9]*) echo "size unknown"; return;;
	esac
	[ "$(cat "$SI_SYS/$1/removable" 2>/dev/null)" = 0 ] || { echo "removable, or not known to be fixed"; return; }
	case $(readlink -f "$SI_SYS/$1" 2>/dev/null) in */usb*) echo "on USB"; return;; esac
	[ -z "$(ls -A "$SI_SYS/$1/holders" 2>/dev/null)" ] || { echo "in use by another device layer"; return; }
	case $1 in
		sd*|nvme*|vd*) ;;
		mmcblk*)
			[ "$(cat "$SI_SYS/$1/device/type" 2>/dev/null)" = MMC ] || { echo "not eMMC (SD card or unknown)"; return; };;
		*) echo "unknown kind of disk"; return;;
	esac
}

si_reason() { # DISK: why Perch must not be written to DISK; prints nothing when it may be
	_rs_r=$(si_reason_base "$1")
	[ -z "$_rs_r" ] || { echo "$_rs_r"; return; }
	[ -n "$OWN_DISK" ] || { echo "Perch does not know its own disk"; return; }
	[ "$1" = "$OWN_DISK" ] && { echo "Perch's own disk"; return; }
	[ "$SI_PLAN_OK" = 1 ] || { echo "Perch's own layout cannot be read: $SI_PLAN_ERR"; return; }
	_rs_s=$(cat "$SI_SYS/$1/size" 2>/dev/null)
	_rs_need=$((SI_NEED + SI_SPARE))
	if [ "$_rs_s" -lt "$_rs_need" ]; then
		echo "too small: $(si_mib "$_rs_s") MiB; Perch needs $(si_mib "$_rs_need") MiB ($(si_mib "$SI_NEED") MiB for the layout and 1024 MiB spare)"
	fi
}

si_plan() { # [N]: sets SI_PLAN_OK, SI_PLAN_ERR and the source partitions and target layout (sectors)
	# N: the stick's ISO partition to copy to the internal disk; none or empty means Perch alone
	_sp_want=$1
	SI_PLAN_OK=0
	SI_PLAN_ERR=""
	if [ -z "$OWN_DISK" ] || [ -z "$OWN_KPART" ]; then
		SI_PLAN_ERR="Perch does not know the disk it started from"; return 1
	fi
	_sp_n=$(si_node "$OWN_DISK")
	SI_SRC_K=$(si_find "$_sp_n" -u "$(echo "$OWN_KPART" | tr a-f A-F)")
	SI_SRC_P=$(si_find "$_sp_n" -l PERCH)
	[ -n "$SI_SRC_K" ] || { SI_PLAN_ERR="Perch's kernel partition is not on $OWN_DISK"; return 1; }
	[ -n "$SI_SRC_P" ] || { SI_PLAN_ERR="there is no PERCH partition on $OWN_DISK"; return 1; }
	[ "$(si_field "$_sp_n" "$SI_SRC_K" -t)" = "$SI_TYPE_KERNEL" ] ||
		{ SI_PLAN_ERR="partition $SI_SRC_K of $OWN_DISK is not a ChromeOS kernel"; return 1; }
	[ "$(si_field "$_sp_n" "$SI_SRC_P" -t)" = "$SI_TYPE_DATA" ] ||
		{ SI_PLAN_ERR="partition $SI_SRC_P of $OWN_DISK (PERCH) is not basic data"; return 1; }
	SI_SRC_K_START=$(si_field "$_sp_n" "$SI_SRC_K" -b)
	SI_K_SIZE=$(si_field "$_sp_n" "$SI_SRC_K" -s)
	SI_SRC_P_START=$(si_field "$_sp_n" "$SI_SRC_P" -b)
	SI_P_SIZE=$(si_field "$_sp_n" "$SI_SRC_P" -s)
	SI_I_NAME=""; SI_SRC_I=""; SI_SRC_I_START=""; SI_I_SIZE=""
	for _sp_v in "$SI_K_SIZE" "$SI_P_SIZE" "$SI_SRC_K_START" "$SI_SRC_P_START"; do
		case $_sp_v in ''|*[!0-9]*|0) SI_PLAN_ERR="a partition of $OWN_DISK has no size"; return 1;; esac
	done
	if [ -n "$_sp_want" ]; then
		SI_I_NAME=$(si_isos "$OWN_DISK" | awk -v n="$_sp_want" '$1 == n { print $2 }')
		[ -n "$SI_I_NAME" ] || { SI_PLAN_ERR="partition $_sp_want of $OWN_DISK is not an ISO partition"; return 1; }
		SI_SRC_I=$_sp_want
		SI_SRC_I_START=$(si_field "$_sp_n" "$SI_SRC_I" -b)
		SI_I_SIZE=$(si_field "$_sp_n" "$SI_SRC_I" -s)
		for _sp_v in "$SI_SRC_I_START" "$SI_I_SIZE"; do
			case $_sp_v in ''|*[!0-9]*|0)
				SI_PLAN_ERR="$SI_I_NAME (partition $SI_SRC_I) of $OWN_DISK has no size"; return 1;;
			esac
		done
	fi
	# on the internal disk the partitions have at least the usual sizes, also when this stick's are smaller
	# (the lite image): a later update must find a kernel slot large enough for any Perch
	SI_KT_SIZE=$SI_K_SIZE; [ "$SI_KT_SIZE" -ge "$SI_K_MIN" ] || SI_KT_SIZE=$SI_K_MIN
	SI_PT_SIZE=$SI_P_SIZE; [ "$SI_PT_SIZE" -ge "$SI_P_MIN" ] || SI_PT_SIZE=$SI_P_MIN
	SI_A_START=$SI_ALIGN
	SI_B_START=$(si_up $((SI_A_START + SI_KT_SIZE)))
	SI_P_START=$(si_up $((SI_B_START + SI_KT_SIZE)))
	_sp_end=$((SI_P_START + SI_PT_SIZE))
	SI_I_START=""
	if [ -n "$SI_I_SIZE" ]; then
		SI_I_START=$(si_up "$_sp_end")
		_sp_end=$((SI_I_START + SI_I_SIZE))
	fi
	SI_NEED=$(( $(si_up "$_sp_end") + SI_ALIGN ))
	SI_PLAN_OK=1
	return 0
}

install_targets() { # prints the internal disks Perch can be installed on, one per line
	si_plan >/dev/null 2>&1
	for _it_s in "$SI_SYS"/*; do
		[ -e "$_it_s" ] || continue
		_it_d=${_it_s##*/}
		[ -z "$(si_reason "$_it_d")" ] && echo "$_it_d"
	done
	return 0
}

# ------------------------------------------------------------------ reading and copying
# dd in 1 MiB blocks when the numbers (sectors) allow it, else in sectors: SI_BS, and SI_DIV to divide by
si_bs() { # NUMBER...
	SI_BS=1M; SI_DIV=2048
	for _bs_n in "$@"; do [ $((_bs_n % 2048)) -eq 0 ] || { SI_BS=512; SI_DIV=1; }; done
}

si_hash() { # NODE START COUNT: sha256 of COUNT sectors from START; fails when they cannot be read
	si_bs "$2" "$3"
	( set -o pipefail
	  dd if="$1" bs=$SI_BS skip=$(( $2 / SI_DIV )) count=$(( $3 / SI_DIV )) 2>>"$LOG" | sha256sum | cut -c1-64 )
}

si_filehash() { sha256sum < "$1" | cut -c1-64; }

si_copy() { # SRC SRC_START DST DST_START COUNT LABEL: copy COUNT sectors, progress in percent
	si_bs "$2" "$4" "$5"
	_c_off=0
	while [ $_c_off -lt "$5" ]; do
		_c_n=$(( $5 - _c_off ))
		[ $_c_n -le 65536 ] || _c_n=65536  # 32 MiB, each flushed, so that the percentage is true
		dd if="$1" of="$3" bs=$SI_BS skip=$(( ($2 + _c_off) / SI_DIV )) seek=$(( ($4 + _c_off) / SI_DIV )) \
			count=$(( _c_n / SI_DIV )) conv=notrunc,fsync 2>>"$LOG" || return 1
		_c_off=$(( _c_off + _c_n ))
		out "  $6: $(( _c_off * 100 / $5 )) %"
	done
}

si_same() { # SRC SRC_START DST DST_START COUNT LABEL: the same bytes, by sha256
	if _sm_a=$(si_hash "$1" "$2" "$5") && _sm_b=$(si_hash "$3" "$4" "$5") && [ "$_sm_a" = "$_sm_b" ]; then
		out "  $6: checked"
		return 0
	fi
	out "  $6: MISMATCH between source and copy"
	return 1
}

si_expect() { # NODE NUMBER TYPE START SIZE NAME: the partition is what was meant
	_e_t=$(si_field "$1" "$2" -t)
	_e_b=$(si_field "$1" "$2" -b)
	_e_s=$(si_field "$1" "$2" -s)
	_e_l=$(si_field "$1" "$2" -l)
	[ "$_e_t" = "$3" ] && [ "$_e_b" = "$4" ] && [ "$_e_s" = "$5" ] && [ "$_e_l" = "$6" ] && return 0
	out "  partition $2 is \"$_e_l\" type $_e_t start $_e_b size $_e_s; expected \"$6\" type $3 start $4 size $5"
	return 1
}

si_manifest_version() { # FILE: the version of a valid perch manifest; returns 1 when it is not valid
	awk '
		NR == 1 { if ($0 != "perch-manifest 1") bad = 1; next }
		end { bad = 1; next }
		$0 == "end" { end = 1; next }
		$1 == "version" && NF == 2 && ver == "" { ver = $2; next }
		NF == 2 && length($1) == 64 && $1 ~ /^[0-9a-f]+$/ && $2 !~ /\// && $2 !~ /^\./ { files++; next }
		{ bad = 1 }
		END { if (bad || !end || !files || ver == "") exit 1; print ver }
	' "$1" 2>/dev/null
}

si_umount_all() { # DISK: unmount every filesystem of DISK; returns 1 when one stays mounted
	for _ua_m in $(si_mounts_of "$1"); do si_umount "$_ua_m"; done
	[ -z "$(si_mounts_of "$1")" ]
}

si_stop_saves() { # the delayed log save must not run while disks are touched
	if [ -n "$LATE_SAVE" ]; then
		kill "$LATE_SAVE" 2>/dev/null
		wait "$LATE_SAVE" 2>/dev/null
		LATE_SAVE=""
	fi
	if [ -d "$RUN/state.lock" ]; then state_unmount; rmdir "$RUN/state.lock" 2>/dev/null; fi
}

# ------------------------------------------------------------------ detection
si_bootable() { # NODE NUMBER: true when the firmware would start this kernel partition (type aside)
	set -- $(si_flags "$1" "$2")
	[ "${1:-0}" -gt 0 ] && { [ "${3:-0}" = 1 ] || [ "${2:-0}" -gt 0 ]; }
}

# Perch is known by its partition names and a valid bundle, not by partition types: an installer may have
# changed those. PI_BROKEN says why the firmware cannot start it, and is empty when it can.
perch_installed() { # sets PI_*; returns 0 when an internal disk holds a valid Perch
	PI_DISK=""; PI_VERSION=""; PI_BUNDLE=""; PI_SLOT=""; PI_NUM_A=""; PI_NUM_B=""; PI_NUM_P=""; PI_BROKEN=""
	for _pi_s in "$SI_SYS"/*; do
		[ -e "$_pi_s" ] || continue
		_pi_d=${_pi_s##*/}
		[ -n "$OWN_DISK" ] && [ "$_pi_d" = "$OWN_DISK" ] && continue
		[ -z "$(si_reason_base "$_pi_d")" ] || continue
		_pi_n=$(si_node "$_pi_d")
		_pi_a=$(si_find "$_pi_n" -l PERCH-KERN-A)
		_pi_b=$(si_find "$_pi_n" -l PERCH-KERN-B)
		_pi_p=$(si_find "$_pi_n" -l PERCH)
		[ -n "$_pi_a" ] && [ -n "$_pi_b" ] && [ -n "$_pi_p" ] || continue
		# the proof: the PERCH partition, mounted read-only, has a current bundle with a valid manifest
		_pi_dir=$RUN/probe
		rm -rf "$_pi_dir"; mkdir -p "$_pi_dir" || continue
		si_mount_part "$_pi_d" "$_pi_p" "$_pi_dir" ro || { rmdir "$_pi_dir"; continue; }
		_pi_cur=$(head -n 1 "$_pi_dir/perch/current" 2>/dev/null)
		_pi_ver=""
		case $_pi_cur in
			''|*/*|.*|*[!A-Za-z0-9._-]*) ;;
			*) _pi_ver=$(si_manifest_version "$_pi_dir/perch/$_pi_cur.manifest");;
		esac
		si_umount "$_pi_dir"
		rmdir "$_pi_dir" 2>/dev/null
		[ -n "$_pi_ver" ] || { log "perch_installed: $_pi_d has no valid Perch bundle"; continue; }
		_pi_sa=$(si_field "$_pi_n" "$_pi_a" -S); _pi_pa=$(si_field "$_pi_n" "$_pi_a" -P)
		_pi_sb=$(si_field "$_pi_n" "$_pi_b" -S); _pi_pb=$(si_field "$_pi_n" "$_pi_b" -P)
		_pi_slot=""
		if [ "$_pi_sa" = 1 ] && [ "$_pi_sb" = 1 ]; then # the firmware's choice: on a tie the lower number
			_pi_slot=A
			[ "$_pi_pb" -gt "$_pi_pa" ] && _pi_slot=B
		elif [ "$_pi_sa" = 1 ]; then _pi_slot=A
		elif [ "$_pi_sb" = 1 ]; then _pi_slot=B
		fi
		PI_DISK=$_pi_d; PI_VERSION=$_pi_ver; PI_BUNDLE=$_pi_cur; PI_SLOT=$_pi_slot
		PI_NUM_A=$_pi_a; PI_NUM_B=$_pi_b; PI_NUM_P=$_pi_p
		if ! si_bootable "$_pi_n" "$_pi_a" && ! si_bootable "$_pi_n" "$_pi_b"; then
			PI_BROKEN="neither kernel partition has boot flags that start it"
		fi
		if [ "$(si_field "$_pi_n" "$_pi_a" -t)" != "$SI_TYPE_KERNEL" ] ||
		   [ "$(si_field "$_pi_n" "$_pi_b" -t)" != "$SI_TYPE_KERNEL" ]; then
			PI_BROKEN="its kernel partitions are not marked as ChromeOS kernels${PI_BROKEN:+, and $PI_BROKEN}"
		fi
		return 0
	done
	return 1
}

# Whether this stick's Perch can replace the installed one without erasing: it is a newer version, or
# another build of the same version (its bundle has another name).
si_can_update() { # needs PI_*
	_cu_v=$(si_own_version)
	[ "$(si_vercmp "$_cu_v" "$PI_VERSION")" = 1 ] && return 0
	[ "$_cu_v" = "$PI_VERSION" ] && [ "$(pf_own_bundle "$_cu_v")" != "$PI_BUNDLE" ]
}

install_offer() { # prints "install", "update OLD NEW DISK", "repair DISK", "reinstall", or nothing
	si_is_usb "$OWN_DISK" || return 0
	if perch_installed; then
		[ -z "$PI_BROKEN" ] || { echo "repair $PI_DISK"; return 0; }
		if [ -n "$PI_SLOT" ] && si_can_update; then
			echo "update $PI_VERSION $(si_own_version) $PI_DISK"
		else
			echo reinstall
		fi
		return 0
	fi
	[ -n "$(install_targets)" ] && echo install
	return 0
}

# ------------------------------------------------------------------ the ERASE flow
si_fail() { # MESSAGE STATE: say what failed and what state the disk is in; logged; returns 1
	out ""
	out "FAILED: $1"
	out "$2"
	log "selfinstall failed: $1 | $2"
	save_log 2>/dev/null
	return 1
}

si_show() { # DISK: what will be erased and what Perch will be
	out ""
	out "=============================================================="
	out " Install Perch to this Chromebook"
	out "=============================================================="
	out "Disk: $(si_disk_line "$1")"
	out "Partitions now on it:"
	_sh_any=""
	for _sh_n in $(si_numbers "$1"); do
		_sh_any=1
		_sh_l=$(si_field "$(si_node "$1")" "$_sh_n" -l)
		_sh_s=$(si_field "$(si_node "$1")" "$_sh_n" -s)
		out "  $_sh_n  ${_sh_l:-(no name)}  $(si_mib "$_sh_s") MiB  $(si_what "$1" "$_sh_n")"
	done
	[ -n "$_sh_any" ] || out "  (no partition table)"
	out "Perch will be written as (copied from $OWN_DISK, the disk Perch runs from):"
	out "  1  PERCH-KERN-A  ChromeOS kernel  $(si_mib "$SI_KT_SIZE") MiB  copy of Perch's kernel"
	out "  2  PERCH-KERN-B  ChromeOS kernel  $(si_mib "$SI_KT_SIZE") MiB  a second copy, the spare"
	out "  3  PERCH  basic data  $(si_mib "$SI_PT_SIZE") MiB  copy of Perch's data"
	if [ -n "$SI_I_SIZE" ]; then out "  4  $SI_I_NAME  basic data  $(si_mib "$SI_I_SIZE") MiB  copy of the ISO"; fi
	out "  the rest of the disk stays free"
	out ""
	out "Everything on $1 is ERASED, ChromeOS included. ChromeOS does not come back on this disk;"
	out "it is only available again from a ChromeOS recovery USB stick made on another computer."
	out "On any screen that says 'OS verification is off', never press Space."
}

si_wipe() { # NODE SIZE: zero the first and the last MiB of the disk (old partition table leftovers)
	dd if=/dev/zero of="$1" bs=512 count=2048 conv=notrunc 2>>"$LOG" || return 1
	dd if=/dev/zero of="$1" bs=512 seek=$(( $2 - 2048 )) count=2048 conv=notrunc 2>>"$LOG" || return 1
	sync
}

si_add() { # NODE NUMBER TYPE START SIZE NAME: a partition without boot flags
	$SI_CGPT add -i "$2" -t "$3" -b "$4" -s "$5" -l "$6" -P 0 -T 0 -S 0 "$1" >>"$LOG" 2>&1
}

si_prepare_perch() { # DISK: on its PERCH partition: delete logs, bootcount, last.*; write install.txt
	_pp_dir=$RUN/perch-mnt
	rm -rf "$_pp_dir"
	mkdir -p "$_pp_dir" || return 1
	si_mount_part "$1" "$SI_NUM_PERCH" "$_pp_dir" rw || { rmdir "$_pp_dir" 2>/dev/null; return 1; }
	_pp_ok=1
	if [ -d "$_pp_dir/perch" ]; then
		rm -rf "$_pp_dir/perch/logs"/* "$_pp_dir/perch/bootcount" "$_pp_dir/perch/last."*
		printf 'installed %s from %s\n' "$(date -u '+%Y-%m-%d %H:%M UTC')" "$OWN_DISK" \
			> "$_pp_dir/perch/install.txt" || _pp_ok=0
	else
		_pp_ok=0
	fi
	sync
	si_umount "$_pp_dir" || _pp_ok=0
	rmdir "$_pp_dir" 2>/dev/null
	[ $_pp_ok = 1 ]
}

si_write() { # DISK [N]: erase DISK, write the layout (with the stick's ISO partition N, if any), copy, verify,
	# prepare PERCH, then set the flags
	_w_d=$1
	_w_n=$(si_node "$_w_d")
	si_stop_saves
	si_plan "$2" || { si_fail "$SI_PLAN_ERR." "Nothing was written to $_w_d."; return 1; }
	_w_why=$(si_reason "$_w_d")
	[ -z "$_w_why" ] || { si_fail "$_w_d can no longer be used: $_w_why." "Nothing was written to $_w_d."; return 1; }
	si_umount_all "$_w_d" || {
		si_fail "a filesystem of $_w_d stays mounted: $(si_mounts_of "$_w_d" | tr '\n' ' ')" "Nothing was written to $_w_d."
		return 1
	}
	_w_size=$(cat "$SI_SYS/$_w_d/size")
	_w_src=$(si_node "$OWN_DISK")
	_w_bad="$_w_d is not bootable: no boot flag is set. Run Install Perch again to erase it and retry."
	_w_np=3
	if [ -n "$SI_I_SIZE" ]; then _w_np=4; fi
	out ""
	out "Erasing the old partition table of $_w_d ..."
	log "selfinstall: erasing $_w_d ($_w_size sectors), copying from $OWN_DISK"
	si_wipe "$_w_n" "$_w_size" || { si_fail "erasing the start or the end of $_w_d failed" "$_w_bad"; return 1; }
	$SI_CGPT create "$_w_n" >>"$LOG" 2>&1 && $SI_CGPT boot -p "$_w_n" >>"$LOG" 2>&1 ||
		{ si_fail "cgpt could not write the partition table" "$_w_bad"; return 1; }
	si_add "$_w_n" 1 "$SI_TYPE_KERNEL" "$SI_A_START" "$SI_KT_SIZE" PERCH-KERN-A &&
	si_add "$_w_n" 2 "$SI_TYPE_KERNEL" "$SI_B_START" "$SI_KT_SIZE" PERCH-KERN-B &&
	si_add "$_w_n" 3 "$SI_TYPE_DATA" "$SI_P_START" "$SI_PT_SIZE" PERCH || { si_fail "cgpt could not add the partitions" "$_w_bad"; return 1; }
	if [ $_w_np = 4 ]; then
		si_add "$_w_n" 4 "$SI_TYPE_DATA" "$SI_I_START" "$SI_I_SIZE" "$SI_I_NAME" ||
			{ si_fail "cgpt could not add $SI_I_NAME" "$_w_bad"; return 1; }
	fi
	sync
	si_reread "$_w_d" || { si_fail "the kernel did not re-read the partition table of $_w_d" "$_w_bad"; return 1; }
	si_wait_parts "$_w_d" "$_w_np" || { si_fail "the partitions of $_w_d did not appear" "$_w_bad"; return 1; }
	si_expect "$_w_n" 1 "$SI_TYPE_KERNEL" "$SI_A_START" "$SI_KT_SIZE" PERCH-KERN-A &&
	si_expect "$_w_n" 2 "$SI_TYPE_KERNEL" "$SI_B_START" "$SI_KT_SIZE" PERCH-KERN-B &&
	si_expect "$_w_n" 3 "$SI_TYPE_DATA" "$SI_P_START" "$SI_PT_SIZE" PERCH || { si_fail "the new partition table is not what was written" "$_w_bad"; return 1; }
	if [ $_w_np = 4 ]; then
		si_expect "$_w_n" 4 "$SI_TYPE_DATA" "$SI_I_START" "$SI_I_SIZE" "$SI_I_NAME" ||
			{ si_fail "the new partition table is not what was written" "$_w_bad"; return 1; }
	fi
	out "Copying Perch to $_w_d ..."
	si_copy "$_w_src" "$SI_SRC_K_START" "$_w_n" "$SI_A_START" "$SI_K_SIZE" PERCH-KERN-A &&
	si_copy "$_w_src" "$SI_SRC_K_START" "$_w_n" "$SI_B_START" "$SI_K_SIZE" PERCH-KERN-B ||
		{ si_fail "copying the kernel failed" "$_w_bad"; return 1; }
	si_copy "$_w_src" "$SI_SRC_P_START" "$_w_n" "$SI_P_START" "$SI_P_SIZE" PERCH ||
		{ si_fail "copying PERCH failed" "$_w_bad"; return 1; }
	if [ $_w_np = 4 ]; then
		si_copy "$_w_src" "$SI_SRC_I_START" "$_w_n" "$SI_I_START" "$SI_I_SIZE" "$SI_I_NAME" ||
			{ si_fail "copying $SI_I_NAME failed" "$_w_bad"; return 1; }
	fi
	sync
	si_drop_caches
	out "Checking the copies against the source ..."
	si_same "$_w_src" "$SI_SRC_K_START" "$_w_n" "$SI_A_START" "$SI_K_SIZE" PERCH-KERN-A &&
	si_same "$_w_src" "$SI_SRC_K_START" "$_w_n" "$SI_B_START" "$SI_K_SIZE" PERCH-KERN-B &&
	si_same "$_w_src" "$SI_SRC_P_START" "$_w_n" "$SI_P_START" "$SI_P_SIZE" PERCH || {
		si_fail "a copy does not match its source (sha256)" "$_w_bad"; return 1; }
	if [ $_w_np = 4 ]; then
		si_same "$_w_src" "$SI_SRC_I_START" "$_w_n" "$SI_I_START" "$SI_I_SIZE" "$SI_I_NAME" ||
			{ si_fail "a copy does not match its source (sha256)" "$_w_bad"; return 1; }
	fi
	si_prepare_perch "$_w_d" || { si_fail "could not prepare the PERCH partition of $_w_d" "$_w_bad"; return 1; }
	out "Setting the boot flags ..."
	# Both slots hold the kernel that is running now, started by this firmware from the stick, so both are set
	# successful at once: the firmware never switches off a successful slot, and B is there if A cannot be read.
	$SI_CGPT add -i 2 -P 1 -T 0 -S 1 "$_w_n" >>"$LOG" 2>&1 &&
	$SI_CGPT add -i 1 -P 2 -T 0 -S 1 "$_w_n" >>"$LOG" 2>&1
	sync
	if [ "$(si_flags "$_w_n" 1)" = "2 0 1" ] && [ "$(si_flags "$_w_n" 2)" = "1 0 1" ]; then
		log "selfinstall: installed on $_w_d from $OWN_DISK"
		out ""
		out "Perch is installed on $_w_d."
		out "Perch is installed. Remove the USB stick, then press Enter to restart."
		save_log 2>/dev/null
		read_choice ""
		si_reboot
		return 0
	fi
	si_fail "the boot flags are not as set (kernel A $(si_flags "$_w_n" 1), kernel B $(si_flags "$_w_n" 2), priority tries successful)" \
		"Check with cgpt show. Run Install Perch again to erase $_w_d and retry if it does not boot Perch."
}

si_iso_name() { # NUMBER NAME: what the stick's ISO partition is called in the question: what the ISO calls
	# itself (iso_label in menu.sh: its .disk/info, else its volume label)
	_sn_l=""
	have_fn iso_label && _sn_l=$(iso_label "$MNT/$(si_partname "$OWN_DISK" "$1")")
	case $_sn_l in
	''|ISO) if [ "$2" = DEBIAN-ISO ]; then echo "Debian installer"; else echo "installer on partition $1 ($2)"; fi;;
	*) echo "$_sn_l installer";;
	esac
}

si_ask_what() { # DISK: when the stick has ISO partitions, asks what Perch is installed with on DISK; sets SI_WANT
	# (the stick's ISO partition number, empty for Perch only). Returns 1 when the answer is not a listed number.
	SI_WANT=""
	_aw_isos=$(si_isos "$OWN_DISK")
	[ -n "$_aw_isos" ] || return 0
	_aw_size=$(cat "$SI_SYS/$1/size" 2>/dev/null)
	_aw_n=0; _aw_def=""; _aw_opts=""
	out ""
	out "Choose what to install on $(si_node "$1"):"
	set -- $_aw_isos
	while [ $# -gt 1 ]; do
		_aw_k=$1; _aw_l=$2; shift 2
		si_plan "$_aw_k" || continue # an ISO without a size cannot be copied: not offered
		[ "$_aw_size" -ge $((SI_NEED + SI_SPARE)) ] || continue
		_aw_n=$((_aw_n + 1)); _aw_mark=""
		if [ "$_aw_l" = DEBIAN-ISO ]; then _aw_def=$_aw_n; _aw_mark=" (default)"; fi
		out "  $_aw_n) Perch with the $(si_iso_name "$_aw_k" "$_aw_l")$_aw_mark"
		_aw_opts="$_aw_opts $_aw_n:$_aw_k"
	done
	_aw_p=$((_aw_n + 1)); _aw_mark=""
	if [ -z "$_aw_def" ]; then _aw_def=$_aw_p; _aw_mark=" (default)"; fi
	out "  $_aw_p) Perch only$_aw_mark"
	_aw_opts="$_aw_opts $_aw_p:0"
	# the ISOs that do not fit: listed without a number
	set -- $_aw_isos
	_aw_big=""
	while [ $# -gt 1 ]; do
		_aw_k=$1; _aw_l=$2; shift 2
		si_plan "$_aw_k" || continue
		_aw_need=$((SI_NEED + SI_SPARE))
		[ "$_aw_size" -lt "$_aw_need" ] || continue
		[ -n "$_aw_big" ] || out "Too large for this disk:"
		_aw_big=1
		out "  Perch with the $(si_iso_name "$_aw_k" "$_aw_l"): needs $(si_mib "$_aw_need") MiB," \
			"the disk has $(si_mib "$_aw_size") MiB"
	done
	outn "Choose by number [$_aw_def]: "
	read_choice ""
	[ -n "$CHOICE" ] || CHOICE=$_aw_def
	case $CHOICE in ''|*[!0-9]*) out "Nothing changed."; return 1;; esac
	_aw_pick=""
	for _aw_o in $_aw_opts; do
		case $_aw_o in "$CHOICE":*) _aw_pick=${_aw_o#*:};; esac
	done
	[ -n "$_aw_pick" ] || { out "Nothing changed."; return 1; }
	[ "$_aw_pick" = 0 ] || SI_WANT=$_aw_pick
	return 0
}

install_perch() { # the ERASE flow for "Install Perch" and "Reinstall Perch"; returns 0 when installed
	si_stop_saves
	if ! si_plan; then out "Perch cannot be installed from here: $SI_PLAN_ERR."; return 1; fi
	_ip_list=$(install_targets)
	if [ -z "$_ip_list" ]; then
		out "No internal disk can take Perch. Disks looked at:"
		for _ip_s in "$SI_SYS"/*; do
			[ -e "$_ip_s" ] || continue
			[ -e "$_ip_s/partition" ] && continue
			_ip_d=${_ip_s##*/}
			si_pseudo "$_ip_d" && continue
			out "  $_ip_d: $(si_reason "$_ip_d")"
		done
		return 1
	fi
	_ip_count=0
	for _ip_x in $_ip_list; do _ip_count=$((_ip_count + 1)); done
	if [ $_ip_count -gt 1 ]; then
		out "Disks that can take Perch:"
		_ip_i=0
		for _ip_x in $_ip_list; do
			_ip_i=$((_ip_i + 1))
			out "  $_ip_i) $(si_disk_line "$_ip_x")"
		done
		outn "Choose the disk by number: "
		read_choice ""
		case $CHOICE in ''|*[!0-9]*) out "Nothing changed."; return 1;; esac
		_ip_disk=$(echo "$_ip_list" | sed -n "${CHOICE}p")
		[ -n "$_ip_disk" ] || { out "Nothing changed."; return 1; }
	else
		_ip_disk=$_ip_list
	fi
	si_ask_what "$_ip_disk" || return 1
	si_plan "$SI_WANT" || { out "Perch cannot be installed from here: $SI_PLAN_ERR."; return 1; }
	si_show "$_ip_disk"
	outn "Type ERASE to continue: "
	read_choice ""
	[ "$CHOICE" = ERASE ] || { out "Nothing changed."; return 1; }
	outn "Type yes to erase $_ip_disk and install Perch: "
	read_choice ""
	[ "$CHOICE" = yes ] || { out "Nothing changed."; return 1; }
	si_write "$_ip_disk" "$SI_WANT"
}

# ------------------------------------------------------------------ repair
# Types become ChromeOS kernel. The boot flags stay when one of them already starts a slot; else the
# successful slot (of two, the one with the higher priority, A on a tie) gets priority 2 and the other
# successful one 1. A slot that never was successful is not called successful: when neither was, A is
# tried once, and Perch marks itself if it reaches its menu.
si_repair_flags() { # NODE: sets the boot flags of the two kernel partitions of a Perch that has none usable
	si_bootable "$1" "$PI_NUM_A" && return 0
	si_bootable "$1" "$PI_NUM_B" && return 0
	_rf_a=$(si_field "$1" "$PI_NUM_A" -S); _rf_b=$(si_field "$1" "$PI_NUM_B" -S)
	_rf_1=$PI_NUM_A; _rf_2=$PI_NUM_B
	if [ "$_rf_b" = 1 ] && { [ "$_rf_a" != 1 ] ||
	   [ "$(si_field "$1" "$PI_NUM_B" -P)" -gt "$(si_field "$1" "$PI_NUM_A" -P)" ]; }; then
		_rf_1=$PI_NUM_B; _rf_2=$PI_NUM_A
	fi
	if [ "$_rf_a" != 1 ] && [ "$_rf_b" != 1 ]; then
		$SI_CGPT add -i "$PI_NUM_A" -P 2 -T 1 -S 0 "$1" >>"$LOG" 2>&1
		return
	fi
	if [ "$(si_field "$1" "$_rf_2" -S)" = 1 ]; then
		$SI_CGPT add -i "$_rf_2" -P 1 -T 0 -S 1 "$1" >>"$LOG" 2>&1 || return 1
	fi
	$SI_CGPT add -i "$_rf_1" -P 2 -T 0 -S 1 "$1" >>"$LOG" 2>&1
}

repair_perch() { # from this USB stick; erases nothing; returns 0 when the disk can start Perch again
	si_stop_saves
	si_is_usb "$OWN_DISK" || { out "The repair runs from the USB stick only."; return 1; }
	perch_installed || { out "Perch is not installed on an internal disk: nothing to repair."; return 1; }
	[ -n "$PI_BROKEN" ] || { out "Perch on $PI_DISK needs no repair."; return 1; }
	_rp_n=$(si_node "$PI_DISK")
	out ""
	out "Repair Perch $PI_VERSION on $PI_DISK: $PI_BROKEN."
	out "Only the type and, if needed, the boot flags of Perch's two kernel partitions change."
	out "Nothing is erased: your systems and files stay."
	outn "Type yes to repair: "
	read_choice ""
	[ "$CHOICE" = yes ] || { out "Nothing changed."; return 1; }
	log "selfinstall: repairing $PI_DISK: $PI_BROKEN; before: A $(si_flags "$_rp_n" "$PI_NUM_A"), B $(si_flags "$_rp_n" "$PI_NUM_B")"
	$SI_CGPT add -i "$PI_NUM_A" -t kernel "$_rp_n" >>"$LOG" 2>&1 &&
	$SI_CGPT add -i "$PI_NUM_B" -t kernel "$_rp_n" >>"$LOG" 2>&1 && si_repair_flags "$_rp_n" ||
		{ si_fail "cgpt could not change the partition table" "Check $PI_DISK with cgpt show."; return 1; }
	sync
	perch_installed
	if [ -n "$PI_BROKEN" ]; then
		si_fail "Perch still cannot be started from the disk: $PI_BROKEN" "Check it with cgpt show."
		return 1
	fi
	log "selfinstall: repaired $PI_DISK: A $(si_flags "$_rp_n" "$PI_NUM_A"), B $(si_flags "$_rp_n" "$PI_NUM_B")"
	out ""
	out "Perch on $PI_DISK is repaired."
	out "Remove the USB stick, then press Enter to restart."
	save_log 2>/dev/null
	read_choice ""
	si_reboot
	return 0
}

# ------------------------------------------------------------------ the try-once update
update_perch() { # the update from this USB stick; erases nothing; returns 0 when the new kernel is set to start
	si_stop_saves
	si_is_usb "$OWN_DISK" || { out "The update runs from the USB stick only."; return 1; }
	_u_new=$(si_own_version)
	perch_installed || { out "Perch is not installed on an internal disk: nothing to update."; return 1; }
	_u_disk=$PI_DISK; _u_old=$PI_VERSION; _u_slot=$PI_SLOT
	_u_name=$(pf_own_bundle "$_u_new"); _u_oldname=$PI_BUNDLE
	if ! si_can_update; then
		out "Perch $_u_old is on $_u_disk and this one is $_u_new: not newer, nothing changed."
		return 1
	fi
	_u_what="$_u_old -> $_u_new"
	[ "$_u_old" != "$_u_new" ] || _u_what="$_u_new, another build"
	[ -n "$_u_slot" ] || { out "Cannot tell which kernel slot is active on $_u_disk: nothing changed."; return 1; }
	if [ "$_u_slot" = A ]; then
		_u_oth=B; _u_othn=$PI_NUM_B; _u_actn=$PI_NUM_A
	else
		_u_oth=A; _u_othn=$PI_NUM_A; _u_actn=$PI_NUM_B
	fi
	_u_keep="Perch $_u_old on slot $_u_slot is untouched and still starts; slot $_u_oth is not made bootable."
	si_plan || { si_fail "$SI_PLAN_ERR." "Nothing was written."; return 1; }
	_u_n=$(si_node "$_u_disk")
	_u_src=$(si_node "$OWN_DISK")
	_u_sd=$RUN/upd-src
	_u_dd=$RUN/upd-dst
	rm -rf "$_u_sd" "$_u_dd"
	mkdir -p "$_u_sd" "$_u_dd" || { si_fail "cannot create $RUN/upd" "Nothing was written."; return 1; }
	out ""
	out "Update Perch on $_u_disk: $_u_what"
	out "Slot $_u_slot ($_u_old) is not touched. Slot $_u_oth gets the new kernel."
	outn "Type yes to update: "
	read_choice ""
	if [ "$CHOICE" != yes ]; then out "Nothing changed."; return 1; fi
	si_mount_part "$OWN_DISK" "$SI_SRC_P" "$_u_sd" ro ||
		{ si_fail "this USB's PERCH partition cannot be read" "Nothing was written."; return 1; }
	_u_sq=$_u_sd/perch/$_u_name.sqfs
	_u_mf=$_u_sd/perch/$_u_name.manifest
	if [ ! -f "$_u_sq" ] || [ "$(si_manifest_version "$_u_mf")" != "$_u_new" ]; then
		si_umount "$_u_sd"
		si_fail "this USB has no complete bundle for Perch $_u_new" "Nothing was written."
		return 1
	fi
	_u_bytes=$(wc -c < "$_u_sq")
	_u_othsz=$(si_field "$_u_n" "$_u_othn" -s)
	if [ "$SI_K_SIZE" -gt "$_u_othsz" ]; then
		si_umount "$_u_sd"
		si_fail "slot $_u_oth is $(si_mib "$_u_othsz") MiB, the new kernel needs $(si_mib "$SI_K_SIZE") MiB" "Nothing was written."
		return 1
	fi
	si_upd_abort() { # MESSAGE: unmount what the update mounted, then say what failed
		si_umount "$_u_sd"
		si_umount "$_u_dd"
		si_fail "$1" "$_u_keep"
	}
	si_umount_all "$_u_disk" || { si_upd_abort "a filesystem of $_u_disk stays mounted"; return 1; }
	_u_othstart=$(si_field "$_u_n" "$_u_othn" -b)
	# the slot about to be overwritten must not be started half written (it may have had a try left)
	$SI_CGPT add -i "$_u_othn" -P 0 -T 0 -S 0 "$_u_n" >>"$LOG" 2>&1 && sync ||
		{ si_upd_abort "cgpt could not switch slot $_u_oth off"; return 1; }
	out "Copying the new kernel to PERCH-KERN-$_u_oth ..."
	si_copy "$_u_src" "$SI_SRC_K_START" "$_u_n" "$_u_othstart" "$SI_K_SIZE" "PERCH-KERN-$_u_oth" ||
		{ si_upd_abort "copying the kernel failed"; return 1; }
	si_drop_caches
	si_same "$_u_src" "$SI_SRC_K_START" "$_u_n" "$_u_othstart" "$SI_K_SIZE" "PERCH-KERN-$_u_oth" ||
		{ si_upd_abort "the kernel copy does not match its source (sha256)"; return 1; }
	si_mount_part "$_u_disk" "$PI_NUM_P" "$_u_dd" rw ||
		{ si_upd_abort "could not mount the PERCH partition of $_u_disk for writing"; return 1; }
	_u_avail=$(df -k "$_u_dd" | awk 'NR == 2 { print $4 }')
	if [ "${_u_avail:-0}" -lt $(( _u_bytes / 1024 + 1024 )) ]; then
		si_upd_abort "PERCH has $(( ${_u_avail:-0} )) KiB free; the new bundle needs $(( _u_bytes / 1024 + 1024 )) KiB"
		return 1
	fi
	cp "$_u_sq" "$_u_dd/perch/.new.sqfs" && cp "$_u_mf" "$_u_dd/perch/.new.manifest" ||
		{ si_upd_abort "copying the bundle to PERCH failed"; return 1; }
	sync
	if [ "$(si_filehash "$_u_sq")" != "$(si_filehash "$_u_dd/perch/.new.sqfs")" ] ||
	   [ "$(si_filehash "$_u_mf")" != "$(si_filehash "$_u_dd/perch/.new.manifest")" ]; then
		si_upd_abort "the bundle copies on PERCH do not match their source (sha256)"; return 1
	fi
	mv "$_u_dd/perch/.new.sqfs" "$_u_dd/perch/$_u_name.sqfs" &&
	mv "$_u_dd/perch/.new.manifest" "$_u_dd/perch/$_u_name.manifest" ||
		{ si_upd_abort "naming the new bundle on PERCH failed"; return 1; }
	# perch/current stays: the new Perch loads its own version's bundle and makes it current once its
	# menu is up (set_current in init)
	for _u_f in "$_u_dd"/perch/tools-*; do # older bundles go; the one in use and the new one stay
		[ -e "$_u_f" ] || continue
		case ${_u_f##*/} in
			"$_u_oldname".sqfs|"$_u_oldname".manifest|"$_u_name".sqfs|"$_u_name".manifest) continue;;
		esac
		rm -f "$_u_f"
	done
	sync
	si_umount "$_u_dd" || { si_upd_abort "could not unmount the PERCH partition"; return 1; }
	si_umount "$_u_sd"
	# only now the flags: the new slot tries once; the old slot stays as the fallback
	$SI_CGPT add -i "$_u_othn" -P 2 -T 1 -S 0 "$_u_n" >>"$LOG" 2>&1 &&
	$SI_CGPT add -i "$_u_actn" -P 1 -T 0 -S 1 "$_u_n" >>"$LOG" 2>&1
	sync
	if [ "$(si_flags "$_u_n" "$_u_othn")" != "2 1 0" ] || [ "$(si_flags "$_u_n" "$_u_actn")" != "1 0 1" ]; then
		si_fail "the boot flags are not as set (slot $_u_oth $(si_flags "$_u_n" "$_u_othn"), slot $_u_slot $(si_flags "$_u_n" "$_u_actn"))" \
			"Check with cgpt show. Slot $_u_slot holds Perch $_u_old, which should still start."
		return 1
	fi
	log "selfinstall: updated $_u_disk from $_u_old ($_u_oldname) to $_u_new ($_u_name) on slot $_u_oth"
	out ""
	out "Perch $_u_new is on slot $_u_oth of $_u_disk and is tried at the next start."
	out "If it does not start, Perch $_u_old on slot $_u_slot starts again."
	out "Remove the USB stick, then press Enter to restart."
	save_log 2>/dev/null
	read_choice ""
	si_reboot
	return 0
}
