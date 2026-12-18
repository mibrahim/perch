# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch test --iso: Perch finds a distribution's installer ISO and starts it with kexec.

The fake laptop (QEMU "virt", cortex-a53, virtio-gpu, USB keyboard and tablet, user networking) has
  disk 1: the Perch image (plays the Perch USB stick),
  disk 2: the ISO as a raw disk, like a stick written with dd,
  disk 3: an empty 32 GiB disk (plays the internal drive).
With an image built by "perch build --iso" there is no disk 2: the image, ISO included, is one USB
disk (usb-storage), like the test SSD on a real Chromebook. The ISO is then partition 3, named
DEBIAN-ISO (it was PERCH-ISO); this module only needs the image and the ISO file, not the names.
Perch is started with -kernel/-initrd from its signed kpart (no firmware emulation). The first menu
entry matching --entry is chosen over the serial console. Screenshots of the virtual screen are taken
through QMP: the Perch menu, then one every --every seconds while the installer boots.

This checks automatically only that Perch lists the entry and that kexec loads it. Whether the
installer came up is judged from the screenshots (distributions send their boot messages to the
screen, not the serial port). While it runs, a "shift" key is sent every few seconds so the guest
does not blank its screen. Two files in the work directory steer it: "stop" ends the run early;
"keys" is read, typed on the virtual keyboard and deleted (one key combination per line, such as
"ret" or "ctrl alt t", or "type TEXT").

For an Ubuntu (casper) installer, Perch may first ask whether to install Ubuntu into the free space of the
internal disk (initramfs/ubuntu.sh). The test answers with an empty line, which starts Ubuntu without that;
--install-free answers yes."""

import os
import re
import shutil
import subprocess
import tempfile
import time

from . import qemutest, qmp
from .debs import log


def _wait(q, work, seconds):
    """Pass the time until the next screenshot, typing what the "keys" file asks for."""
    keys = os.path.join(work, "keys")
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(5)
        if os.path.exists(os.path.join(work, "stop")):
            return
        if os.path.exists(keys):
            with open(keys) as f:
                lines = [x for x in f.read().splitlines() if x.strip()]
            os.unlink(keys)
            for line in lines:
                log("typing: " + line)
                try:
                    if line.startswith("type "):
                        q.type_text(line[5:])
                    else:
                        q.send_key(*line.split())
                except (qmp.QMPError, ValueError) as e:
                    log("could not type %r: %s" % (line, e))
                time.sleep(1)
        else:
            q.send_key("shift")


# Perch's question for a casper installer (ubuntu.sh): the answer is typed; kexec's line follows it
UBUNTU_QUESTION_RE = r"Type yes, or press Enter to start Ubuntu"
KEXEC_RE = r"kexec: loaded|kexec -l failed|Boot failed"


def run(info, iso, work, entry=r"Try or Install", minutes=60, every=60, smp=4, memory="4G",
        timeout=900, suffix="", install_free=False):
    shots = os.path.join(work, "shots")
    shutil.rmtree(shots, ignore_errors=True)
    os.makedirs(shots)
    kimg, initrd, kcmd = qemutest.kpart_contents(info["image"][:-len("img")] + "kpart", work)
    appended = iso is None
    perch_disk = os.path.join(work, "perch-disk.img")
    shutil.copy(info["image"], perch_disk)
    internal = os.path.join(work, "internal.qcow2")
    if os.path.exists(internal):
        os.unlink(internal)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", internal, "32G"], check=True)
    # as depthcharge would pass it, with QEMU's serial port; tty1 puts the menu on the virtual screen
    words = [w for w in kcmd.replace("%U", info["kern_partuuid"].lower()).split()
             if not w.startswith("console=")]
    args = " ".join(["console=ttyAMA0", "console=tty1"] + words)
    sockdir = tempfile.mkdtemp(prefix="pq", dir="/tmp")  # unix socket paths must be short
    sock = os.path.join(sockdir, "qmp")
    cmd = ["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-smp", str(smp), "-m", memory,
           "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
           "-kernel", kimg, "-initrd", initrd, "-append", args,
           "-device", "virtio-gpu-pci",
           "-device", "qemu-xhci", "-device", "usb-kbd", "-device", "usb-tablet",
           "-netdev", "user,id=net0", "-device", "virtio-net-pci,netdev=net0",
           "-drive", "if=none,format=raw,id=perch,file=" + perch_disk]
    if appended:
        cmd += ["-device", "usb-storage,drive=perch"]
    else:
        cmd += ["-device", "virtio-blk-pci,drive=perch",
                "-drive", "if=none,format=raw,readonly=on,id=iso,file=" + iso.replace(",", ",,"),
                "-device", "virtio-blk-pci,drive=iso"]
    cmd += [
           "-drive", "if=none,format=qcow2,id=internal,file=" + internal,
           "-device", "virtio-blk-pci,drive=internal"] + qmp.qemu_args(sock)
    logfile = os.path.join(work, "qemu-iso.log")
    log("booting; serial log %s, screenshots %s" % (logfile, shots))
    t0 = time.time()
    con = qemutest.Console(cmd, logfile)
    ok = False
    try:
        with qmp.QMP(sock, timeout=120) as q:
            def shot(name):
                path = os.path.join(shots, name + ".png")
                q.screendump(path)
                log("%4.0f s  screenshot %s" % (time.time() - t0, path))

            m = con.wait_for(r"Choose: ", timeout)
            if not m:
                log("the Perch menu did not appear")
                return 1
            time.sleep(3)  # let the framebuffer console draw it
            shot("perch-menu")
            menu = con.buf[:m.end()]
            try:
                entries, pos = qemutest.collect_entries(con, menu, m.end())  # walks submenus and test view
            except qemutest.MenuError as e:
                log("could not read the Perch menu: %s" % e)
                return 1
            for n, t in entries:
                log("menu entry %s) %s" % (n, t))
            chosen = [(n, t) for n, t in entries if re.search(entry, t)]
            if not chosen:
                log("no entry matches %r" % entry)
                return 1
            con.send(chosen[0][0] + suffix + "\n")  # suffix: Perch's handover letters
            k = con.wait_for(UBUNTU_QUESTION_RE + "|" + KEXEC_RE, 600, start=pos)
            if k and re.search(UBUNTU_QUESTION_RE, k.group(0)):
                log("Perch asks about the autoinstall; answering %s" % ("yes" if install_free else "no"))
                time.sleep(qemutest.MENU_SETTLE)  # the prompt is printed before Perch reads the line
                con.send(("yes" if install_free else "") + "\n")
                k = con.wait_for(KEXEC_RE, 600, start=k.end())
            said = con.buf[pos:k.end() if k else None]
            for line in re.findall(r"^ +(?:kernel|initrd|dtb|tree|call|args) .*?$", said, re.M):
                log("Perch: " + line.strip())
            if not k or "loaded" not in k.group(0):
                log("kexec did not load the installer; see the serial log")
                return 1
            log("kexec loaded the installer's kernel after %.0f s" % (time.time() - t0))
            end = time.time() + minutes * 60
            n = 0
            while time.time() < end and con.p.poll() is None:
                _wait(q, work, every)
                n += 1
                shot("boot-%03d" % n)
                ok = True
                if os.path.exists(os.path.join(work, "stop")):
                    os.unlink(os.path.join(work, "stop"))
                    log("stop file seen")
                    break
            try:
                q.execute("quit")
            except qmp.QMPError:
                pass
    finally:
        con.close(timeout=30)
        shutil.rmtree(sockdir, ignore_errors=True)
    if ok:
        log("kexec started the installer; look at the screenshots to see how far it got")
    return 0 if ok else 2
