# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# Ubuntu 26.04's installer (casper, subiquity) started by Perch without UEFI cannot choose the internal disk as
# its boot device: it wants a bios_grub partition at the start of the disk, where Perch's partitions are, and it
# offers only mmcblk0boot0. Perch offers to install Ubuntu into the largest free gap of an internal GPT disk with
# an autoinstall file: every existing partition is kept (preserve), one ext4 root is made in the gap, the disk is
# marked grub_device (subiquity needs it; curtin never installs GRUB on arm64 without UEFI), and everything else
# stays interactive. The file is packed into a small archive that is appended to the installer's initramfs, and
# casper's conf.d fragment (casper/zz-perch-modules) copies it into /run/perch where the installer reads it.
#
# Sourced by initramfs/init after selfinstall.sh, which it uses (si_node, si_partname, si_numbers, si_field,
# si_reason_base, SI_SYS, SI_CGPT). For init:
#   ub_offer FLAGS     for a casper kernel, before its unpack: asks, and on "yes" prepares the autoinstall file,
#                      appends it to INITRD and adds the option to ARGS (before the edit prompt). Letter p: nothing.
#   ub_free_space      the largest gap of an internal GPT disk: sets UB_DISK UB_START UB_SIZE UB_PARTS; returns 1
#                      when no disk has a gap of at least UB_MIN_GAP sectors
#   ub_autoinstall     DISK GAP_START GAP_SECTORS NUM:START:SIZE:TYPE...: the autoinstall YAML, on stdout
#   ub_args ARGS       ARGS with the autoinstall option before the "---"
# Sectors are 512 bytes, as in sysfs and cgpt; the YAML gives bytes.

: "${UB_MIN_GAP:=25165824}"        # the smallest gap offered: 12 GiB, in sectors
UB_ARG=/run/perch/autoinstall.yaml  # where the casper fragment puts the file in the installer
UB_SLOTS=128                        # GPT entries: no partition beyond this number
UB_RUN=/run/perch                   # where the casper fragment puts the files below in the installer
# the new system's initramfs must also have the display drivers of ARM Chromebooks (directories of the kernel's tree).
# Not dracut's own "drm" module: it adds every PC graphics chip's firmware and makes the initramfs three times as big
UB_DISPLAY="=drivers/gpu/drm/bridge =drivers/gpu/drm/mediatek =drivers/gpu/drm/rockchip =drivers/gpu/drm/msm"
UB_DISPLAY="$UB_DISPLAY =drivers/video/backlight =drivers/pwm =drivers/iommu"
UB_DRIVERS="mt6358-regulator mt6359-regulator usb_storage uas"  # the new system's initramfs must have these

ub_partitions() { # DISK: "NUMBER START SIZE TYPE" of each partition of DISK, by start; fails unless sysfs and the GPT agree
	_up_d=$1
	_up_node=$(si_node "$_up_d")
	$SI_CGPT show -q "$_up_node" >/dev/null 2>&1 || return 1
	_up_want=$(si_numbers "$_up_d" | sort -n)
	_up_have=""
	for _up_s in "$SI_SYS"/*; do
		[ -f "$_up_s/partition" ] || continue
		_up_k=$(cat "$_up_s/partition" 2>/dev/null)
		case $_up_k in ''|*[!0-9]*) continue;; esac
		[ "$(si_partname "$_up_d" "$_up_k")" = "${_up_s##*/}" ] || continue
		_up_have="$_up_have $_up_k"
	done
	[ "$(printf '%s\n' $_up_have | sort -n)" = "$(printf '%s\n' $_up_want)" ] || return 1
	for _up_k in $_up_want; do
		_up_start=$(cat "$SI_SYS/$(si_partname "$_up_d" "$_up_k")/start" 2>/dev/null)
		_up_size=$(cat "$SI_SYS/$(si_partname "$_up_d" "$_up_k")/size" 2>/dev/null)
		[ "$_up_start" = "$(si_field "$_up_node" "$_up_k" -b)" ] || return 1
		[ "$_up_size" = "$(si_field "$_up_node" "$_up_k" -s)" ] || return 1
		echo "$_up_k $_up_start $_up_size $(si_field "$_up_node" "$_up_k" -t | tr 'A-F' 'a-f')"
	done
}

ub_gap() { # TOTAL: reads "NUMBER START SIZE [TYPE]" lines; prints "START SIZE" of the largest gap in the usable range
	# the usable range is sectors 2048 to TOTAL-2048 (the GPT's own sectors are outside it), in 1 MiB steps
	sort -n -k2 | awk -v total="$1" -v align=2048 '
		function up(x) { return int((x + align - 1) / align) * align }
		BEGIN { cur = 2048; best = 0; end = int((total - 2048) / align) * align }
		NF >= 3 {
			s = $2 + 0; z = $3 + 0
			if (s > cur && int(s / align) * align - up(cur) > best) {
				best = int(s / align) * align - up(cur); bs = up(cur)
			}
			if (s + z > cur) cur = s + z
		}
		END {
			if (end - up(cur) > best) { best = end - up(cur); bs = up(cur) }
			if (best > 0) print bs, best
		}'
}

ub_free_space() { # sets UB_DISK UB_START UB_SIZE and UB_PARTS ("NUMBER:START:SIZE:TYPE" each); returns 1 when none fits
	UB_DISK=""; UB_START=""; UB_SIZE=0; UB_PARTS=""
	for _uf_s in "$SI_SYS"/*; do
		[ -e "$_uf_s" ] || continue
		_uf_d=${_uf_s##*/}
		# si_reason_base: only fixed internal disks (never USB, removable, SD, boot0, boot1 or rpmb)
		[ -z "$(si_reason_base "$_uf_d")" ] || continue
		_uf_total=$(cat "$SI_SYS/$_uf_d/size" 2>/dev/null)
		case $_uf_total in ''|*[!0-9]*) continue;; esac
		_uf_parts=$(ub_partitions "$_uf_d") || { log "ubuntu: $_uf_d: partitions and GPT do not agree, or no GPT"; continue; }
		_uf_gap=$(printf '%s\n' "$_uf_parts" | ub_gap "$_uf_total")
		_uf_start=${_uf_gap%% *}; _uf_size=${_uf_gap#* }
		case $_uf_size in ''|*[!0-9]*) continue;; esac
		[ "$_uf_size" -ge "$UB_MIN_GAP" ] || continue
		[ "$_uf_size" -gt "$UB_SIZE" ] || continue
		UB_DISK=$_uf_d; UB_START=$_uf_start; UB_SIZE=$_uf_size
		UB_PARTS=$(printf '%s\n' "$_uf_parts" | awk 'NF == 4 { printf "%s%s:%s:%s:%s", (n++ ? " " : ""), $1, $2, $3, $4 }')
	done
	[ -n "$UB_DISK" ]
}

ub_autoinstall() { # DISK GAP_START GAP_SECTORS NUMBER:START:SIZE:TYPE...: the autoinstall file, on stdout
	_ua_d=$1; _ua_gs=$2; _ua_gz=$3; shift 3
	for _ua_v in "$_ua_gs" "$_ua_gz"; do
		case $_ua_v in ''|*[!0-9]*) return 1;; esac
	done
	_ua_max=0
	for _ua_p in "$@"; do
		case $_ua_p in *:*:*:*) ;; *) return 1;; esac
		_ua_k=${_ua_p%%:*}; _ua_r=${_ua_p#*:}; _ua_s=${_ua_r%%:*}; _ua_r=${_ua_r#*:}; _ua_z=${_ua_r%%:*}
		_ua_t=${_ua_r#*:}
		for _ua_v in "$_ua_k" "$_ua_s" "$_ua_z"; do
			case $_ua_v in ''|*[!0-9]*) return 1;; esac
		done
		case $_ua_t in ''|*[!0-9a-f-]*) return 1;; esac
		[ "$_ua_k" -gt "$_ua_max" ] && _ua_max=$_ua_k
	done
	_ua_new=$((_ua_max + 1))
	[ "$_ua_new" -le "$UB_SLOTS" ] || return 1
	cat <<'EOF'
version: 1
interactive-sections: [locale, keyboard, network, identity, timezone]
source:
  id: ubuntu-desktop-minimal
  search_drivers: false
apt:
  geoip: false
  fallback: offline-install
storage:
  config:
EOF
	printf '    - {type: disk, id: disk0, path: %s, ptable: gpt, preserve: true, grub_device: true}\n' "$(si_node "$_ua_d")"
	# partition_type: curtin rewrites the table and sets the type of every partition it is not told about to
	# "Linux filesystem", which would turn Perch's ChromeOS kernel partitions into ordinary ones
	for _ua_p in "$@"; do
		_ua_k=${_ua_p%%:*}; _ua_r=${_ua_p#*:}; _ua_s=${_ua_r%%:*}; _ua_r=${_ua_r#*:}; _ua_z=${_ua_r%%:*}
		_ua_t=${_ua_r#*:}
		printf '    - {type: partition, id: part%s, device: disk0, number: %s, offset: %s, size: %s, partition_type: %s, preserve: true}\n' \
			"$_ua_k" "$_ua_k" $((_ua_s * 512)) $((_ua_z * 512)) "$_ua_t"
	done
	printf '    - {type: partition, id: perch-root, device: disk0, number: %s, offset: %s, size: %s}\n' \
		"$_ua_new" $((_ua_gs * 512)) $((_ua_gz * 512))
	cat <<'EOF'
    - {type: format, id: perch-rootfs, volume: perch-root, fstype: ext4, label: ubuntu}
    - {type: mount, id: perch-mount, device: perch-rootfs, path: /}
early-commands:
EOF
	# the new system must have the drivers before its first initramfs is made (curtin's curthooks, which come before
	# the updates): the watcher writes them into /target as soon as the system is copied there
	ub_late "setsid -f sh $UB_RUN/target-watch.sh >/dev/null 2>&1 </dev/null"
	echo "late-commands:"
	# each runs in the live system, as a shell command; /target is the new system. The YAML quotes are doubled.
	# The same drivers again, for the case that the watcher did not run (running them twice changes nothing)
	ub_late 'curtin in-target -- apt-get purge -y flash-kernel'
	ub_late "sh $UB_RUN/target-watch.sh now"
	ub_late 'curtin in-target -- update-initramfs -u -k all'
}

ub_watcher() { # the script early-commands starts: drivers and the swap partition into /target; "now" skips the waits
	cat <<EOF
#!/bin/sh
# Perch: in the live system. 1) as soon as curtin has copied the system to /target, writes the drivers the Chromebook
# needs into the new system's configuration for dracut (Ubuntu 26.04's initramfs generator) and initramfs-tools: its
# first initramfs is made right after that, before the updates that may run out of memory. That includes the
# display drivers, which Ubuntu leaves out: a Chromebook's display driver that only starts once the system's own disk is
# mounted, seconds after the display's IOMMU, leaves the screen black (MT8183: "CMDQ execute command timeout"). 2) swaps on PERCH-SWAP
# again (curtin switches off the swap of a disk it partitions) and puts it into the new system's fstab once curtin
# has written that. Everything is idempotent.
n=0
[ "\$1" = now ] || while [ ! -e /target/etc/os-release ] && [ "\$n" -lt 72000 ]; do sleep 0.25; n=\$((n + 1)); done
[ -e /target/etc/os-release ] || exit 0
mkdir -p /target/etc/dracut.conf.d /target/etc/initramfs-tools
printf '%s\\n' 'hostonly="no"' 'force_drivers+=" $UB_DRIVERS "' 'add_drivers+=" $UB_DISPLAY "' > /target/etc/dracut.conf.d/90-perch.conf
for m in $UB_DRIVERS; do grep -qx "\$m" /target/etc/initramfs-tools/modules 2>/dev/null || echo "\$m" >> /target/etc/initramfs-tools/modules; done
[ -r $UB_RUN/swap.sh ] && { echo "perch: swap before: \$(grep -c '^/dev/' /proc/swaps) device(s)" > /dev/kmsg; sh $UB_RUN/swap.sh; echo "perch: swap after: \$(grep -c '^/dev/' /proc/swaps) device(s)" > /dev/kmsg; }
[ -n "$UB_SWAP_UUID" ] || exit 0
while [ "\$1" != now ] && ! grep -q '^[^#].*[[:space:]]/[[:space:]]' /target/etc/fstab 2>/dev/null && [ "\$n" -lt 72000 ]; do sleep 0.25; n=\$((n + 1)); done
grep -q '^[^#].*[[:space:]]/[[:space:]]' /target/etc/fstab 2>/dev/null || exit 0
grep -q 'PERCH-SWAP' /target/etc/fstab || printf '%s\\n' 'PARTUUID=$UB_SWAP_UUID none swap sw,pri=10,nofail 0 0 # PERCH-SWAP' >> /target/etc/fstab
exit 0
EOF
}

ub_late() { # COMMAND: one late-commands entry, a YAML single-quoted string
	printf "  - '%s'\n" "$(printf '%s' "$1" | sed "s/'/''/g")"
}

ub_addarg() { # ARGS WORD: ARGS with WORD before the "---" (an installer's own arguments follow it, as verbose_args finds)
	case " $1 " in
		*" --- "*) printf '%s\n' "$1" | sed "s#\(^\| \)--- *#\1$2 --- #; s/ *\$//";;
		*) echo "${1:+$1 }$2";;
	esac
}

ub_args() { # ARGS: with the autoinstall option added
	ub_addarg "$1" "subiquity.autoinstallpath=$UB_ARG"
}

ub_nopersistent() { # ARGS: with nopersistent added, unless the arguments already say persistent or nopersistent.
	# casper otherwise makes a "writable" partition of all the free space of the disk its media is on, which is
	# what Perch's disk has (the partition of the installer ISO is on it)
	case " $1 " in
		*" persistent "*|*" nopersistent "*) printf '%s\n' "$1";;
		*) ub_addarg "$1" nopersistent;;
	esac
}

ub_swap_uuid() { # DISK: sets UB_SWAP_UUID to the PARTUUID of its PERCH-SWAP partition (a Linux swap type), else empty
	UB_SWAP_UUID=""
	_us_n=$(si_node "$1")
	for _us_k in $(si_numbers "$1"); do
		[ "$(si_field "$_us_n" "$_us_k" -l)" = PERCH-SWAP ] || continue
		[ "$(si_field "$_us_n" "$_us_k" -t | tr a-f A-F)" = "$SI_TYPE_SWAP" ] || continue
		_us_u=$(si_field "$_us_n" "$_us_k" -u | tr A-F a-f)
		case $_us_u in ''|*[!0-9a-f-]*) continue;; esac
		UB_SWAP_UUID=$_us_u
	done
}

ub_prepare() { # the autoinstall file, packed and appended to INITRD, then ARGS: 1 when that failed (ARGS unchanged)
	_up_dir=$RUN/ubuntu
	rm -rf "$_up_dir"
	mkdir -p "$_up_dir/perch-ubuntu" || return 1
	ub_autoinstall "$UB_DISK" "$UB_START" "$UB_SIZE" $UB_PARTS > "$_up_dir/perch-ubuntu/autoinstall.yaml" || return 1
	ub_swap_uuid "$UB_DISK"
	ub_watcher > "$_up_dir/perch-ubuntu/target-watch.sh" || return 1
	# gzipped: the kernel unpacks the archives appended to the initramfs one after another
	( set -o pipefail; cd "$_up_dir" && find perch-ubuntu | cpio -o -H newc 2>>"$LOG" | gzip > ub-autoinstall.gz ) ||
		return 1
	add_initrd_files "$_up_dir/ub-autoinstall.gz" || return 1
	ARGS=$(ub_args "$ARGS")
}

ub_offer() { # FLAGS: for a casper (Ubuntu) installer; asks whether to install Ubuntu into the free space of a disk
	ARGS=$(ub_nopersistent "$ARGS")   # also with letter p: casper must never take the free space of the disk
	case "$1" in *p*) return 0;; esac
	if ! ub_free_space; then
		out "Ubuntu's installer will not be able to use the internal disk (it needs $((UB_MIN_GAP / 2097152)) GiB of unpartitioned space)."
		return 0
	fi
	out ""
	out "Install Ubuntu into the free space of /dev/$UB_DISK ($((UB_SIZE / 2097152)) GiB)? Its installer cannot choose this disk by itself here. Nothing already on the disk is changed."
	outn "Type yes, or press Enter to start Ubuntu without this: "
	read_choice ""
	[ "$CHOICE" = yes ] || { out "Ubuntu starts without this."; return 0; }
	log "ubuntu: autoinstall for $UB_DISK: free gap at sector $UB_START, $UB_SIZE sectors; partitions $UB_PARTS"
	if ub_prepare; then
		out "Ubuntu's installer gets the autoinstall file: /dev/$UB_DISK, free space from sector $UB_START."
		log "ubuntu: autoinstall added; args now: $ARGS"
	else
		out "Could not prepare the autoinstall file (see $LOG): Ubuntu starts without this."
		log "ubuntu: the autoinstall file could not be prepared"
	fi
	return 0
}
