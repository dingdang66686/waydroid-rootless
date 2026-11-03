# Known issues — Waydroid rootless backend

Defect log for the rootless podman backend itself. Composer-side issues live
in `waylandcomposer/docs/known-issues.md` (§1–§38); entries recorded here are
ones that belong to the container runtime, not the display stack.

## 1. Rootless containers cannot load BPF: uninstalling an app crashed system_server (found, patched and verified 2026-11-03)

**Symptom.** Uninstalling any app from the Settings app killed system_server,
which took every app process down with it (`DeadSystemException`): all
windows disappeared and the launcher came back empty until apps were
resumed. `logcat -b crash` (container clock):

```
*** FATAL EXCEPTION IN SYSTEM PROCESS: NetworkStats
java.lang.RuntimeException: Error receiving broadcast
    Intent { act=android.intent.action.UID_REMOVED flg=0x5000010 (has extras) }
    in com.android.server.net.NetworkStatsService$4
    ...
Caused by: java.lang.NullPointerException: ... IBpfMap.forEach ...
    at com.android.server.net.NetworkStatsService.deleteKernelTagData(...)
    at com.android.server.net.NetworkStatsService.removeUidsLocked(...)
```

**Root cause.** A rootless container cannot load eBPF programs: the
unprivileged runtime never runs bpfloader, so `/sys/fs/bpf/` is completely
empty inside the container (0 entries, no `map_netd_*`). `bpf.progs_loaded=1`
is misleading — the property is set, but no maps are pinned. The tethering
APEX's `NetworkStatsService` opens its five BPF maps
(`mCookieTagMap`, `mStatsMapA/B`, `mUidCounterSetMap`, `mAppUidStatsMap`)
through its `Dependencies`, every open fails, and all five fields stay null.

When a package is uninstalled, the `UID_REMOVED` broadcast reaches
`NetworkStatsService$4` → `removeUidsLocked` → `deleteKernelTagData`, whose
first statement dereferences the null `mCookieTagMap` (`forEach`) → NPE in a
`FATAL EXCEPTION IN SYSTEM PROCESS` → system_server soft restart → every
running app gets `DeadSystemException`.

This is a rootless-runtime defect, not a composer or framework defect: the
composer process was untouched throughout, and `NetworkStatsService` is not
in `services.jar` — it ships in `/apex/com.android.tethering/javalib/service-connectivity.jar`
(`NetworkStatsServiceInitializer` is started by name from SystemServer; the
jar reaches system_server via the classpath fragments in
`/system/etc/classpaths/*.pb` and is mapped in the system_server process).
The framework already null-guards one of these maps (`setKernelCounterSet`
logs "Fail to set UidCounterSet: Null bpf map" and returns) but the delete
path never got the same treatment.

**Fix.** Two null guards added to `service-connectivity.jar` (smali patch,
2.5.2 toolchain), matching the existing `setKernelCounterSet` pattern:

- `NetworkStatsService.deleteKernelTagData(I)`: at entry, return when
  `mCookieTagMap` is null. All five maps come from the same `Dependencies`
  calls and are null together, so one guard covers the whole method
  (`mStatsMapA/B` via `deleteStatsMapTagData`, plus the
  `mUidCounterSetMap`/`mAppUidStatsMap` deletes).
- `NetworkStatsService.deleteStatsMapTagData(IBpfMap, I)`: at entry, return
  when the map argument is null.

Behavior when BPF is absent becomes "nothing to delete" — which is exactly
true, since the maps were never written either. Stats collection itself was
already empty in rootless (no BPF to record from), so nothing else changes.

**Validation.** Runtime-verified on the dev container (2026-11-03): uninstall
from the Settings app no longer crashes system_server — the app disappears
normally, the rest of the launcher stays intact, and the crash buffer stays
clean.

**Deployment.** Flattened APEX, no runtime signature checks: drop the
patched jar into the waydroid system overlay and restart the container:

```
~/.local/state/waydroid/overlay/system/apex/com.android.tethering/javalib/service-connectivity.jar
systemctl --user restart waydroid.service
```

Verified after restart: the overlay reaches the apex mount — `/apex/com.android.tethering/javalib/service-connectivity.jar`
and `/system/apex/...` both md5-match the patched jar — and the container
boots clean with the patched dex (ART re-dex2oats it once). Rollback: delete
the overlay directory and restart the container.

**Rebuilding the patched jar** (dev machine, tools under `~/workspace/fwbuild/dexmerge`
and `~/workspace/tools/dex-tools-v2.4/lib`):

1. Pull the current jar out of the container:
   `waydroid shell -- sh -c 'cat /apex/com.android.tethering/javalib/service-connectivity.jar' > sc.jar`
2. `baksmali` (org.jf 2.5.2, with the hiddenapi fix shadowing dexlib2 —
   plain 2.x fails on Android 13 dex access flags):
   `java -cp baksmali-2.5.2.jar:smali-2.5.2.jar:dexlib2-2.5.2.jar:util-2.5.2.jar:guava.jar:jcommander.jar:antlr-runtime-3.5.2.jar:hidfix-out org.jf.baksmali.Main d -o smali sc.jar`
3. Apply the two guards in `com/android/server/net/NetworkStatsService.smali`
   (rebranch to the methods' existing return labels; no new labels needed).
4. `smali a` back to `classes.dex`; assert the class list is unchanged
   (`DexMerger list` before/after).
5. Repack the jar preserving every other entry, with `classes.dex` stored
   uncompressed (same python repack as `waylandcomposer/framework/deploy-dev.sh`).

**Caveats / follow-ups.**

- An earlier system_server death the same morning (09:32:53 container time,
  ~8h behind host) scrolled out of the logcat buffer before its cause was
  captured. Presumed the same uninstall path on a first attempt; unproven.
- Other modular services in the same jar (or other apexes) may dereference
  their own null BpfMaps on less common paths. If another
  `FATAL EXCEPTION IN SYSTEM PROCESS` shows up after an unusual action,
  check for the same null-map pattern first (`/sys/fs/bpf/` empty is the
  tell).
- Upstream fix shape (for a future image rebuild): guard the whole
  BpfMap-dependent block on "maps failed to load" rather than per call site.
