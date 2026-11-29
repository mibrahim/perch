# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# The Perch bundle on the PERCH partition (design sections 2, 4 and 9): stage 1 of init loads and checks
# it, the settings file of the partition, and "mark successful" for a self-installed Perch. Sourced by
# init (stage 1, and stage 2 from the bundle). Functions here never write to the PERCH partition.
#
# Variables, set before sourcing to point them elsewhere (tests use plain directories and no-op mounts):
#   PF_RUN          run directory (init's RUN)
#   PF_MNT          where the PERCH partition is mounted read-only
#   PF_MOUNT_RO     command: mount device $1 read-only at directory $2
#   PF_UMOUNT       command: unmount directory $1
#   PF_COPIES       where the listed files of the bundle are copied (from the partition)
#   PF_BUNDLE       where the bundle's squashfs is mounted
#   PF_MOUNT_SQ     command: mount squashfs file $1 read-only at directory $2
#   PF_SHA          sha256sum
#   PF_CGPT         cgpt
#   PF_RELEASE      the file with this initramfs's version (first word = version)
#   PF_OWN_VERSION  this initramfs's version (default: first word of PF_RELEASE)
#   PF_LOG          log file ("" for none)
# Results: PF_LIST ("SHA256:NAME" words of the bundle's files), PF_CURRENT (the bundle's name),
# PF_REASON (why the bundle was not used), and $PF_RUN/settings (valid timeout= and default= lines).

PF_RUN=${PF_RUN:-${RUN:-/run/perch}}
PF_MNT=${PF_MNT:-$PF_RUN/pmnt}
PF_MOUNT_RO=${PF_MOUNT_RO:-mount -t vfat -o ro}
PF_UMOUNT=${PF_UMOUNT:-umount}
PF_COPIES=${PF_COPIES:-$PF_RUN/bundle.d}
PF_BUNDLE=${PF_BUNDLE:-$PF_RUN/bundle}
PF_MOUNT_SQ=${PF_MOUNT_SQ:-mount -t squashfs -o ro,loop}
PF_SHA=${PF_SHA:-sha256sum}
PF_CGPT=${PF_CGPT:-cgpt}
PF_RELEASE=${PF_RELEASE:-/etc/perch-release}
PF_BUNDLE_FILE=${PF_BUNDLE_FILE:-/etc/perch-bundle}  # the name of this build's bundle
if [ -z "$PF_OWN_VERSION" ]; then
	PF_OWN_VERSION=$(head -n 1 "$PF_RELEASE" 2>/dev/null | awk '{ print $1; exit }')
fi
PF_LOG=${PF_LOG:-}
PF_LIST=""
PF_CURRENT=""
PF_REASON=""

pf_log() { # to PF_LOG, with the uptime like init's log
	[ -n "$PF_LOG" ] || return 0
	echo "[$(cut -d' ' -f1 /proc/uptime 2>/dev/null)] $*" >> "$PF_LOG"
}

pf_fail() { # REASON: remembered and logged; returns 1
	PF_REASON=$1
	pf_log "Perch bundle not used: $1"
	return 1
}

pf_umount() { # the PERCH partition's mount point
	$PF_UMOUNT "$PF_MNT" >>"${PF_LOG:-/dev/null}" 2>&1
}

# A name that can be a file on the PERCH partition: letters, digits, . _ + - and no leading dot.
pf_name_ok() {
	case $1 in ""|.*|*[!A-Za-z0-9._+-]*) return 1;; esac
	return 0
}

# The name of the bundle that belongs to this Perch, whose version is VERSION. Two builds of one version
# have bundles of different names (tools-0.2.0.b1234abcd), so that an update from one to the other leaves
# the old bundle for the old kernel. Without a name of its own: tools-VERSION, as up to 0.1.8.
pf_own_bundle() { # VERSION
	_ob=$(head -n 1 "$PF_BUNDLE_FILE" 2>/dev/null)
	echo "${_ob:-tools-$1}"
}

# The manifest FILE, read into PF_LIST. Returns 1 when it is invalid or truncated: wrong first line,
# no "end" last line, no file lines, a line that is not "SHA256  NAME", or a NAME that is not a file name.
pf_manifest() {
	[ "$(head -n 1 "$1" 2>/dev/null)" = "perch-manifest 1" ] || return 1
	[ "$(tail -n 1 "$1" 2>/dev/null)" = end ] || return 1
	PF_LIST=""; PF_VERSION=""
	_pm_n=0; _pm_no=0
	while IFS= read -r _pm_l || [ -n "$_pm_l" ]; do
		_pm_no=$((_pm_no + 1))
		[ $_pm_no -eq 1 ] && continue
		case $_pm_l in
			end) break;;
			version\ [0-9]*) PF_VERSION=${_pm_l#version }; continue;;
		esac
		_pm_h=${_pm_l%%  *}
		_pm_f=${_pm_l#*  }
		[ "$_pm_h  $_pm_f" = "$_pm_l" ] || return 1
		[ ${#_pm_h} -eq 64 ] || return 1
		case $_pm_h in *[!0-9a-f]*) return 1;; esac
		pf_name_ok "$_pm_f" || return 1
		PF_LIST="$PF_LIST $_pm_h:$_pm_f"
		_pm_n=$((_pm_n + 1))
	done < "$1"
	[ $_pm_n -gt 0 ]
}

# The partition's perch/settings.txt -> $PF_RUN/settings: only valid timeout= and default= lines.
pf_settings() {
	rm -f "$PF_RUN/settings"
	[ -f "$PF_MNT/perch/settings.txt" ] || return 0
	while IFS= read -r _ps_l || [ -n "$_ps_l" ]; do
		case $_ps_l in ""|\#*) continue;; esac
		case $_ps_l in *=*) ;; *) continue;; esac
		_ps_k=$(echo "${_ps_l%%=*}" | tr -d ' \t\r')
		_ps_v=$(echo "${_ps_l#*=}" | tr -d ' \t\r')
		# timeout: seconds. default: last, or a system's PARTUUID. last: the PARTUUID of the system started last.
		_ps_ok=0
		case $_ps_k in
			timeout) case $_ps_v in ""|*[!0-9]*) ;; *) _ps_ok=1;; esac;;
			default) case $_ps_v in last) _ps_ok=1;; ""|*[!0-9a-f-]*) ;; *) _ps_ok=1;; esac;;
			last) case $_ps_v in ""|*[!0-9a-f-]*) ;; *) _ps_ok=1;; esac;;
			*) continue;;
		esac
		[ $_ps_ok = 1 ] || { pf_log "settings: $_ps_k=$_ps_v ignored"; continue; }
		echo "$_ps_k=$_ps_v" >> "$PF_RUN/settings"
	done < "$PF_MNT/perch/settings.txt"
	return 0
}

# Stage 1: checks and mounts the bundle of the PERCH partition DEV (a device). The bundle is the one named
# by perch/tools-<own version>.manifest when that exists, else by perch/current (design section 9).
# On success: the squashfs is mounted at PF_BUNDLE (it has perch.sh), PF_LIST and PF_CURRENT are set,
# the settings are in $PF_RUN/settings, and nothing of the partition stays mounted. On failure PF_REASON
# says why (also logged) and nothing stays mounted. Returns 1 on failure.
pf_load() { # DEV
	PF_REASON=""; PF_LIST=""; PF_CURRENT=""
	rm -f "$PF_RUN/settings"
	mkdir -p "$PF_MNT"
	$PF_MOUNT_RO "$1" "$PF_MNT" >>"${PF_LOG:-/dev/null}" 2>&1 || { pf_fail "cannot mount PERCH"; return 1; }
	pf_settings
	if [ -n "$PF_OWN_VERSION" ] && [ -f "$PF_MNT/perch/$(pf_own_bundle "$PF_OWN_VERSION").manifest" ]; then
		_pl_cur=$(pf_own_bundle "$PF_OWN_VERSION")
	else
		_pl_cur=$(head -n 1 "$PF_MNT/perch/current" 2>/dev/null | tr -d ' \t\r')
	fi
	pf_name_ok "$_pl_cur" || { pf_umount; pf_fail "no bundle named in perch/current"; return 1; }
	_pl_man=$PF_MNT/perch/$_pl_cur.manifest
	[ -f "$_pl_man" ] || { pf_umount; pf_fail "manifest missing: $_pl_cur.manifest"; return 1; }
	pf_manifest "$_pl_man" || { pf_umount; pf_fail "manifest invalid or truncated: $_pl_cur.manifest"; return 1; }
	case " $PF_LIST " in
		*":$_pl_cur.sqfs "*) ;;
		*) pf_umount; pf_fail "manifest does not list $_pl_cur.sqfs"; return 1;;
	esac
	rm -f "$PF_COPIES"/* 2>/dev/null
	mkdir -p "$PF_COPIES"
	for _pl_t in $PF_LIST; do
		_pl_f=${_pl_t#*:}
		[ -f "$PF_MNT/perch/$_pl_f" ] || { pf_umount; pf_fail "file missing: $_pl_f"; return 1; }
		cp "$PF_MNT/perch/$_pl_f" "$PF_COPIES/$_pl_f" >>"${PF_LOG:-/dev/null}" 2>&1 \
			|| { pf_umount; pf_fail "cannot copy $_pl_f"; return 1; }
	done
	pf_umount || { pf_fail "cannot unmount PERCH"; return 1; }
	# the copies are checked, not the partition: nothing is read from PERCH any more
	for _pl_t in $PF_LIST; do
		_pl_h=${_pl_t%%:*}; _pl_f=${_pl_t#*:}
		_pl_got=$($PF_SHA "$PF_COPIES/$_pl_f" 2>>"${PF_LOG:-/dev/null}" | cut -d' ' -f1)
		[ "$_pl_got" = "$_pl_h" ] || { pf_fail "checksum mismatch: $_pl_f"; return 1; }
	done
	mkdir -p "$PF_BUNDLE"
	$PF_MOUNT_SQ "$PF_COPIES/$_pl_cur.sqfs" "$PF_BUNDLE" >>"${PF_LOG:-/dev/null}" 2>&1 \
		|| { pf_fail "squashfs mount failed"; return 1; }
	if [ ! -f "$PF_BUNDLE/perch.sh" ]; then
		$PF_UMOUNT "$PF_BUNDLE" >>"${PF_LOG:-/dev/null}" 2>&1
		pf_fail "bundle has no perch.sh"
		return 1
	fi
	PF_CURRENT=$_pl_cur
	pf_log "bundle $_pl_cur mounted at $PF_BUNDLE"
	return 0
}

# Self-installed Perch, called once the menu is ready, for its own kernel partition (partition NUM of DISK,
# ATTRS as kpart_attrs prints them). When it is not successful, or has priority 0, it becomes the successful
# first choice (priority 2, tries 0), and the other Perch kernel partition goes behind it (priority 1) if that
# one is successful. The priorities are fixed values, never copied from the disk: the firmware sets priority 0
# when it spends the last try, before Perch runs. Returns 1 if cgpt cannot set our own flags.
pf_mark_successful() { # DISK NUM ATTRS; sets PF_PROMOTED=1 when it changed our own flags
	PF_PROMOTED=""
	case "$3" in *"priority 0,"*|*"successful 0"*) ;; *) return 0;; esac
	if ! $PF_CGPT add -i "$2" -P 2 -T 0 -S 1 "/dev/$1" >>"${PF_LOG:-/dev/null}" 2>&1; then
		pf_log "could not mark partition $2 of $1 successful"
		return 1
	fi
	pf_log "marked successful: partition $2 of $1 ($3 before)"
	PF_PROMOTED=1
	for _pm_l in PERCH-KERN-A PERCH-KERN-B; do
		_pm_n=$($PF_CGPT find -1 -n -l $_pm_l "/dev/$1" 2>/dev/null)
		[ -n "$_pm_n" ] && [ "$_pm_n" != "$2" ] || continue
		[ "$($PF_CGPT show -i "$_pm_n" -S "/dev/$1" 2>/dev/null)" = 1 ] || continue
		$PF_CGPT add -i "$_pm_n" -P 1 "/dev/$1" >>"${PF_LOG:-/dev/null}" 2>&1 ||
			pf_log "could not move partition $_pm_n of $1 behind partition $2"
	done
	return 0
}
