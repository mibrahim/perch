# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Installing Ubuntu 26.04 to the internal disk through Perch, in QEMU (the check behind initramfs/ubuntu.sh).

    python3 -m perch.ubuntu_e2e install                 Perch (the image with the Ubuntu ISO) onto a blank 32 GiB virtual
                                                        eMMC; two 8 MiB disks stand in for mmcblk0boot0 and boot1
    python3 -m perch.ubuntu_e2e ubuntu                  start Perch from that disk with the USB stick still plugged in
                                                        (the installers are on the stick), choose "Install Ubuntu", answer yes
    python3 -m perch.ubuntu_e2e oldlayout               an older Perch's disk (made with PERCH_E2E_IMAGE of that build and
                                                        PERCH_E2E_CHOICE=1): its menu, then the stick's erase-and-reinstall
    python3 -m perch.ubuntu_e2e boot REGEX              start Perch from the disk again and choose the entry REGEX
    python3 -m perch.ubuntu_e2e check                   what the install did to Perch's partitions and to the stand-ins

Not unattended: after "ubuntu" and "boot" the script waits for commands, which another process writes to
build/test/ubinst/cmd, one per line, and answers with build/test/ubinst/cmd.done:
    shot NAME      a screenshot to shot-NAME.png        click X Y   a left click, in screenshot pixels
    key K [K...]   QMP key names together               type TEXT   typed on the keyboard
    serial TEXT    sent to the serial console           quit        ends QEMU
The installer's pages are driven that way (the Next button is at 1035,716). Ubuntu's live session takes about 25
minutes to reach its login screen under emulation (TCG), and the install itself about an hour. The virtual
machine has no outside network (restrict=on). Nothing touches a real disk. The Ubuntu ISO must be in the image
(perch build --additional-iso)."""
import hashlib, json, os, re, shutil, subprocess, sys, time
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from perch import fakefw, image, qemutest, qmp, v0test

IMG = os.environ.get("PERCH_E2E_IMAGE") or os.path.join(REPO, "out", "perch-0.2.0-arm64-ubuntu.img")
WORK = os.environ.get("PERCH_E2E_WORK") or os.path.join(REPO, "build", "test", "ubinst")
MEM = os.environ.get("PERCH_E2E_MEM", "3800M")   # the 11a shows a little under 4 GB usable
NET = os.environ.get("PERCH_E2E_NET", "off")     # "on": the virtual machine reaches the outside network (updates run)
# PERCH_E2E_CHOICE: the answer to "Choose by number" of an older Perch's install question; empty: no such question
# a second plain Ubuntu ISO written raw to a virtual USB stick, for the check that Perch finds and starts it
RAW_ISO = os.environ.get("PERCH_E2E_RAW_ISO")
EXTRA = [os.path.join(WORK, "boot0.img"), os.path.join(WORK, "boot1.img")]  # stand-ins for mmcblk0boot0/1
orig_cmd = v0test.qemu_command


def my_cmd(sock, boot, stick=None, internal=None, smp=4, accel=None):
    cmd = orig_cmd(sock, boot, stick, internal, smp, accel)
    cmd[cmd.index("-m") + 1] = MEM
    if NET != "on":
        cmd = [("user,id=net0,restrict=on" if c == "user,id=net0" else c) for c in cmd]
    # guest memory statistics for the host (free, available, swap in and out), and a port the guest can log to
    cmd += ["-device", "virtio-balloon-pci,id=balloon0,guest-stats-polling-interval=5",
            "-device", "virtio-serial-pci", "-chardev", "file,id=guestlog,append=on,path=" + os.path.join(WORK, "guest.log"),
            "-device", "virtserialport,chardev=guestlog,name=perch.log"]
    if RAW_ISO:
        cmd += ["-drive", "if=none,format=raw,readonly=on,id=rawiso,file=" + RAW_ISO,
                "-device", "usb-storage,drive=rawiso"]
    for i, p in enumerate(EXTRA):
        cmd += ["-drive", "if=none,format=raw,id=x%d,file=%s" % (i, p), "-device", "virtio-blk-pci,drive=x%d" % i]
    return cmd


v0test.qemu_command = my_cmd
run = v0test.Run(WORK, IMG, None, 4)


def gpt_dump(path):
    return [{k: p[k] for k in ("num", "name", "type", "guid", "start", "size", "attrs")} for p in image.read_gpt(path)["parts"]]


def sha(path, start=0, nbytes=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        left = nbytes if nbytes is not None else os.path.getsize(path) - start
        while left > 0:
            c = f.read(min(left, 1 << 20))
            if not c:
                break
            h.update(c); left -= len(c)
    return h.hexdigest()


def state(path):
    parts = gpt_dump(path)
    out = {"gpt": parts, "sha": {}, "extra": {p: sha(p) for p in EXTRA}}
    for p in parts:
        if p["name"] == "PERCH-SWAP":
            # a system that swaps to it changes its contents: the GPT entry and the swap header page must stay
            out["sha"][p["name"]] = sha(path, p["start"] * 512, 4096)
        elif p["name"] != "PERCH":
            out["sha"][p["name"]] = sha(path, p["start"] * 512, p["size"] * 512)
    out["bundle"] = v0test.bundle_hashes(path)
    return out


def phase_install():
    shutil.rmtree(WORK, ignore_errors=True)
    run2 = v0test.Run(WORK, IMG, None, 4)
    globals()["run"] = run2
    shutil.copyfile(IMG, run2.usb)
    for p in [run2.internal] + EXTRA:
        with open(p, "wb") as f:
            f.truncate(32 << 30 if p == run2.internal else 8 << 20)
    st = "install"
    boot = fakefw.boot(run2.usb, run2.firmware_dir(st))
    s = v0test.Session(run2, st, "stick", boot, stick=run2.usb, internal=run2.internal, smp=8, accel="tcg,thread=multi")
    try:
        m = v0test.wait_menu(s)
        time.sleep(15)
        s.q.send_key("ret")
        choice = os.environ.get("PERCH_E2E_CHOICE", "")   # an older Perch asks which installer to copy; this one does not
        if choice:
            w = s.con.wait_for(r"Choose by number", 300, start=m.end())
            print(s.con.buf[m.end():][-900:])
            time.sleep(4)
            s.q.type_text(choice, delay=0.3); time.sleep(0.5); s.q.send_key("ret")
        else:
            w = m
        w = s.con.wait_for(r"Type ERASE", 300, start=w.end())
        print(s.con.buf[w.start() - 800:w.end()])
        time.sleep(4)
        s.q.type_text("ERASE", delay=0.3); time.sleep(0.5); s.q.send_key("ret")
        y = s.con.wait_for(r"Type yes", 120, start=w.end())
        time.sleep(3)
        s.q.type_text("yes", delay=0.3); time.sleep(0.5); s.q.send_key("ret")
        done = s.con.wait_for(r"Remove the USB stick", 3 * 3600, start=y.end())
        print("install finished:", bool(done))
        time.sleep(4)
        s.q.send_key("ret")
        print("qemu exit:", s.wait_exit(300))
    finally:
        s.close(kill=True)
    for p in gpt_dump(run2.internal):
        print(p)
    json.dump(state(run2.internal), open(os.path.join(WORK, "before.json"), "w"), indent=1)


def click(q, x, y, size):
    vx, vy = int(x * 32767 / size[0]), int(y * 32767 / size[1])
    q.execute("input-send-event", {"events": [{"type": "abs", "data": {"axis": "x", "value": vx}},
                                              {"type": "abs", "data": {"axis": "y", "value": vy}}]})
    time.sleep(0.3)
    for down in (True, False):
        q.execute("input-send-event", {"events": [{"type": "btn", "data": {"down": down, "button": "left"}}]})
        time.sleep(0.15)


def serve(s, pick, answers):
    """Command file loop: shot NAME | click X Y | key K... | type TEXT | quit"""
    cmdf = os.path.join(WORK, "cmd")
    size = None
    last = 0
    while s.con.p.poll() is None:
        if time.time() - last >= 15:   # the guest's memory, from the balloon driver
            last = time.time()
            try:
                st = s.q.execute("qom-get", {"path": "/machine/peripheral/balloon0", "property": "guest-stats"})
                with open(os.path.join(WORK, "mem.log"), "a") as f:
                    f.write("%d %s\n" % (last, json.dumps(st.get("stats", st))))
            except Exception as e:
                pass
        if not os.path.exists(cmdf):
            time.sleep(2)
            continue
        lines = open(cmdf).read().splitlines()
        os.unlink(cmdf)
        for line in lines:
            w = line.split(None, 1)
            if not w:
                continue
            if w[0] == "shot":
                path = os.path.join(WORK, "shot-%s.png" % w[1])
                s.q.screendump(path)
                size = qmp.png_size(path)
                print("shot", path, size, flush=True)
            elif w[0] == "click":
                if size is None:
                    p = os.path.join(WORK, "shot-tmp.png"); s.q.screendump(p); size = qmp.png_size(p)
                x, y = map(int, w[1].split())
                click(s.q, x, y, size)
            elif w[0] == "key":
                s.q.send_key(*w[1].split())
            elif w[0] == "type":
                s.q.type_text(w[1])
            elif w[0] == "serial":
                s.con.send(w[1].replace("\\n", "\n"))
            elif w[0] == "quit":
                s.q.execute("quit")
                return
            time.sleep(1)
        open(os.path.join(WORK, "cmd.done"), "w").write("ok\n")


def phase_menu(entry_rx, answer_yes):
    boot = fakefw.boot(run.internal, run.firmware_dir("ubuntu-%d" % time.time()))
    print(boot)
    # Perch starts from the internal disk; the stick with the installers stays plugged in, as on a Chromebook
    stick = run.usb if os.environ.get("PERCH_E2E_STICK", "1") == "1" and os.path.exists(run.usb) else None
    s = v0test.Session(run, "ubuntu", "x%d" % time.time(), boot, stick=stick, internal=run.internal, smp=8,
                       accel="tcg,thread=multi")
    try:
        view, entries, pos = v0test.menu_entries(s)
        for n, t in entries:
            print("entry", n, t)
        n, t = v0test.find_entry(entries, entry_rx)
        print("choosing", n, t, flush=True)
        s.con.send(n + "\n")
        if answer_yes:
            q = s.con.wait_for(r"Type yes, or press Enter to start Ubuntu|Ubuntu's installer will not be able|kexec: loaded", 600, start=pos)
            print(s.con.buf[pos:q.end()])
            print("GPT at the question:", [(p["num"], p["name"]) for p in gpt_dump(run.internal)], flush=True)
            if q and "Type yes" in q.group(0):
                time.sleep(qemutest.MENU_SETTLE)
                s.con.send("yes\n")
        k = s.con.wait_for(r"kexec: loaded|kexec -l failed|Boot failed", 600, start=pos)
        said = s.con.buf[pos:k.end() if k else None]
        print("GPT at kexec:", [(p["num"], p["name"]) for p in gpt_dump(run.internal)], flush=True)
        print("\n".join(l for l in said.splitlines() if re.match(r"\s+(kernel|initrd|dtb|tree|call|args)\b|ubuntu", l)), flush=True)
        serve(s, None, None)
        print("qemu exit:", s.wait_exit(60))
    finally:
        s.close(kill=True)


def phase_oldlayout():
    """The disk of an older Perch (an installer copy in partition 4): its menu lists and starts its installer; then
    the stick (PERCH_E2E_NEW_IMAGE, this build's) offers Update and Erase and reinstall; the erase flow (key e) gives
    the new layout, whose swap partition has nothing of the old installer, and a start from it lists no installer.
    Returns 0 only when every check passed."""
    new_image = os.environ.get("PERCH_E2E_NEW_IMAGE")
    if not new_image:
        raise SystemExit("PERCH_E2E_NEW_IMAGE: the image of this build, for the stick")
    shutil.copyfile(new_image, run.usb)          # phase install left the OLD image there
    results = []

    def check(label, cond):
        results.append(bool(cond))
        print("CHECK %s: %s" % ("ok" if cond else "FAILED", label), flush=True)

    old = gpt_dump(run.internal)
    print("old layout:", [(p["num"], p["name"], p["size"]) for p in old], flush=True)
    check("the old disk has an installer copy in partition 4", old[3]["name"] in ("DEBIAN-ISO", "PERCH-ISO"))
    boot = fakefw.boot(run.internal, run.firmware_dir("old-%d" % time.time()))
    s = v0test.Session(run, "old", "internal", boot, internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        view, entries, pos = v0test.menu_entries(s)
        for n, t in entries:
            print("old disk entry", n, t)
        check("the old disk's menu lists its installer", any("Install" in t for _n, t in entries))
        s.shot("old-menu")
        qemutest.power_off(s.con, pos)
        check("the old disk's Perch powers off from its menu", s.wait_exit(180) is not None)
    finally:
        s.close(kill=True)
    check("starting the old disk changed no partition entry", [{k: p[k] for k in ("num", "name", "type", "start", "size")} for p in gpt_dump(run.internal)]
          == [{k: p[k] for k in ("num", "name", "type", "start", "size")} for p in old])
    boot = fakefw.boot(run.usb, run.firmware_dir("reinstall-%d" % time.time()))
    s = v0test.Session(run, "reinstall", "stick", boot, stick=run.usb, internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        m = v0test.wait_menu(s)
        top = s.con.buf[:m.end()]
        check("the stick offers Update Perch (n)", re.search(r"n\) Update Perch on this Chromebook", top))
        check("the stick offers Erase and reinstall Perch (e)", re.search(r"e\) Erase and reinstall Perch \(erases the internal disk\)", top))
        s.shot("stick-menu")
        s.con.send("e\n")
        w = s.con.wait_for(r"Type ERASE", 300, start=m.end())
        check("key e asks for ERASE", w)
        if not w:
            return 1
        print(s.con.buf[w.start() - 1200:w.end()])
        time.sleep(4)
        s.con.send("ERASE\n")
        y = s.con.wait_for(r"Type yes", 120, start=w.end())
        time.sleep(3)
        s.con.send("yes\n")
        done = s.con.wait_for(r"Remove the USB stick", 3 * 3600, start=y.end() if y else w.end())
        check("the reinstall finished", done)
        time.sleep(4)
        s.con.send("\n")
        s.wait_exit(300)
    finally:
        s.close(kill=True)
    after = gpt_dump(run.internal)
    print("new layout:", [(p["num"], p["name"], p["type"], p["start"], p["size"]) for p in after])
    problems = v0test.check_install_layout(run.internal, run.usb)
    check("the layout is the new one: %s" % problems, not problems)
    check("swap signature %r" % (v0test.swap_signature(run.internal),), v0test.swap_signature(run.internal) == (b"SWAPSPACE2", b"PERCH-SWAP"))
    check("the old installer partition is gone", not any(p["name"] in ("DEBIAN-ISO", "PERCH-ISO") for p in after))
    # what the old installer left under the swap header: nothing of an ISO 9660 or a partition table in the swap partition
    sw = [p for p in after if p["name"] == "PERCH-SWAP"][0]
    with open(run.internal, "rb") as f:
        f.seek(sw["start"] * 512)
        head = f.read(1 << 20)
    check("the swap partition's first MiB is only the swap header", head[:1024] == b"\0" * 1024 and head[4096:] == b"\0" * (len(head) - 4096))
    if shutil.which("blkid"):
        part = os.path.join(WORK, "swap-part.img")
        with open(run.internal, "rb") as f, open(part, "wb") as o:
            f.seek(sw["start"] * 512)
            o.write(f.read(4 << 20))
        r = subprocess.run(["blkid", "-p", "-s", "TYPE", "-o", "value", part], capture_output=True, text=True)
        print("blkid -p on the swap partition:", r.stdout.strip(), r.returncode)
        check("blkid -p sees exactly swap", r.stdout.strip() == "swap")
    boot = fakefw.boot(run.internal, run.firmware_dir("new-%d" % time.time()))
    s = v0test.Session(run, "new", "internal", boot, internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        view, entries, pos = v0test.menu_entries(s)
        for n, t in entries:
            print("new disk entry", n, t)
        check("the new disk's menu lists no installer and no 'Built in'", not any("Install" in t for _n, t in entries) and "Built in" not in view)
        s.shot("new-menu")
        qemutest.power_off(s.con, pos)
        s.wait_exit(180)
    finally:
        s.close(kill=True)
    print("%d of %d checks passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


def phase_check():
    before = json.load(open(os.path.join(WORK, "before.json")))
    after = state(run.internal)
    ok_all = True
    for b in before["gpt"]:
        a = [x for x in after["gpt"] if x["num"] == b["num"]]
        ok = bool(a) and a[0] == b
        ok_all &= ok
        print("GPT entry %d %s: %s" % (b["num"], b["name"], "identical (type, GUID, start, size, attributes)" if ok else "CHANGED"))
    for n, h in before["sha"].items():
        ok = after["sha"].get(n) == h
        ok_all &= ok
        print("bytes of %s: %s" % (n, "identical" if ok else "CHANGED"))
    for n, h in before["bundle"].items():
        ok = after["bundle"].get(n) == h
        ok_all &= ok
        print("PERCH %s: %s" % (n, "identical" if ok else "CHANGED"))
    for p, h in before["extra"].items():
        ok = after["extra"][p] == h
        ok_all &= ok
        print("stand-in %s: %s" % (os.path.basename(p), "identical" if ok else "CHANGED"))
    print("new partitions:", [(x["num"], x["name"], x["start"], x["size"]) for x in after["gpt"] if x["num"] > 4])
    print("Perch's partitions and the stand-ins untouched:", ok_all)
    return 0 if ok_all else 1


if __name__ == "__main__":
    ph = sys.argv[1]
    if ph == "install":
        phase_install()
    elif ph == "ubuntu":
        phase_menu(os.environ.get("PERCH_E2E_ENTRY", r"^Install Ubuntu"), True)
    elif ph == "boot":
        phase_menu(sys.argv[2], False)
    elif ph == "oldlayout":
        sys.exit(phase_oldlayout())
    elif ph == "check":
        sys.exit(phase_check())
