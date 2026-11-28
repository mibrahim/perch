# Added by Perch (menu letter g): initramfs-tools reads the files of conf/conf.d at the start of its init.
if [ -x /perch-log/busybox ]; then /perch-log/busybox sh /perch-log/start || true; fi
