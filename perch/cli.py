# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Command line: perch build | test | write | install."""

import argparse
import glob
import os
import sys

from . import build as build_mod
from . import debiso, image, kernel


KERNELS = kernel.OWN_FLAVOURS + kernel.FLAVOURS


def board_for(choice, board):
    """The board a build or test is for: the one named, else the one the kernel goes with. Perch's own
    kernel (the default) covers every arm64 Chromebook; the others are set up for kukui."""
    if board:
        return board
    return "kukui" if choice == "all" or choice in kernel.FLAVOURS else "chromebooks"


def flavours(choice, board):
    if choice == "all":
        return list(kernel.FLAVOURS)
    return [choice or build_mod.default_kernel(board)]


def _mib(nbytes):
    return "%d MiB" % ((nbytes + (1 << 20) - 1) >> 20)


def valid_iso(path):
    """(absolute path, size in bytes) of an installer ISO, or (None, the reason)."""
    path = os.path.abspath(os.path.expanduser(path.strip().strip("'\"")))
    if not os.path.isfile(path):
        return None, "no such file: %s" % path
    try:
        return path, image.check_iso(path)
    except SystemExit as e:
        return None, str(e)


def image_estimate(isos):
    """About how large the image gets: the standard partitions and the ISOs, each rounded up to whole MiB."""
    base = (2048 + (build_mod.KERN_MIB + build_mod.PERCH_MIB) * 2048 + 2048) * 512
    return base + sum(((n + (1 << 20) - 1) >> 20) << 20 for n in isos)


def ask_iso(ask, say, what, found=None):
    """Asks for the path of an ISO until it is one; Enter takes FOUND. Returns (path, bytes), or None on an empty
    answer when nothing was offered."""
    while True:
        offer = " [%s]" % found if found else " (empty: none)"
        answer = ask("Path of %s%s: " % (what, offer)).strip()
        if not answer:
            if found:
                answer = found
            else:
                return None
        path, size = valid_iso(answer)
        if path:
            return path, size
        say("  %s: try again" % size)


def ask_installers(ask=input, say=print, downloads=None):
    """The questions of 'perch build' on a terminal: which installers go on the stick. Returns a dict with the
    build arguments it decides: iso (replaces the bundled Debian one), no_iso, additional_iso (a list). The
    standard answer (Enter) is today's image: the Debian netinst installer."""
    downloads = downloads or os.path.expanduser("~/Downloads")
    deb = debiso.SIZE
    say("")
    say("Which installers go on the USB stick?")
    say("  1) Debian %s netinst (%s)  [default]" % (debiso.VERSION, _mib(deb)))
    say("  2) Ubuntu Desktop (your ISO; the image grows by its size)")
    say("  3) Both: Debian and Ubuntu Desktop")
    say("  4) My own installer ISO(s), with or without Debian")
    say("  5) None: I keep my installer on a separate USB stick")
    say("Perch's own parts are about %s." % _mib(image_estimate([])))
    while True:
        choice = ask("Choose by number [1]: ").strip() or "1"
        if choice in ("1", "2", "3", "4", "5"):
            break
        say("  not a listed number: try again")
    if choice == "1":
        say("Image: Perch and the Debian installer, about %s." % _mib(image_estimate([deb])))
        return {"iso": None, "no_iso": False, "additional_iso": []}
    if choice == "5":
        say("Image: Perch alone, about %s." % _mib(image_estimate([])))
        say("")
        say("Your installer goes on a separate USB stick: write its ISO to the stick (a plain copy of the ISO is")
        say("enough, for example with dd), and plug that stick in next to Perch's. It appears in Perch's menu.")
        say("Perch also finds Linux systems on the Chromebook's own disk and on any other stick.")
        return {"iso": None, "no_iso": True, "additional_iso": []}
    isos = []
    keep_debian = choice == "3"
    if choice in ("2", "3"):
        pool = sorted(glob.glob(os.path.join(downloads, "ubuntu-*-desktop-arm64*.iso")))
        got = ask_iso(ask, say, "the Ubuntu Desktop ISO", pool[-1] if pool else None)
        while got is None:
            say("  an ISO is needed for this choice")
            got = ask_iso(ask, say, "the Ubuntu Desktop ISO")
        isos.append(got)
    else:
        # more than one ISO is possible only next to the Debian installer (the build adds them after it)
        keep_debian = ask("Keep the Debian installer on the stick too? [Y/n]: ").strip().lower() not in ("n", "no")
        while keep_debian or not isos:
            more = ask_iso(ask, say, "installer ISO %d" % (len(isos) + 1))
            if more is None:
                if isos:
                    break
                say("  an ISO is needed for this choice")
                continue
            isos.append(more)
            if not keep_debian:
                break
    if keep_debian:
        paths = {"iso": None, "no_iso": False, "additional_iso": [p for p, _ in isos]}
        total = [deb] + [n for _, n in isos]
    else:
        paths = {"iso": isos[0][0], "no_iso": False, "additional_iso": []}
        total = [isos[0][1]]
    say("Image: Perch and %d installer(s), about %s." % (len(total), _mib(image_estimate(total))))
    return paths


def wants_questions(a):
    """Questions only on a terminal and only when no flag already says which installers go on the image."""
    if a.iso or a.additional_iso or a.no_iso or a.lite:
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


def cmd_build(a):
    a.board = board_for(a.kernel, a.board)
    if wants_questions(a):
        chosen = ask_installers()
        a.iso, a.no_iso, a.additional_iso = chosen["iso"], chosen["no_iso"], chosen["additional_iso"] or None
    # relative paths are resolved here; a missing file or a non-ISO is refused before any build work
    additional = [os.path.abspath(p) for p in a.additional_iso or []]
    for p in additional:
        if not os.path.isfile(p):
            raise SystemExit("--additional-iso: no such file: %s" % p)
        image.check_iso(p)
    for f in flavours(a.kernel, a.board):
        try:
            build_mod.build(board=a.board, flavour=f, out_dir=a.out, kernel_compression=a.kernel_compression,
                            refresh=a.refresh, cmdline_extra=a.cmdline, allow_large=a.allow_large_kernel,
                            iso=a.iso and os.path.abspath(a.iso), no_iso=a.no_iso, dtb_variant=a.dtb,
                            lite=a.lite, additional_isos=additional)
        except build_mod.KernelTooLarge as e:
            if a.kernel != "all":
                raise
            build_mod.log("skipped %s: %s" % (f, e))


def cmd_test(a):
    from . import qemutest
    a.board = board_for(a.kernel, a.board)
    chosen = flavours(a.kernel, a.board)
    if a.iso_image:
        sys.exit(qemutest.run_iso_image(os.path.abspath(a.iso_image), entry=a.entry, minutes=a.minutes,
                                        every=a.every, suffix=a.suffix, install_free=a.install_free))
    if a.iso:
        if len(chosen) > 1:
            raise SystemExit("--iso needs one kernel, not all")
        sys.exit(qemutest.run_iso(chosen[0], os.path.abspath(a.iso), entry=a.entry, minutes=a.minutes,
                                  every=a.every, suffix=a.suffix, install_free=a.install_free))
    if a.interactive and len(chosen) > 1:
        raise SystemExit("--interactive needs one kernel, not all")
    rc = 0
    for f in chosen:
        rc |= qemutest.run(board=a.board, flavour=f, tag=a.tag, interactive=a.interactive, timeout=a.timeout,
                           rebuild_target=a.rebuild_target, only=a.scenario)
    sys.exit(rc)


def cmd_write(a):
    from . import write
    if not a.image and not a.kernel:
        raise SystemExit("say which image: --kernel %s, or --image FILE" % "|".join(KERNELS))
    write.write_image(a.device, a.image or os.path.join(build_mod.REPO, "out",
                      image.image_name(a.kernel, "img")), yes=a.yes)


def main(argv=None):
    # Debian keeps cgpt and mkfs.* in sbin directories, which a normal user's PATH may lack
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + "/usr/sbin" + os.pathsep + "/sbin"
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["install"]:
        from . import install
        sys.exit(install.main(argv[1:]))

    p = argparse.ArgumentParser(prog="perch", description="Perch: ARM Chromebook Linux loader",
                                epilog="'perch install --help' describes installing on the Chromebook itself.")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="build the image in out/ (Debian userland, chosen kernel)")
    b.add_argument("--board", default=None,
                   help="chromebooks (every arm64 Chromebook family, the default) or kukui (the default with "
                        "--kernel chromebook, stable, backports or all)")
    b.add_argument("--kernel", choices=list(KERNELS) + ["all"], default=None,
                   help="perch (default): Perch's own kernel, built from source; chromebook: the third-party "
                        "MediaTek kernel (default of board kukui); Debian stable or backports; all: the "
                        "three that are downloaded")
    b.add_argument("--allow-large-kernel", action="store_true",
                   help="build even if the kernel exceeds the board firmware's limit (QEMU tests)")
    b.add_argument("--out", default=None, help="output directory (default: out/)")
    b.add_argument("--kernel-compression", choices=["lz4", "lzma", "none"], default="lz4",
                   help="kernel compression inside the FIT (default lz4; lzma is smaller)")
    b.add_argument("--cmdline", default="", help="extra kernel command line arguments")
    b.add_argument("--refresh", action="store_true", help="download the package indexes again")
    b.add_argument("--dtb", default=None, choices=["stock", "minimal"],
                   help="device tree for Perch's own kernel: the kernel's unchanged one (stock), or with "
                        "unneeded hardware switched off (minimal, initramfs/dtb/<board>-minimal.conf). "
                        "Default: minimal for the board's default kernel, else stock. The standard "
                        "image has no suffix; the other one is named ...-stockdtb or ...-minimal")
    b.add_argument("--iso", help="put this installer ISO on the image as partition 3, named PERCH-ISO "
                                 "(instead of the bundled Debian installer; the image gets the ISO's "
                                 "first name part, e.g. ...-debian.img)")
    b.add_argument("--additional-iso", action="append", metavar="PATH",
                   help="adds this installer ISO after the bundled Debian installer, repeatable; partitions "
                        "PERCH-ISO, PERCH-ISO-2, ...; the image is named after the ISO file's first name part "
                        "(not with --iso, --no-iso or --lite)")
    b.add_argument("--no-iso", action="store_true",
                   help="leave the installer ISO off the image (2 partitions; the image is named ...-noiso)")
    b.add_argument("--lite", action="store_true",
                   help="a small image for a rescue and update stick (about 50 MiB, no installer ISO; "
                        "named ...-lite)")
    b.set_defaults(func=cmd_build)

    t = sub.add_parser("test", help="boot the built image's kernel and initramfs in QEMU")
    t.add_argument("--board", default=None)
    t.add_argument("--kernel", choices=list(KERNELS) + ["all"], default=None,
                   help="which built image to test (default: the board's default kernel)")
    t.add_argument("--scenario", action="append", help="run only this scenario (may be repeated)")
    t.add_argument("--tag", help="test the image with this name tag instead of the standard one: stockdtb "
                                 "(the unchanged device tree, where minimal is the standard), minimal, or "
                                 "an ISO's name part such as debian")
    t.add_argument("--interactive", action="store_true", help="attach the serial console to this terminal")
    t.add_argument("--timeout", type=int, default=900, help="seconds to wait for the menu")
    t.add_argument("--rebuild-target", action="store_true", help="rebuild the fake target disk")
    t.add_argument("--iso", help="instead of the scenarios: boot an installer ISO through Perch")
    t.add_argument("--iso-image", help="boot an image built with --iso as a single USB disk")
    t.add_argument("--entry", default=r"Try or Install|^Graphical install  \[", help="--iso: regex for the menu entry to start")
    t.add_argument("--minutes", type=int, default=60, help="--iso: how long to watch it boot")
    t.add_argument("--suffix", default="", help="--iso and --iso-image: handover letters for the entry, e.g. c, s or g")
    t.add_argument("--install-free", action="store_true",
                   help="--iso and --iso-image: answer yes when Perch asks to install Ubuntu into the free space "
                        "of the internal disk (the default answer is no)")
    t.add_argument("--every", type=int, default=60, help="--iso: seconds between screenshots")
    t.set_defaults(func=cmd_test)

    w = sub.add_parser("write", help="write an image to a USB stick or SD card (needs write access to it)")
    w.add_argument("device", help="whole-disk device, e.g. /dev/sdX")
    w.add_argument("--kernel", choices=list(KERNELS), default=None)
    w.add_argument("--image", default=None)
    w.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    w.set_defaults(func=cmd_write)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
