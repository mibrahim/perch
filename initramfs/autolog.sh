#!/bin/sh
# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# Saves what the kernel knows to the PERCH partition by itself, without a key press, for a Perch whose
# screen may stay black (kernel command line "perch.autolog=5,20,60": the seconds after start). The
# files are perch/logs/auto-NNNN-tSS.txt, one number per start, the newest 8 starts kept; fewer when
# the partition has little room (16 MiB on the "lite" stick), so that room stays for Perch's own logs.
#
#   autolog.sh SECONDS[,SECONDS...] PARTUUID-of-Perch's-kernel-partition
#
# Only the PERCH partition on the disk Perch started from is ever written. While init says so (the
# directory $RUN/autolog.hold) nothing is mounted: init and the installer mount PERCH read-only at
# times, and no write may be under way when another kernel is started. $RUN/autolog.lock tells init
# that a write is under way.

RUN=${PERCH_RUN:-/run/perch}
SYS=${AL_SYS:-/sys}
PROC=${AL_PROC:-/proc}
DEV=${AL_DEV:-/dev}
MNT=${AL_MNT:-$RUN/autolog-mnt}
MOUNT=${AL_MOUNT:-mount -t vfat -o rw,noatime}
UMOUNT=${AL_UMOUNT:-umount}
KEEP=8
ROOM=${AL_ROOM:-4096}  # KiB that stay free after a snapshot, while older starts can be removed for it
LATE=${AL_LATE:-90}   # how long after its time a snapshot is still tried

uptime_s() { cut -d. -f1 "$PROC/uptime"; }

show() { # FILE...: each with its name; files that cannot be read are left out
	for _s_f in "$@"; do
		[ -f "$_s_f" ] || continue
		_s_v=$(tr '\0' ' ' < "$_s_f" 2>/dev/null) || continue
		printf '%s: %s\n' "$_s_f" "$_s_v"
	done
}

snapshot() { # everything that helps to explain a black screen, the kernel log last
	echo "== perch autolog: $(cat /etc/perch-release 2>/dev/null), kernel $(uname -r), uptime $(cat "$PROC/uptime")"
	echo "== cmdline"; cat "$PROC/cmdline"
	echo "== /proc/fb"; cat "$PROC/fb"
	echo "== graphics"; ls -l "$SYS/class/graphics" "$SYS/class/drm" 2>&1
	for f in "$SYS"/class/graphics/fb*; do show "$f/name" "$f/modes" "$f/virtual_size" "$f/bits_per_pixel" "$f/stride"; done
	# the pixel format: the menu program asks the kernel (it is in the bundle, so not in the first moments)
	_sn_gui=${AL_GUI:-$RUN/bundle/bin/perch-gui}
	if [ -x "$_sn_gui" ]; then "$_sn_gui" --fbinfo 2>&1; else echo "(no menu program yet to ask for the pixel format)"; fi
	for c in "$SYS"/class/drm/card*-*; do show "$c/status" "$c/enabled" "$c/modes"; done
	for b in "$SYS"/class/backlight/*; do show "$b/brightness" "$b/actual_brightness" "$b/max_brightness" "$b/bl_power"; done
	echo "== coreboot bus"; ls -l "$SYS/bus/coreboot/devices" 2>&1
	for c in "$SYS"/bus/coreboot/devices/*; do show "$c/modalias"; done
	echo "== the firmware's nodes in the device tree (bytes in hex)"
	for f in "$PROC/device-tree/#address-cells" "$PROC/device-tree/#size-cells"; do
		echo "$f: $(od -A n -t x1 "$f" 2>/dev/null | tr -d '\n')"
	done
	find "$PROC/device-tree/firmware/" 2>/dev/null | while read -r f; do
		if [ -f "$f" ]; then echo "$f: $(od -A n -t x1 "$f" | tr -d '\n')"; else echo "$f"; fi
	done
	echo "== firmware log ($SYS/firmware/log)"
	if [ -r "$SYS/firmware/log" ]; then tail -c 262144 "$SYS/firmware/log"; echo; else echo "(none)"; fi
	echo "== platform devices and their drivers"
	for d in "$SYS"/bus/platform/devices/*; do
		drv=$(readlink "$d/driver" 2>/dev/null)
		echo "${d##*/} ${drv##*/}"
	done
	echo "== deferred probes"; cat "$SYS/kernel/debug/devices_deferred" 2>/dev/null
	echo "== input"; cat "$SYS"/class/input/input*/name 2>/dev/null
	echo "== usb"; cat "$SYS"/bus/usb/devices/*/product 2>/dev/null
	echo "== partitions"; cat "$PROC/partitions"
	echo "== iomem"; cat "$PROC/iomem"
	echo "== power domains"; cat "$SYS/kernel/debug/pm_genpd/pm_genpd_summary" 2>/dev/null
	echo "== regulators"; cat "$SYS/kernel/debug/regulator/regulator_summary" 2>/dev/null
	# no clock summary: it reads the registers of every clock gate, and a gate of a block whose power is
	# off can stop a MediaTek SoC
	echo "== dmesg"; dmesg
}

perch_dev() { # KPART: the PERCH partition (its name) on the disk that holds this kernel partition
	for s in "$SYS"/class/block/*; do
		[ -e "$s/partition" ] || continue
		[ "$(blkid -s PARTUUID -o value "$DEV/${s##*/}" 2>/dev/null | tr 'A-F' 'a-f')" = "$1" ] || continue
		disk=$(basename "$(readlink -f "$s/..")")
		for u in "$SYS/class/block/$disk"/*/uevent; do
			grep -q '^PARTNAME=PERCH$' "$u" 2>/dev/null && { basename "$(dirname "$u")"; return 0; }
		done
	done
	return 1
}

next_number() { # DIR: one more than the highest auto-NNNN there, as NNNN
	_nn=0
	for f in "$1"/auto-*; do
		n=${f##*/auto-}; n=${n%%-*}
		case $n in ""|*[!0-9]*) continue;; esac
		n=${n#"${n%%[!0]*}"}; n=${n:-0}
		[ "$n" -gt "$_nn" ] && _nn=$n
	done
	printf '%04d' $((_nn + 1))
}

prune() { # DIR NNNN: removes the files of starts older than the newest $KEEP
	_pr_new=${2#"${2%%[!0]*}"}
	for f in "$1"/auto-*; do
		n=${f##*/auto-}; n=${n%%-*}
		case $n in ""|*[!0-9]*) continue;; esac
		n=${n#"${n%%[!0]*}"}; n=${n:-0}
		[ "$n" -gt $((_pr_new - KEEP)) ] || rm -f "$f"
	done
}

free_kb() { # DIR: KiB free on its filesystem
	${AL_DF:-df -k} "$1" 2>/dev/null | awk 'END { print $(NF - 2) }'
}

drop_oldest() { # DIR NNNN: removes the files of the oldest start there that is not NNNN; false when none
	_do_low=""
	for f in "$1"/auto-*; do
		n=${f##*/auto-}; n=${n%%-*}
		case $n in ""|*[!0-9]*) continue;; esac
		[ "$n" = "$2" ] && continue
		if [ -z "$_do_low" ] || [ "$n" \< "$_do_low" ]; then _do_low=$n; fi
	done
	[ -n "$_do_low" ] && rm -f "$1/auto-$_do_low"-*
}

make_room() { # DIR NNNN BYTES: older starts go until BYTES fit with $ROOM to spare; false if BYTES do not fit
	_mr_need=$(($3 / 1024 + 1))
	while _mr_free=$(free_kb "$1"); [ -n "$_mr_free" ] && [ "$_mr_free" -lt $((_mr_need + ROOM)) ]; do
		drop_oldest "$1" "$2" || break
	done
	[ -z "$_mr_free" ] || [ "$_mr_free" -ge $_mr_need ]
}

NUMBER=""
# Returns 0 when saved, 2 while init holds the partition, else 1. The lock is taken before the hold is
# looked at, and init sets the hold before it looks at the lock: one of the two always waits.
save() { # SECONDS DEV FILE: writes FILE to PERCH as this start's snapshot of that time
	mkdir "$RUN/autolog.lock" 2>/dev/null || return 1
	if [ -d "$RUN/autolog.hold" ]; then rmdir "$RUN/autolog.lock"; return 2; fi
	_sv_ok=1
	mkdir -p "$MNT"
	if $MOUNT "$DEV/$2" "$MNT"; then
		mkdir -p "$MNT/perch/logs"
		[ -n "$NUMBER" ] || NUMBER=$(next_number "$MNT/perch/logs")
		prune "$MNT/perch/logs" "$NUMBER"
		_sv_f=$MNT/perch/logs/auto-$NUMBER-t$1.txt
		if make_room "$MNT/perch/logs" "$NUMBER" "$(wc -c < "$3")"; then
			if cp "$3" "$_sv_f"; then _sv_ok=0; else rm -f "$_sv_f"; fi
		else
			echo "autolog: no room on PERCH"
		fi
		sync
		_sv_n=0
		until $UMOUNT "$MNT"; do _sv_n=$((_sv_n + 1)); [ $_sv_n -ge 20 ] && break; sleep 1; done
	fi
	rmdir "$RUN/autolog.lock"
	return $_sv_ok
}

main() { # TIMES KPART
	[ -n "$2" ] || { echo "autolog: no perch.kpart on the command line"; return 1; }
	mkdir -p "$RUN"
	for t in $(echo "$1" | tr ',' ' '); do
		case $t in ""|*[!0-9]*) continue;; esac
		while [ "$(uptime_s)" -lt "$t" ]; do sleep 1; done
		snapshot > "$RUN/autolog.snap" 2>&1
		tries=0
		while :; do
			got=1
			if dev=$(perch_dev "$2"); then save "$t" "$dev" "$RUN/autolog.snap"; got=$?; fi
			[ $got = 0 ] && { echo "autolog: t=$t saved to $dev as auto-$NUMBER-t$t.txt"; break; }
			[ $got = 2 ] || tries=$((tries + 1))  # held: wait as long as that takes
			[ $tries -ge "$LATE" ] && { echo "autolog: t=$t not saved"; break; }
			sleep 1
		done
	done
}

[ -n "$AL_SOURCE_ONLY" ] || main "$@"
