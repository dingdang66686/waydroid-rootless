#!/system/bin/sh
# Rootless pre-init for Android's second-stage init.
#
# This replaces the old static devstage.c PID-1 stub.  It runs as PID 1, sets
# up the pieces that Android's first stage would normally provide, and then
# execs init.  Everything here happens inside the container's user/mount
# namespaces; no host root, host binderfs or host /dev/socket is involved.
#
# The shell itself is loaded with the bootstrap linker because Android's
# regular linker lives in the runtime APEX, which init has not mounted yet.
# Every external command must therefore go through the same bootstrap linker.
BOOT=/system/bin/bootstrap/linker64
TOY=/system/bin/toybox
run() { "$BOOT" "$@" 2>/dev/null; }

# binderfs and the binder device links.  AOSP's init.rc mounts binderfs in the
# non-rootless path; this image was built for LXC with host binder nodes, so
# set it up here instead.
run "$TOY" mkdir -p /dev/binderfs
run "$TOY" mount -t binder binder /dev/binderfs
run "$TOY" chmod 0666 /dev/binderfs/binder /dev/binderfs/hwbinder /dev/binderfs/vndbinder

run "$TOY" ln -sf /dev/binderfs/binder /dev/binder
run "$TOY" ln -sf /dev/binderfs/hwbinder /dev/hwbinder
run "$TOY" ln -sf /dev/binderfs/vndbinder /dev/vndbinder
# Waydroid's patched HALs look for the old LXC host hwbinder name.
run "$TOY" ln -sf /dev/binderfs/hwbinder /dev/host_hwbinder

# The first stage normally mounts /mnt; zygote needs it for per-user storage.
run "$TOY" mount -t tmpfs -o mode=0755,uid=0,gid=1000,noexec,nosuid,nodev tmpfs /mnt
run "$TOY" chmod 0755 /mnt

# Android's first stage mounts a writable proc for netd's sysctls.  Podman
# leaves /proc/sys read-only, so lift that here.
run "$TOY" mount -o remount,rw /proc/sys

# Keep a fallback for podman/crun builds that do not honor
# --security-opt unmask=/sys/fs/cgroup.
if ! run "$TOY" touch /sys/fs/cgroup/.waydroid-write-test; then
    run "$TOY" mount -o remount,rw /sys/fs/cgroup
fi
run "$TOY" rm -f /sys/fs/cgroup/.waydroid-write-test

# ueventd does not see kernel uevents in podman's network namespace, so the
# input FIFO directory would otherwise be missing for hwcomposer.
run "$TOY" mkdir -p /dev/input
run "$TOY" chmod 0777 /dev/input

# Fallback route repair for hosts whose subuid range is too small for netd's
# per-UID rules.  With a 131072-UID map WD_GATEWAY is empty and this is a no-op.
if [ -n "$WD_GATEWAY" ]; then
    (
        i=0
        while [ "$i" -lt 60 ]; do
            run /system/bin/ip rule add pref 31000 from all lookup main
            run /system/bin/ip route replace default via "$WD_GATEWAY" dev eth0 onlink
            run /system/bin/ip route replace default via "$WD_GATEWAY" dev eth0 table 97 onlink
            i=$((i + 1))
            run "$TOY" sleep 2
        done
    ) &
fi

exec /init second_stage
