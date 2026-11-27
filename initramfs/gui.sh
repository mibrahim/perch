#!/bin/sh
# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
#
# The graphical menu, functions only (sourced by init, stage 2, from the bundle's lib/ or the initramfs).
# Uses init's variables and functions: RUN, TIMEOUT, DEFAULT, PERCH_BUNDLE, arg, out, log, have_fn.
# The binary is $PERCH_BUNDLE/bin/perch-gui; its pictures are in $PERCH_BUNDLE/graphics.
# The model (records H, I, D, S) is written by menu_model, which prints it on standard output.

gui_bin() { echo "${PERCH_BUNDLE:-/run/perch/bundle}/bin/perch-gui"; }

gui_available() { # true when the bundle's GUI binary and a framebuffer exist and the GUI is not switched off
	[ "$(arg gui 1)" != 0 ] || return 1
	[ "$(arg fallback 0)" != 1 ] || return 1
	[ -n "$PERCH_BUNDLE" ] && [ -x "$(gui_bin)" ] && [ -e /dev/fb0 ]
}

gui_model() { # FILE: the model, from menu_model (records H, I, D and S, see the design)
	menu_model > "$1"
}

GUI_PID=""

gui_start() { # FIFO: runs perch-gui in the background; writes "gui KEY" or "gui !failed" to FIFO
	gs_fifo=$1
	gs_args=""
	[ -n "$TIMEOUT" ] && gs_args="--timeout $TIMEOUT"
	[ -n "$TIMEOUT" ] && [ -n "$DEFAULT" ] && gs_args="$gs_args --default $DEFAULT"
	rm -f $RUN/gui.choice $RUN/gui.pid
	# the subshell waits for the binary (its child) and reports the outcome; gui_stop signals the binary
	(
		"$(gui_bin)" $gs_args --assets "$PERCH_BUNDLE/graphics" $RUN/model $RUN/gui.choice &
		echo $! > $RUN/gui.pid
		wait $!
		gs_rc=$?
		if [ -s $RUN/gui.choice ]; then
			gs_key=$(head -n 1 $RUN/gui.choice)
			log "gui: choice $gs_key"
			echo "gui $gs_key" > "$gs_fifo"
		elif [ "$gs_rc" != 0 ]; then
			log "gui: failed with status $gs_rc"
			echo "gui !failed" > "$gs_fifo"
		else
			log "gui: stopped"
		fi
	) &
	GUI_PID=$!
	log "gui: started (pid $GUI_PID)"
}

gui_stop() { # SIGTERM to the binary, wait for it, give the screen back
	[ -n "$GUI_PID" ] || return 0
	# an answer from a serial console can come before the program's number is written: wait for it
	gs_i=0
	while [ ! -s $RUN/gui.pid ] && [ $gs_i -lt 100 ] && kill -0 "$GUI_PID" 2>/dev/null; do
		usleep 100000; gs_i=$((gs_i + 1))
	done
	gs_pid=$(cat $RUN/gui.pid 2>/dev/null)
	[ -n "$gs_pid" ] && kill -TERM "$gs_pid" 2>/dev/null
	wait "$GUI_PID" 2>/dev/null
	GUI_PID=""
	gui_handback
}

gui_handback() { # real-hardware rule (HP 11a): text mode back, framebuffer cleared, consoles repainted
	"$(gui_bin)" --restore >> "$LOG" 2>&1
	dd if=/dev/zero of=/dev/fb0 bs=64k 2>/dev/null
	printf '\033c' > /dev/tty1 2>/dev/null
	chvt 2 2>/dev/null; chvt 1 2>/dev/null
	case $CHOICE in [1-9]*) out "Starting ...";; *) out "";; esac  # 0 is "back"
	sleep 1
}

console_check() { # called before every kexec: the console must be in text mode
	cc_mode=""
	[ -x "$(gui_bin)" ] && cc_mode=$("$(gui_bin)" --mode 2>/dev/null)
	if [ "$cc_mode" = graphics ]; then
		log "console: in graphics mode, restoring text mode"
		out "  console was in graphics mode, restoring text mode"
		"$(gui_bin)" --restore >> "$LOG" 2>&1
		cc_mode=$("$(gui_bin)" --mode 2>/dev/null)
	fi
	log "console: ${cc_mode:-unknown} mode"
	out "  console ${cc_mode:-unknown} mode"
}
