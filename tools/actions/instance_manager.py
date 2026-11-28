# Copyright 2026 The Waydroid contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI actions for managing isolated rootless Waydroid instances."""
import configparser
import copy
import os
import shutil
import subprocess

import tools.config
from tools import helpers
from tools.helpers import instance as _instance


def _instance_args(base_args, name):
    """Clone base_args pointing at a specific instance's work/config/log."""
    inst_args = copy.copy(base_args)
    inst_args.instance = name
    work = _instance.instance_work_dir(name)
    inst_args.work = work
    inst_args.config = os.path.join(work, "waydroid.cfg")
    inst_args.log = os.path.join(work, "waydroid.log")
    return inst_args


def _load_raw_cfg(cfg_path):
    cp = configparser.ConfigParser()
    if os.path.isfile(cfg_path):
        cp.read(cfg_path)
    if "waydroid" not in cp:
        cp["waydroid"] = {}
    return cp


def _count_binds(args, cfg):
    path = cfg["waydroid"].get("podman_binds_file") or ""
    if path:
        path = os.path.expanduser(os.path.expandvars(path))
        if not os.path.isabs(path):
            path = os.path.join(args.work, path)
    else:
        path = os.path.join(args.work, "binds.conf")
    if not os.path.isfile(path):
        return 0
    count = 0
    with open(path) as f:
        for line in f:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                count += 1
    return count


def _volume_mountpoint(name):
    result = subprocess.run(
        ["podman", "volume", "inspect", "-f", "{{.Mountpoint}}", name],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def _ensure_volume(name):
    exists = subprocess.run(["podman", "volume", "exists", name],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    if exists.returncode == 0:
        return
    res = subprocess.run(["podman", "volume", "create", name],
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            "Failed to create podman volume {}: {}".format(
                name, (res.stderr or res.stdout).strip()))


def list_instances(args):
    active = _instance.resolve_name(args)
    names = _instance.list_instance_names()
    if not names:
        print("No initialized Waydroid instances found under {}".format(
            _instance.state_base()))
        return

    rows = []
    for name in names:
        ia = _instance_args(args, name)
        cfg = _load_raw_cfg(ia.config)
        sec = cfg["waydroid"]
        backend_name = sec.get("container_backend") or "lxc"
        try:
            state = helpers.runtime.get(ia).status(ia)
        except Exception:
            state = "UNKNOWN"
        if backend_name == "podman":
            cname = sec.get("podman_name") or _instance.default_podman_name(name)
            vol = sec.get("podman_data_volume") or _instance.default_data_volume(name)
            adb = sec.get("podman_adb_port")
            if adb is None or adb == "":
                adb = "5555" if _instance.is_default(name) else "0"
            image = sec.get("podman_image") or "-"
            binds = str(_count_binds(ia, cfg))
        else:
            cname = "waydroid"
            vol = "-"
            adb = "-"
            image = "(lxc)"
            binds = "-"
        marker = "* " if name == active else "  "
        rows.append((marker + name, state, cname, vol, adb, binds, image))

    headers = ("  NAME", "STATE", "CONTAINER", "VOLUME", "ADB", "BINDS", "IMAGE")
    widths = [max(len(h), *(len(r[i]) for r in rows))
              for i, h in enumerate(headers)]
    fmt = "  ".join("{:<" + str(w) + "}" for w in widths[:-1]) + "  {}"
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))


def create(args):
    name = _instance.validate_name(args.name)
    if _instance.is_default(name):
        raise RuntimeError("'default' is reserved; choose a named instance")

    ia = _instance_args(args, name)
    if os.path.exists(ia.config):
        raise RuntimeError(
            "Instance {!r} already exists at {}".format(name, ia.work))

    src_name = args.clone_from or _instance.DEFAULT_NAME
    if args.clone_from:
        _instance.validate_name(src_name) if not _instance.is_default(src_name) else None
    src_args = _instance_args(args, src_name)
    src_exists = os.path.isfile(src_args.config)
    if args.clone_from and not src_exists:
        raise RuntimeError("Source instance {!r} does not exist".format(src_name))
    src_cfg = _load_raw_cfg(src_args.config) if src_exists else None

    image = args.image or (src_cfg["waydroid"].get("podman_image") if src_cfg else "") or ""
    if not image:
        raise RuntimeError(
            "No OCI image specified; pass --image <ref> or initialize 'default' first")

    volume = args.volume or _instance.default_data_volume(name)
    adb_port = str(args.adb_port if args.adb_port is not None
                   else _instance.next_adb_port())

    if args.clone_from:
        src_status = helpers.runtime.get(src_args).status(src_args)
        if src_status != "STOPPED":
            raise RuntimeError(
                "Source instance {!r} is {}; stop it before cloning".format(
                    src_name, src_status))
        src_vol = (src_cfg["waydroid"].get("podman_data_volume")
                   or _instance.default_data_volume(src_name))
        src_mp = _volume_mountpoint(src_vol)
        if not src_mp or not os.path.isdir(src_mp):
            raise RuntimeError(
                "Source volume {!r} not found or empty".format(src_vol))
        _ensure_volume(volume)
        dst_mp = _volume_mountpoint(volume)
        if not dst_mp:
            raise RuntimeError("Could not inspect volume {}".format(volume))
        res = subprocess.run(
            ["podman", "unshare", "cp", "-a", "--reflink=auto",
             src_mp + "/.", dst_mp + "/"],
            capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                "Failed to clone volume {} -> {}: {}".format(
                    src_vol, volume, (res.stderr or res.stdout).strip()))
    else:
        _ensure_volume(volume)

    os.makedirs(ia.work, mode=0o700, exist_ok=True)
    cfg = configparser.ConfigParser()
    cfg["waydroid"] = {
        "container_backend": "podman",
        "podman_name": _instance.default_podman_name(name),
        "podman_image": image,
        "podman_data_volume": volume,
        "podman_adb_port": adb_port,
        "podman_binderfs": "container",
        "podman_uid_map": "auto",
        "podman_wayland_socket": args.wayland or "auto",
        "mount_overlays": "False" if args.no_overlay else "True",
        "desktop_entries": "True" if args.desktop_entries else "False",
        "host_services": "True" if args.host_services else "False",
    }
    if src_cfg:
        for key in ("arch", "vendor_type", "binder_protocol",
                    "service_manager_protocol", "podman_image_remote"):
            val = src_cfg["waydroid"].get(key)
            if val:
                cfg["waydroid"][key] = val
    tools.config.save(ia, cfg)

    src_base_prop = os.path.join(src_args.work, "waydroid_base.prop")
    dst_base_prop = os.path.join(ia.work, "waydroid_base.prop")
    if os.path.isfile(src_base_prop) and not os.path.exists(dst_base_prop):
        shutil.copy2(src_base_prop, dst_base_prop)

    binds_path = os.path.join(ia.work, "binds.conf")
    if not os.path.exists(binds_path):
        with open(binds_path, "w") as f:
            f.write(
                "# Per-instance bind mounts: <host_path>:<container_path>[:ro|rw]\n"
                "# Prefix host_path with '?' to skip when the source is absent.\n")

    print("Created instance {!r}:".format(name))
    print("  work:      {}".format(ia.work))
    print("  container: {}".format(cfg["waydroid"]["podman_name"]))
    print("  volume:    {}".format(volume))
    print("  image:     {}".format(image))
    print("  adb_port:  {}".format(adb_port))
    print("  binds:     {}".format(binds_path))
    print("Next:")
    print("  systemctl --user start waydroid@{}.service".format(name))
    print("  eval \"$(waydroid instance env {})\"".format(name))


def remove(args):
    name = _instance.validate_name(args.name)
    if _instance.is_default(name):
        raise RuntimeError("Refusing to remove the 'default' instance")

    ia = _instance_args(args, name)
    if not os.path.isdir(ia.work):
        raise RuntimeError("Instance {!r} does not exist".format(name))

    cfg = _load_raw_cfg(ia.config)
    cname = cfg["waydroid"].get("podman_name") or _instance.default_podman_name(name)
    vol = cfg["waydroid"].get("podman_data_volume") or _instance.default_data_volume(name)

    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "stop", _instance.systemd_unit(ia)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["podman", "rm", "-f", cname],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    shutil.rmtree(ia.work)
    print("Removed instance {!r} ({})".format(name, ia.work))

    if args.purge_data:
        res = subprocess.run(["podman", "volume", "rm", "-f", vol],
                             capture_output=True, text=True)
        if res.returncode == 0:
            print("Removed volume {}".format(vol))
        else:
            raise RuntimeError(
                "Failed to remove volume {}: {}".format(
                    vol, (res.stderr or res.stdout).strip()))
    else:
        print("Kept volume {} (pass --purge-data to remove)".format(vol))


def env(args):
    name = args.name
    if _instance.is_default(name):
        print("unset WAYDROID_INSTANCE")
        return
    _instance.validate_name(name)
    ia = _instance_args(args, name)
    if not os.path.isfile(ia.config):
        raise RuntimeError("Instance {!r} does not exist ({})".format(name, ia.config))
    print("export WAYDROID_INSTANCE={}".format(name))
