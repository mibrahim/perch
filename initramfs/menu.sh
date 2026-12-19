# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# The menu (design sections 8 to 10): the items of the drive groups, the submenus, the More and Settings
# pages, the Information screen and the model of the graphical menu. Sourced by init (stage 1, and stage 2
# from the bundle). It reads the entries that scan() wrote ($RUN/e/N, see add_entry in init) and writes
# $RUN/items and $RUN/ikeys; it talks to the consoles only through init's out, outn and read_choice.
#
# An entry has these fields besides TITLE etc.: SHORT (the title without "[where]"), KEY ("sys:PART" for an
# installed system, PART holds its root; "inst:PART" for an installer's filesystem; "" for the hidden kinds:
# kernel partitions and Perch itself), DRV (internal | sd | usb:DISK | builtin), ROOTP, ROOTID (the root
# partition and its PARTUUID), PNUM (its partition number). MENU is the innermost submenu (0 for none).
#
# $RUN/items: one line per item, in display order (internal, SD card, USB sticks, built in), tab separated:
#   heading  default-entry-number  submenu-id (0: none)  entries  name  detail  kind (sys|inst)  root-partuuid
# ("-" for none). The default entry's number is the item's key on the main page.
#
# Variables set here: HAVE_SYS (1 when an installed system exists), DEF_N and DEF_NAME (the default entry),
# WAIT_SECS (the countdown, 0 = off), OFFER_KIND and OFFER_LABEL (install, update, repair or reinstall), RESCUE_N (the
# bundled ISO's rescue entry), MORE_ID and SET_ID (the More and Settings pages, submenu ids).

# ------------------------------------------------------------------ names and drives
sys_name() { # MOUNT TITLE: "Debian 13" from the root's /etc/os-release (NAME without " GNU/Linux", VERSION_ID), else TITLE
	_sn_n=$(sed -n 's/^NAME=//p' "$1/etc/os-release" 2>/dev/null | head -n 1 | tr -d "\"'" | sed 's/ GNU\/Linux$//')
	_sn_v=$(sed -n 's/^VERSION_ID=//p' "$1/etc/os-release" 2>/dev/null | head -n 1 | tr -d "\"'")
	if [ -n "$_sn_n" ]; then echo "$_sn_n${_sn_v:+ $_sn_v}"; else echo "$2"; fi
}

iso_volume() { # PART: the volume label of the ISO filesystem on that partition, if it has one
	blkid -s LABEL -o value "/dev/$1" 2>/dev/null | head -n 1
}

# MOUNT (MNT/PART): "Install Debian 13" from the ISO's .disk/info ("Debian GNU/Linux 13.0.0 ..."); without one
# "Install" and the ISO's volume label, else "Install ISO"
inst_name() {
	_in=$(head -n 1 "$1/.disk/info" 2>/dev/null)
	_in_d=$(echo "$_in" | sed 's/ GNU\/Linux//; s/[- ].*//')
	_in_v=$(echo "$_in" | sed -n 's/^[^0-9]*\([0-9][0-9.]*[0-9]\).*/\1/p')
	[ -n "$_in_d" ] || { _in_l=$(iso_volume "${1##*/}"); echo "Install ${_in_l:-ISO}"; return; }
	case $_in_d in Debian) _in_v=${_in_v%%.*};; *) _in_v=$(echo "$_in_v" | cut -d. -f1,2);; esac
	echo "Install $_in_d${_in_v:+ $_in_v}"
}

# MOUNT: "Debian 13.8.0 netinst", "Ubuntu 26.04.1" from the first line of .disk/info; without one the volume label
iso_label() {
	_il=$(head -n 1 "$1/.disk/info" 2>/dev/null)
	case $_il in *NETINST*) _il_k=" netinst";; *) _il_k="";; esac
	_il=$(printf '%s\n' "$_il" | sed 's/ - .*//; s/ *"[^"]*"//g; s/ GNU\/Linux//; s/ LTS//; s/ *$//')
	[ -n "$_il" ] || _il=$(iso_volume "${1##*/}")
	echo "${_il:-ISO}$_il_k"
}

# a GRUB title without its submenu chain and "..." decoration: the last part
leaf_name() { # TEXT: sets LEAF
	LEAF=${1##* > }
	LEAF=${LEAF#... }
	LEAF=${LEAF% ...}
}

# the drive of a partition or disk: internal, sd (an SD card) or usb:DISK (a USB stick), by its sysfs path
# the disk a partition is on (a whole disk: itself)
disk_of() { # DEV
	_dk_dev=$(readlink -f "$SYSBLK/$1" 2>/dev/null)
	[ -e "$SYSBLK/$1/partition" ] && _dk_dev=$(dirname "$_dk_dev")
	basename "$_dk_dev"
}

drive_of() {
	_dv_dev=$(readlink -f "$SYSBLK/$1" 2>/dev/null)
	[ -e "$SYSBLK/$1/partition" ] && _dv_dev=$(dirname "$_dv_dev")
	_dv_disk=$(basename "$_dv_dev")
	case $_dv_dev in */usb*) echo "usb:$_dv_disk"; return;; esac
	case $_dv_disk in mmcblk*) [ "$(cat "$SYSBLK/$_dv_disk/device/type" 2>/dev/null)" = SD ] && { echo sd; return; };; esac
	echo internal
}

# the heading of a drive group
group_heading() { # DRV
	case $1 in
	internal) echo "Internal storage";;
	sd) echo "SD card";;
	builtin) echo "Built in";;
	usb:*)
		_gh_d=${1#usb:}
		_gh_m=$(cat "$SYSBLK/$_gh_d/device/vendor" "$SYSBLK/$_gh_d/device/model" 2>/dev/null | tr '\n' ' ' | tr -s ' ' | sed 's/^ //; s/ $//')
		_gh_s=$(cat "$SYSBLK/$_gh_d/size" 2>/dev/null)
		echo "USB stick (${_gh_m:+$_gh_m }$(( (${_gh_s:-0} + 976562) / 1953125 )) GB)";;
	esac
}

drive_word() { # DRV
	case $1 in internal) echo "internal disk";; sd) echo "SD card";; usb:*) echo "USB stick";; *) echo "bundled";; esac
}

# the partition of the root filesystem that an entry boots: its root= argument, else PART (or the partition
# whose fstab mounts PART's /boot)
root_of() { # PART ARGS
	_ro_m=$(root_mount_for "$2")
	if [ -n "$_ro_m" ]; then echo "${_ro_m##*/}"; else root_part_for "$1" "$MNT/$1"; fi
}

# the outermost submenu around MENU that lies directly in the main page or in STOP (an item's submenu): TOP
top_of() { # MENU STOP
	TOP=$1
	while read_menu "$TOP" && [ "$M_PARENT" != 0 ] && [ "$M_PARENT" != "$2" ]; do TOP=$M_PARENT; done
}

set_menu() { # ENTRY MENU: the MENU field of entry file $RUN/e/ENTRY
	sed "s/^MENU=.*/MENU=$2/" "$RUN/e/$1" > "$RUN/e/$1.new" && mv "$RUN/e/$1.new" "$RUN/e/$1"
}

# ------------------------------------------------------------------ items
# The items, from the entries: one per installed system and per installer filesystem, in the order of the
# drive groups. An item with more than one entry gets a submenu holding all its entries; the GRUB submenus
# of its entries move below that submenu. Then the defaults, the countdown and the More and Settings pages.
group_items() {
	: > $RUN/ikeys
	RESCUE_N=""
	gi_k=0
	while [ $gi_k -lt $NENT ]; do
		gi_k=$((gi_k + 1)); . "$RUN/e/$gi_k"
		[ -n "$KEY" ] && echo "$gi_k $KEY" >> $RUN/ikeys
	done
	: > $RUN/items.tmp
	for gi_key in $(awk '!seen[$2]++ { print $2 }' $RUN/ikeys); do
		gi_list=$(awk -v key="$gi_key" '$2 == key { printf "%s ", $1 }' $RUN/ikeys)
		set -- $gi_list; gi_cnt=$#; gi_def=$1
		. "$RUN/e/$gi_def"; gi_drv=$DRV; gi_rid=$ROOTID; gi_num=$PNUM
		case $gi_key in
		sys:*) gi_kind=sys; gi_name=$(sys_name "$MNT/$ROOTP" "$SHORT");;
		*) gi_kind=inst; gi_name=$(inst_name "$MNT/$ROOTP")
			case $gi_name in "Install Debian"*)
				for gi_e in $gi_list; do . "$RUN/e/$gi_e"
					[ "$SHORT" = "Graphical install" ] && { gi_def=$gi_e; break; }
				done;;
			esac
			for gi_e in $gi_list; do . "$RUN/e/$gi_e"
				case $SHORT in *"Graphical rescue mode") [ "$DRV" = builtin ] && [ -z "$RESCUE_N" ] && RESCUE_N=$gi_e;; esac
			done
			gi_label=$(iso_label "$MNT/$ROOTP")
			case $gi_drv in usb:*) gi_name="$gi_name (USB stick)";; sd) gi_name="$gi_name (SD card)";; esac;;
		esac
		gi_sub=0
		if [ $gi_cnt -gt 1 ]; then
			NMENU=$((NMENU + 1)); gi_sub=$NMENU
			eval "MP_$gi_sub=0 MW_$gi_sub= MN_$gi_sub=\$gi_name"
			for gi_e in $gi_list; do . "$RUN/e/$gi_e"
				if [ "$MENU" = 0 ]; then set_menu "$gi_e" "$gi_sub"
				else top_of "$MENU" "$gi_sub"; eval "MP_$TOP=$gi_sub"; fi
			done
		fi
		case $gi_drv in
			internal) gi_rank=1; gi_where="internal storage";;
			sd) gi_rank=2; gi_where="SD card";;
			usb:*) gi_rank=3; gi_where="USB stick";;
			*) gi_rank=4; gi_where="";;
		esac
		# the detail line: what it is, where, and for a system the default entry's kernel
		. "$RUN/e/$gi_def"
		case $gi_kind:$gi_drv in
			inst:builtin) gi_det="$gi_label ISO, built in";;
			inst:*) gi_det="$gi_label ISO on $gi_where";;
			*) gi_det="$gi_name on $gi_where";;
		esac
		[ -n "$gi_num" ] && gi_det="$gi_det, partition $gi_num"
		gi_kern=${KERNEL##*/}
		case $gi_kind:$gi_kern in sys:*-[0-9]*) gi_det="$gi_det, kernel ${gi_kern#*-}";; esac
		printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$gi_rank" "$(group_heading "$gi_drv")" "$gi_def" "$gi_sub" \
			"$gi_cnt" "$gi_name" "$gi_det" "$gi_kind" "${gi_rid:--}" >> $RUN/items.tmp
	done
	: > $RUN/items
	for gi_r in 1 2 3 4; do awk -F'\t' -v r=$gi_r '$1 == r' $RUN/items.tmp; done | cut -f2- >> $RUN/items
	rm -f $RUN/items.tmp
	NMENU=$((NMENU + 1)); MORE_ID=$NMENU; eval "MP_$MORE_ID=0 MW_$MORE_ID= MN_$MORE_ID=More"
	NMENU=$((NMENU + 1)); SET_ID=$NMENU; eval "MP_$SET_ID=$MORE_ID MW_$SET_ID= MN_$SET_ID=Settings"
	HAVE_SYS=$(awk -F'\t' '$7 == "sys" { n++ } END { print n + 0 }' $RUN/items)
	offer_set
	menu_settings
	return 0
}

# install_offer (selfinstall.sh) once per scan: install, update OLD NEW DISK, repair DISK, reinstall, nothing
offer_set() {
	OFFER_KIND=""; OFFER_LABEL=""
	[ "$INSTALLED" = 0 ] && have_fn install_offer || return 0
	set -- $(install_offer 2>/dev/null)
	case $1 in
	install) OFFER_KIND=install; OFFER_LABEL="Install Perch to this Chromebook";;
	update) OFFER_KIND=update; OFFER_LABEL="Update Perch on this Chromebook ($2 -> $3)"
		[ "$2" != "$3" ] || OFFER_LABEL="Update Perch on this Chromebook ($3, another build)";;
	repair) OFFER_KIND=repair; OFFER_LABEL="Repair Perch on this Chromebook";;
	reinstall) OFFER_KIND=reinstall; OFFER_LABEL="Erase and reinstall Perch (erases the internal disk)";;
	esac
}

# ------------------------------------------------------------------ settings and the default
# A setting from $RUN/settings (the copy of the PERCH partition's settings.txt), or nothing.
setting() { # KEY
	sed -n "s/^$1=//p" $RUN/settings 2>/dev/null | tail -n 1
}

# The countdown of the menu: perch.timeout, else the settings' timeout, else 5 seconds; 0 is off.
countdown_setup() {
	WAIT_SECS=${CMD_TIMEOUT:-$(setting timeout)}
	WAIT_SECS=${WAIT_SECS:-5}
}

# The default entry: perch.default (an entry number), else default= (last: the last started system, or the
# system whose root has that PARTUUID), else the first installed system.
resolve_default() {
	DEF_N=""
	case $CMD_DEFAULT in ""|*[!0-9]*) ;; *) [ $CMD_DEFAULT -ge 1 ] && [ $CMD_DEFAULT -le $NENT ] && DEF_N=$CMD_DEFAULT;; esac
	if [ -z "$DEF_N" ]; then
		rd_id=$(setting default); [ "$rd_id" = last ] && rd_id=$(setting last)
		[ -n "$rd_id" ] && DEF_N=$(awk -F'\t' -v id="$rd_id" '$7 == "sys" && $8 == id { print $2; exit }' $RUN/items)
		[ -n "$DEF_N" ] || DEF_N=$(awk -F'\t' '$7 == "sys" { print $2; exit }' $RUN/items)
	fi
	DEF_NAME=""
	if [ -n "$DEF_N" ]; then
		DEF_NAME=$(awk -F'\t' -v k="$DEF_N" '$2 == k { print $5; exit }' $RUN/items)
		[ -n "$DEF_NAME" ] || { . "$RUN/e/$DEF_N"; DEF_NAME=$SHORT; }
	fi
	return 0
}

menu_settings() { # the countdown and the default, from the settings
	rm -f $RUN/model  # the graphical menu's model shows them
	countdown_setup
	resolve_default
}

# the countdown of the first menu of this boot: only with an installed system, and when it is not 0
countdown_start() { # sets TIMEOUT
	TIMEOUT=""
	case "$WAIT_SECS" in ""|0|*[!0-9]*) ;; *) [ "$HAVE_SYS" -gt 0 ] && [ -n "$DEF_N" ] && TIMEOUT=$WAIT_SECS;; esac
}

countdown_text() { # SECS: the countdown line (menu and countdown agree on it)
	echo "  Starting $DEF_NAME in $1 s, press Esc to pause"
}

# set_line FILE KEY VALUE: the line KEY=VALUE replaces the old one; the other lines stay
set_line() {
	{ grep -v "^[[:space:]]*$2[[:space:]]*=" "$1" 2>/dev/null; echo "$2=$3"; } > "$1.new" && mv "$1.new" "$1"
}

# Saves KEY=VALUE in the PERCH partition's perch/settings.txt (mounted read-write for it) and in $RUN/settings.
save_setting() { # KEY VALUE
	set_line $RUN/settings "$1" "$2"
	[ -n "$STATE_DEV" ] || { out "Cannot save the setting: no PERCH partition."; return 1; }
	state_open || { out "Cannot save the setting: PERCH cannot be mounted."; return 1; }
	mkdir -p "${STATE_DIR:-/state}/perch"
	set_line "${STATE_DIR:-/state}/perch/settings.txt" "$1" "$2"
	state_close
	log "setting $1=$2 saved"
}

# Right before an installed system is started: it becomes the last started one.
remember_last() { # ROOTID
	[ -n "$1" ] && [ "$1" != - ] && save_setting last "$1"
	return 0
}

# Settings page choices: cN (countdown N seconds, 0 off), f0 (the last started system), fK (the system of entry K)
setting_choice() { # CHOICE
	case $1 in
	c0|c3|c5|c10|c30) save_setting timeout "${1#c}";;
	f0) save_setting default last;;
	f*)
		sc_id=$(awk -F'\t' -v k="${1#f}" '$2 == k && $7 == "sys" { print $8; exit }' $RUN/items)
		if [ -n "$sc_id" ] && [ "$sc_id" != - ]; then save_setting default "$sc_id"
		else out "Unknown choice '$1'."; return; fi;;
	*) out "Unknown choice '$1'."; return;;
	esac
	VIEW=0; TIMEOUT=""
	menu_settings
}

# ------------------------------------------------------------------ the views
# A submenu's parent, location and name: read_menu sets M_PARENT M_WHERE M_NAME.
read_menu() { # ID; returns 1 when there is no such submenu
	case "$1" in ""|0|*[!0-9]*) return 1;; esac
	[ "$1" -le $NMENU ] || return 1
	eval "M_PARENT=\$MP_$1 M_WHERE=\$MW_$1 M_NAME=\$MN_$1"
}

child_of() { # MENU VIEW: sets CHILD to the submenu directly in VIEW that encloses MENU
	cc=$1; CHILD=""
	while read_menu "$cc"; do
		if [ "$M_PARENT" = "$2" ]; then CHILD=$cc; return 0; fi
		cc=$M_PARENT
	done
	return 1
}

# The rows of a submenu's page, in scan order: "KEY<TAB>NAME<TAB>MORE". KEY is the entry number; a submenu
# is a row with KEY "-" and MORE its id (listed where its first entry is).
menu_rows() { # VIEW
	SHOWN=" "; rw_k=0
	while [ $rw_k -lt $NENT ]; do
		rw_k=$((rw_k + 1)); . "$RUN/e/$rw_k"
		if [ "$MENU" = "$1" ]; then leaf_name "$SHORT"; printf '%s\t%s\t0\n' "$rw_k" "$LEAF"
		elif child_of "$MENU" "$1"; then
			case "$SHOWN" in *" $CHILD "*) ;; *)
				SHOWN="$SHOWN$CHILD "; read_menu "$CHILD"; leaf_name "$M_NAME"; printf -- '-\t%s\t%s\n' "$LEAF" "$CHILD";;
			esac
		fi
	done
}

# The More page: KEY, LABEL and MORE (the Settings page). Keys are the letters that keep working everywhere.
more_rows() {
	[ -n "$RESCUE_N" ] && printf 'd\tRescue (Debian)\t0\n'
	printf 'o\tSettings\t%s\n' "$SET_ID"
	printf 'i\tInformation\t0\n'
	printf 't\tTest options and self-test\t0\n'
	printf 'r\tRescan\t0\n'
	printf 's\tRescue shell\t0\n'
	[ "$OFFER_KIND" = reinstall ] && printf 'n\tErase and reinstall Perch (erases the internal disk)\t0\n'
	# with Perch installed (updatable or in need of repair) the erase flow is its own key, next to Update
	case $OFFER_KIND in update|repair) printf 'e\tErase and reinstall Perch (erases the internal disk)\t0\n';; esac
	have_gui && printf 'x\tText menu\t0\n'
	printf 'b\tReboot\t0\n'
	printf 'p\tPower off\t0\n'
	return 0
}

# The Settings page: the countdown, then the default (the systems by the key of their entry)
settings_rows() {
	for sr_s in 0 3 5 10 30; do
		sr_l="Countdown: $sr_s s"; [ $sr_s = 0 ] && sr_l="Countdown: off"
		[ "$sr_s" = "${WAIT_SECS:-x}" ] && sr_l="$sr_l (now)"
		printf 'c%s\t%s\t0\n' "$sr_s" "$sr_l"
	done
	printf 'f0\tDefault: last started\t0\n'
	awk -F'\t' '$7 == "sys" { printf "f%s\tDefault: %s\t0\n", $2, $5 }' $RUN/items
	return 0
}

# rows on stdin -> the text lines
rows_text() {
	while IFS='	' read -r rt_k rt_l rt_m; do
		case $rt_k in
		-) out "  m$rt_m) $rt_l >";;
		*) if [ "$rt_m" = 0 ]; then out "  $rt_k) $rt_l"; else out "  $rt_k) $rt_l >"; fi;;
		esac
	done
}

# rows on stdin -> the model records of page PAGE (a row with a submenu has the key "-")
rows_model() { # PAGE
	while IFS='	' read -r rm_k rm_l rm_m; do
		if [ "$rm_m" = 0 ]; then rm_key=$rm_k; else rm_key=-; fi
		printf 'I\t%s\t%s\t%s\t-\t%s\n' "$1" "$rm_key" "$rm_l" "$rm_m"
	done
}

test_view() {
	out "  == test options =="
	out "  Letters after a number change how it starts (e.g. 1c, 2wv):"
	out "    w firmware's device tree   d own tree unchanged   e edit command line   v verbose kernel"
	out "    b Debian's device tree     o unchanged tree of Perch's kernel (test images)"
	out "    c clean shutdown first     u clean + display driver off     s kexec_file_load"
	out "    p installer unchanged, without Perch's additions (Debian or Ubuntu)"
	out "    g save the started system's kernel messages to PERCH (3 minutes)"
	if [ -n "$SELF_N" ]; then . "$RUN/e/$SELF_N"; out "  $SELF_N) $TITLE"; fi
	[ $INSTALLED = 0 ] && [ -n "$SELF_N" ] && out "  k) handover self-test: Perch starts itself (letters work too, e.g. kcu)"
	out "  0) back"
}

# The main page: the offer, the drive groups with their items, More, and the countdown.
main_view() {
	out "Perch"
	out ""
	[ -n "$HANDOVER" ] && out "  THIS PERCH WAS STARTED BY KEXEC (variant: $HANDOVER): the handover worked."
	if [ -n "$PERCH_FALLBACK" ]; then
		out "  PERCH PARTITION MISSING OR DAMAGED: $PERCH_FALLBACK. This is the built-in text menu."
		out ""
	fi
	if [ $INSTALLED = 1 ]; then
		flags=$(kpart_attrs "$OWN_PART")
		out "  Perch is installed in $OWN_DISK partition $OWN_NUM ($flags)."
		# after a try (or after u) the partition is not successful: the firmware set priority 0 before this ran
		case "$flags" in *"tries 0, successful 0"*)
			out "  Not kept: the next power-on starts the previous system again unless you choose k.";;
		esac
		out "  k) keep Perch (start it at every power-on)   u) take Perch out of the boot order"
	fi
	if [ -n "$OFFER_KIND" ] && [ "$OFFER_KIND" != reinstall ]; then out "  n) $OFFER_LABEL"; fi
	case $OFFER_KIND in update|repair) out "  e) Erase and reinstall Perch (erases the internal disk)";; esac
	if [ -n "$OFFER_KIND" ] && [ "$OFFER_KIND" != reinstall ]; then out ""; fi
	[ -s $RUN/items ] || out "  No bootable systems found."
	mv_h=""
	while IFS='	' read -r mv_hd mv_def mv_sub mv_cnt mv_name mv_det mv_kind mv_rid; do
		[ "$mv_hd" = "$mv_h" ] || out "$mv_hd"
		mv_h=$mv_hd
		if [ "$mv_sub" = 0 ]; then out "  $mv_def) $mv_name"
		else out "$(printf '  %s) %-42s(m%s: more)' "$mv_def" "$mv_name" "$mv_sub")"; fi
	done < $RUN/items
	out "  m) More..."
	out ""
	[ -n "$TIMEOUT" ] && out "$(countdown_text "$TIMEOUT")"
	return 0
}

menu() {
	out ""
	case "$VIEW" in
	0) main_view;;
	test) test_view;;
	"$MORE_ID") out "  == More =="; more_rows | rows_text; out "  0) back";;
	"$SET_ID") out "  == Settings =="; settings_rows | rows_text; out "  0) back";;
	*) read_menu "$VIEW"; leaf_name "$M_NAME"; out "  == $LEAF =="; menu_rows "$VIEW" | rows_text; out "  0) back";;
	esac
	outn "Choose: "
}

# Moves between the views: "0" back (to the parent; the test view and the Settings page go back to More),
# "m" the More page, "mK" submenu K, "o" the Settings page, "t" the test options. Returns 1 for any other choice.
change_view() { # CHOICE
	case "$1" in
	0) if [ "$VIEW" = test ]; then VIEW=$MORE_ID; else read_menu "$VIEW" && VIEW=$M_PARENT; fi;;
	t|T) VIEW=test;;
	o|O) VIEW=$SET_ID;;
	m|M) VIEW=$MORE_ID;;
	[mM]*)
		id=${1#?}
		case "$id" in ""|*[!0-9]*) out "Unknown choice '$1'."; return 0;; esac
		if [ "$id" -ge 1 ] && [ "$id" -le $NMENU ]; then VIEW=$id; else out "Unknown choice '$1'."; fi;;
	*) return 1;;
	esac
	return 0
}

info() {
	out ""
	out "== Perch $VERSION / kernel $KVER / board $(board_compat)"
	out "modules: $(grep -c . /proc/modules) loaded; failed: $(grep -c 'insmod .* failed' "$LOG")"
	out "display: $(ls /sys/class/drm 2>/dev/null | tr '\n' ' ')  fb: $(ls /dev/fb* 2>/dev/null | tr '\n' ' ')"
	out "input:   $(cat /sys/class/input/*/name 2>/dev/null | tr '\n' ',' | sed 's/,$//')"
	out "disks:"; while read -r l; do out "  $l"; done < $RUN/disks
	out "Perch's partitions: PERCH ${STATE_DEV:-none}; own kernel partition ${OWN_PART:-none}"
	out "entries not in the menu (they still boot by number):"
	inf_k=0
	while [ $inf_k -lt $NENT ]; do
		inf_k=$((inf_k + 1)); . "$RUN/e/$inf_k"
		[ -n "$KEY" ] || out "  $inf_k) $SHORT"
	done
	if have_fn perch_installed; then
		if perch_installed 2>/dev/null; then
			out "Perch on internal disk: version $PI_VERSION, slot ${PI_SLOT:-(none yet)} active ($PI_DISK)"
		else out "Perch on internal disk: not installed"; fi
	fi
	out "kernel messages (warnings and errors):"
	dmesg -r 2>/dev/null | grep -E '^<[0-3]>' | tail -n 12 | sed 's/^<.>//' | while read -r l; do out "  $l"; done
	out ""
}

# ------------------------------------------------------------------ the graphical menu's model
# The model (design section 8) on stdout: V (versions), H (headings), I (items), D (the default). No status lines: warnings
# go to perch.log and the Information screen.
menu_model() { model_records | model_ascii; }

# The menu's fonts hold ASCII (and two signs Perch does not use): names read from disks and from the machine
# get look-alikes for common punctuation and one "?" for each run of other characters, never an empty box.
model_ascii() {
	# the bytes of: right arrow, ellipsis, en and em dash, single and double curly quotes (this file stays ASCII)
	_ma=$(printf 's/\342\206\222/->/g;s/\342\200\246/.../g;s/\342\200\223/-/g;s/\342\200\224/-/g')
	_mq=$(printf 's/\342\200\230/\047/g;s/\342\200\231/\047/g;s/\342\200\234/"/g;s/\342\200\235/"/g')
	sed -e "$_ma" -e "$_mq" -e 's/[^[:blank:] -~]\{1,\}/?/g'
}

# V: the running Perch's version (its bundle's manifest) and, on a stick, the version installed on an
# internal disk, or nothing.
title_record() {
	tr_inst=""
	if [ "$INSTALLED" = 0 ] && have_fn perch_installed && si_is_usb "$OWN_DISK" && perch_installed >/dev/null 2>&1
	then tr_inst=$PI_VERSION; fi
	tr_ver=${PERCH_BUNDLE_VERSION:-${VERSION%% *}}
	printf 'V\t%s\t%s\n' "$tr_ver" "$tr_inst"
}

model_records() {
	title_record
	case $OFFER_KIND in
	install) printf 'I\t0\tn\t%s\tCopies Perch to the internal disk, which is erased. You confirm first.\t0\n' "$OFFER_LABEL";;
	update) printf 'I\t0\tn\t%s\tUpdates Perch only; your systems and files stay. You confirm first.\t0\n' "$OFFER_LABEL";;
	repair) printf 'I\t0\tn\t%s\tLets the laptop start Perch from its disk again. Erases nothing. You confirm first.\t0\n' "$OFFER_LABEL";;
	esac
	case $OFFER_KIND in update|repair)
		printf 'I\t0\te\tErase and reinstall Perch\tErases the internal disk and installs Perch again, with a 1 GiB swap partition. You type ERASE and yes first.\t0\n';;
	esac
	mm_h=""
	while IFS='	' read -r mm_hd mm_def mm_sub mm_cnt mm_name mm_det mm_kind mm_rid; do
		[ "$mm_hd" = "$mm_h" ] || printf 'H\t0\t%s\n' "$mm_hd"
		mm_h=$mm_hd
		printf 'I\t0\t%s\t%s\t%s\t%s\n' "$mm_def" "$mm_name" "$mm_det" "$mm_sub"
	done < $RUN/items
	printf 'I\t0\t-\tMore...\t-\t%s\n' "$MORE_ID"
	[ -n "$DEF_N" ] && [ "$HAVE_SYS" -gt 0 ] && printf 'D\t%s\t%s\n' "$DEF_N" "$DEF_NAME"
	mm_s=1
	while [ $mm_s -le $NMENU ]; do
		if [ $mm_s -ne $MORE_ID ] && [ $mm_s -ne $SET_ID ]; then
			read_menu $mm_s; leaf_name "$M_NAME"; printf 'H\t%s\t%s\n' $mm_s "$LEAF"
			menu_rows $mm_s | rows_model $mm_s
		fi
		mm_s=$((mm_s + 1))
	done
	# Information is a page of this menu, not a text screen: leaving it cannot start anything
	mm_info=$((NMENU + 1))
	printf 'H\t%s\tMore\n' "$MORE_ID"
	more_rows | awk -F'\t' -v p=$mm_info 'BEGIN { OFS = "\t" } $1 == "i" { $3 = p } { print }' |
		rows_model "$MORE_ID"
	printf 'H\t%s\tSettings\n' "$SET_ID"; settings_rows | rows_model "$SET_ID"
	info_model $mm_info
	return 0
}

info_model() { # PAGE: the Information text as page PAGE of the model, lines that do nothing
	printf 'H\t%s\tInformation\n' "$1"
	( out() { printf '%s\n' "$*"; }; info ) | tr '\t' ' ' | while IFS= read -r im_l; do
		[ -z "$im_l" ] || printf 'I\t%s\t-\t%s\t-\t0\n' "$1" "$im_l"
	done
}
