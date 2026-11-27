# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# Reads the common subset of grub.cfg that update-grub (and most distro generators) write and prints
# one line per bootable menu entry, fields separated by a tab:
#   title  search-uuid  kernel  initrd  devicetree  args  submenus
# Empty fields are "-". Entries inside submenus are prefixed with "Submenu title > ". The submenus field
# holds the titles of the enclosing submenus, outermost first, joined by byte 037 (unit separator), or
# "-" for a top-level entry. Device prefixes such as ($root) are stripped from paths; words starting
# with $ are dropped from args. Arbitrary
# GRUB scripting is ignored. Plain POSIX awk, so BusyBox awk runs it too.

function unquote(s) {
	if (s ~ /^'.*'$/ || s ~ /^".*"$/) return substr(s, 2, length(s) - 2)
	return s
}

# a GRUB path, minus a leading device name: ($root)/vmlinuz -> /vmlinuz
function path_of(s) {
	s = unquote(s)
	sub(/^\([^)]*\)/, "", s)
	return s
}

# length of the first word of s; a quoted part may hold spaces (--class "a b", --id='x y')
function word_len(s,    i, n, c, q) {
	n = length(s)
	q = ""
	for (i = 1; i <= n; i++) {
		c = substr(s, i, 1)
		if (q != "") { if (c == q) q = "" }
		else if (c == "'" || c == "\"") q = c
		else if (c == " " || c == "\t") break
	}
	return i - 1
}

function skip_word(s) {
	s = substr(s, word_len(s) + 1)
	sub(/^[ \t]+/, "", s)
	return s
}

# The title: the first quoted (or bare) word after the keyword that is not an option. GRUB allows
# options before it, as in: menuentry --hotkey=x --class os 'Title' {
function title_of(line,    q, i, opt) {
	sub(/^[ \t]*(menuentry|submenu)[ \t]+/, "", line)
	while (substr(line, 1, 2) == "--") {
		opt = substr(line, 1, word_len(line))
		line = skip_word(line)
		# these take a value, given as a word of its own unless written --option=value
		if (opt ~ /^--(class|users|hotkey|id|source)$/) line = skip_word(line)
	}
	q = substr(line, 1, 1)
	if (q == "'" || q == "\"") {
		i = index(substr(line, 2), q)
		return substr(line, 2, i - 1)
	}
	if (q == "{") return ""
	return substr(line, 1, word_len(line))
}

function strip_vars(s,    n, i, out, w) {
	n = split(s, w, /[ \t]+/)
	out = ""
	for (i = 1; i <= n; i++) {
		if (w[i] == "" || w[i] ~ /^\$/) continue
		out = out (out == "" ? "" : " ") unquote(w[i])
	}
	return out
}

# a submenu title as it goes into the submenus field (a tab would break the field split by the reader)
function submenu_name(s) {
	gsub(/\t/, " ", s)
	return s == "" ? "-" : s
}

# the submenus field of the entry being read: all enclosing submenu titles, outermost first
function submenus_now(    j, s) {
	if (nsub == 0) return "-"
	s = ""
	for (j = 1; j <= nsub; j++) s = s (j > 1 ? SEP : "") submenu_name(subname[j])
	return s
}

function flush(    t) {
	if (in_entry && kernel != "") {
		t = title
		gsub(/\t/, " ", t)	# a tab would break the field split by the reader
		if (t == "") t = "-"
		printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", t, (uuid == "" ? "-" : uuid), kernel,
			(initrd == "" ? "-" : initrd), (dtb == "" ? "-" : dtb), (args == "" ? "-" : args), entry_path
	}
	in_entry = 0; kernel = ""; initrd = ""; dtb = ""; args = ""; uuid = ""
}

BEGIN { depth = 0; in_entry = 0; nsub = 0; prefix = ""; top_uuid = ""; entry_path = "-"; SEP = sprintf("%c", 31) }

{
	line = $0
	sub(/\r$/, "", line)		# CRLF files
	sub(/^[ \t]+/, "", line)
	sub(/[ \t]+$/, "", line)
	if (line ~ /^#/ || line == "") next

	# Braces are counted outside quoted strings, so titles like "Boot {slot A}" do not count.
	code = line
	gsub(/"[^"]*"|'[^']*'/, "", code)
	opened = code; opens = gsub(/\{/, "", opened)
	closed = code; closes = gsub(/\}/, "", closed)
	before = depth

	if (line ~ /^submenu[ \t]/) {
		nsub++; subdepth[nsub] = before; subprefix[nsub] = prefix; subname[nsub] = title_of(line)
		prefix = prefix subname[nsub] " > "
	} else if (line ~ /^menuentry[ \t]/) {
		flush()
		title = prefix title_of(line)
		entry_path = submenus_now()
		in_entry = 1
		entry_depth = before
		uuid = top_uuid
	} else if (line ~ /^search[ \t]/ && line ~ /--set=root|--set root|--set[ \t]/) {
		n = split(line, w, /[ \t]+/)
		u = ""
		for (i = 2; i <= n; i++) if (w[i] !~ /^-/) u = w[i]
		if (line ~ /--fs-uuid|-u[ \t]/) {
			if (in_entry) uuid = unquote(u); else top_uuid = unquote(u)
		}
	} else if (in_entry && line ~ /^(linux|linux16|linuxefi)[ \t]/) {
		n = split(line, w, /[ \t]+/)
		kernel = path_of(w[2])
		rest = line
		sub(/^[^ \t]+[ \t]+[^ \t]+[ \t]*/, "", rest)
		args = strip_vars(rest)
	} else if (in_entry && line ~ /^(initrd|initrd16|initrdefi)[ \t]/) {
		n = split(line, w, /[ \t]+/)
		# several initrds (microcode first): keep the last one that is not a variable
		f = ""
		for (i = 2; i <= n; i++) if (w[i] != "" && w[i] !~ /^\$/) f = path_of(w[i])
		if (f != "") initrd = f
	} else if (in_entry && line ~ /^devicetree[ \t]/) {
		split(line, w, /[ \t]+/)
		if (w[2] !~ /^\$/) dtb = path_of(w[2])
	}

	depth += opens - closes
	if (depth < 0) depth = 0
	if (in_entry && depth <= entry_depth) flush()
	while (nsub > 0 && depth <= subdepth[nsub]) { prefix = subprefix[nsub]; nsub-- }
}

END { flush() }
