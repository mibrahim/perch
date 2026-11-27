# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# Device-tree helpers for init (sourced; defines functions only). Uses BusyBox ash and the tools
# dtc, fdtget and fdtput (device-tree-compiler). Nothing here touches the running system.
#
#   board_compats                 print this board's compatible strings, one per line, most specific
#                                 first (${PERCH_COMPAT_FILE:-/proc/device-tree/compatible})
#   dtb_rank FILE                 if FILE is a DTB for this board, print the index of the first board
#                                 compatible that FILE's root compatible also has, return 0; else 1.
#                                 With several board compatibles the last one (the SoC) never counts.
#   merge_firmware_dtb OWN FW OUT write OUT = OWN with memory nodes, /reserved-memory and /firmware
#                                 taken from (or merged with) FW; return 0, or non-zero and no OUT.

board_compats() {
	_bc_f=${PERCH_COMPAT_FILE:-/proc/device-tree/compatible}
	[ -r "$_bc_f" ] || return 1
	tr '\0' '\n' < "$_bc_f" 2>/dev/null | sed -n '/./p'
}

dtb_rank() { # FILE
	_dr_want=$(fdtget -t s "$1" / compatible 2>/dev/null) || return 1
	_dr_board=$(board_compats) || return 1
	# entries never contain whitespace or glob characters; set -f keeps the words literal anyway
	set -f
	_dr_count=0
	for _dr_e in $_dr_board; do _dr_count=$((_dr_count + 1)); done
	_dr_i=0
	for _dr_e in $_dr_board; do
		[ "$_dr_count" -gt 1 ] && [ "$_dr_i" -eq $((_dr_count - 1)) ] && break
		for _dr_w in $_dr_want; do
			[ "$_dr_w" = "$_dr_e" ] && { set +f; echo "$_dr_i"; return 0; }
		done
		_dr_i=$((_dr_i + 1))
	done
	set +f
	return 1
}

# Is the node name a memory node: "memory" or "memory@<unit address>"?
_fdt_is_memory() {
	case $1 in memory|memory@*) return 0;; esac
	return 1
}

# Node path of child $2 below path $1, into _fdt_cpath (root "/" has no extra slash).
_fdt_join() {
	if [ "$1" = / ]; then _fdt_cpath="/$2"; else _fdt_cpath="$1/$2"; fi
}

# Copy node $3 of FW (file) into OUT (file) at the same path, merged: the properties of FW's node
# are written into OUT's (phandle and linux,phandle are never copied), then each child is merged the
# same way. Nodes OUT already has keep their other properties and children. Not for "/".
_fdt_merge_node() { # FW OUT PATH
	_fmn_kids=$(fdtget -l "$1" "$3") || return 1
	fdtput -c -p "$2" "$3" || return 1
	_fmn_props=$(fdtget -p "$1" "$3") || return 1
	for _fmn_p in $_fmn_props; do
		case $_fmn_p in phandle|linux,phandle) continue;; esac
		_fmn_v=$(fdtget -t bx "$1" "$3" "$_fmn_p") || return 1
		# $_fmn_v is unquoted on purpose: one argument per byte; an empty property has none
		fdtput -t bx "$2" "$3" "$_fmn_p" $_fmn_v || return 1
	done
	for _fmn_c in $_fmn_kids; do
		_fdt_join "$3" "$_fmn_c"
		_fdt_merge_node "$1" "$2" "$_fdt_cpath" || return 1
	done
	return 0
}

# Merge FW into the working copy OUT (both DTB files; OUT is a copy of OWN).
_fdt_merge_into() { # FW OUT
	_fmi_fw_kids=$(fdtget -l "$1" /) || return 1
	_fmi_mem=""
	for _fmi_n in $_fmi_fw_kids; do
		_fdt_is_memory "$_fmi_n" && _fmi_mem="$_fmi_mem $_fmi_n"
	done
	if [ -n "$_fmi_mem" ]; then
		# FW has memory: every memory node of OWN goes, FW's come in their place
		_fmi_own_kids=$(fdtget -l "$2" /) || return 1
		for _fmi_n in $_fmi_own_kids; do
			if _fdt_is_memory "$_fmi_n"; then fdtput -r "$2" "/$_fmi_n" || return 1; fi
		done
		for _fmi_n in $_fmi_mem; do
			_fdt_merge_node "$1" "$2" "/$_fmi_n" || return 1
		done
	fi
	if fdtget -l "$1" /reserved-memory >/dev/null 2>&1; then
		_fdt_merge_node "$1" "$2" /reserved-memory || return 1
	fi
	if fdtget -l "$1" /firmware >/dev/null 2>&1; then
		_fdt_merge_node "$1" "$2" /firmware || return 1
	fi
	return 0
}

# Rewrite a device tree without padding or "no-op" tokens. The running kernel leaves such tokens in
# /sys/firmware/fdt (where it removes the rng-seed), and "fdtget -l" cannot list a tree with them.
_fdt_clean() { # IN OUT
	dtc -q -I dtb -O dtb -o "$2" "$1" >/dev/null 2>&1
}

merge_firmware_dtb() { # OWN FW OUT
	[ $# -eq 3 ] || { echo "merge_firmware_dtb: usage: OWN FW OUT" >&2; return 1; }
	_mfd_own=$1 _mfd_fw=$2 _mfd_out=$3
	if [ "$_mfd_out" = "$_mfd_own" ] || [ "$_mfd_out" = "$_mfd_fw" ]; then
		echo "merge_firmware_dtb: OUT must not be OWN or FW" >&2
		return 1
	fi
	_mfd_tmp="$_mfd_out.tmp.$$"
	_mfd_fwc="$_mfd_out.fw.$$"
	rm -f "$_mfd_out" "$_mfd_tmp" "$_mfd_fwc"
	_fdt_clean "$_mfd_fw" "$_mfd_fwc" || { rm -f "$_mfd_fwc"; echo "merge_firmware_dtb: bad DTB $_mfd_fw" >&2; return 1; }
	if ! _fdt_clean "$_mfd_own" "$_mfd_tmp"; then
		rm -f "$_mfd_tmp" "$_mfd_fwc"
		echo "merge_firmware_dtb: bad DTB $_mfd_own" >&2
		return 1
	fi
	if ! _fdt_merge_into "$_mfd_fwc" "$_mfd_tmp"; then
		rm -f "$_mfd_tmp" "$_mfd_fwc" "$_mfd_out"
		echo "merge_firmware_dtb: merge failed" >&2
		return 1
	fi
	rm -f "$_mfd_fwc"
	if ! mv "$_mfd_tmp" "$_mfd_out"; then
		rm -f "$_mfd_tmp" "$_mfd_out"
		echo "merge_firmware_dtb: cannot write $_mfd_out" >&2
		return 1
	fi
	return 0
}
