# Copyright 2026 The Waydroid contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Multi-instance path, naming, and discovery helpers."""
import configparser
import os
import re

DEFAULT_NAME = "default"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def validate_name(name):
    """Validate an instance name and return it."""
    if not name or name == "instances" or not _NAME_RE.match(name):
        raise ValueError(
            "Invalid instance name {!r}: use 1-32 lowercase [a-z0-9_-] "
            "characters starting with [a-z0-9], and not 'instances'".format(name))
    return name


def is_default(name):
    return not name or name == DEFAULT_NAME


def resolve_name(args=None):
    """Resolve active instance name: -n/--instance > WAYDROID_INSTANCE > default."""
    name = getattr(args, "instance", None) or os.environ.get("WAYDROID_INSTANCE") or DEFAULT_NAME
    if name != DEFAULT_NAME:
        validate_name(name)
    return name


def state_base():
    """Return the base user state directory holding default and instances/."""
    base = (os.environ.get("WAYDROID_STATE_BASE")
            or os.environ.get("WAYDROID_WORK")
            or os.path.join(
                os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                "waydroid"))
    return os.path.normpath(os.path.expanduser(base))


def instances_dir(base=None):
    return os.path.join(base or state_base(), "instances")


def instance_work_dir(name, base=None):
    base = base or state_base()
    if is_default(name):
        return base
    validate_name(name)
    return os.path.join(base, "instances", name)


def work_dir(args=None):
    """Return the $WORK override for the active instance, or '' for system default."""
    name = resolve_name(args)
    if is_default(name):
        work = os.environ.get("WAYDROID_WORK") or os.environ.get("WAYDROID_STATE_BASE") or ""
        return os.path.normpath(os.path.expanduser(work)) if work else ""
    return os.path.join(state_base(), "instances", name)


def dbus_suffix(args=None):
    name = resolve_name(args)
    return "" if is_default(name) else "." + name


def container_bus_name(args=None):
    return "id.waydro.Container" + dbus_suffix(args)


def session_bus_name(args=None):
    return "id.waydro.Session" + dbus_suffix(args)


def systemd_unit(args=None):
    name = resolve_name(args)
    return "waydroid.service" if is_default(name) else "waydroid@{}.service".format(name)


def default_podman_name(name):
    return "waydroid" if is_default(name) else "waydroid-{}".format(name)


def default_data_volume(name):
    return "waydroid-data" if is_default(name) else "waydroid-{}-data".format(name)


def default_overlay_prefix(name):
    return ("localhost/waydroid-overlay"
            if is_default(name)
            else "localhost/waydroid-overlay-{}".format(name))


def bool_setting(value, default):
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("true", "1", "yes")


def desktop_entries_enabled(args, cfg):
    return bool_setting(
        cfg["waydroid"].get("desktop_entries"),
        is_default(resolve_name(args)))


def host_services_enabled(args, cfg):
    return bool_setting(
        cfg["waydroid"].get("host_services"),
        is_default(resolve_name(args)))


def list_instance_names(base=None):
    """Return discovered instance names ('default' first if present)."""
    base = base or state_base()
    names = []
    if os.path.isfile(os.path.join(base, "waydroid.cfg")):
        names.append(DEFAULT_NAME)
    inst_root = instances_dir(base)
    if os.path.isdir(inst_root):
        for entry in sorted(os.listdir(inst_root)):
            if _NAME_RE.match(entry) and entry != DEFAULT_NAME:
                cfg_path = os.path.join(inst_root, entry, "waydroid.cfg")
                if os.path.isfile(cfg_path):
                    names.append(entry)
    return names


def next_adb_port(base=None, start=5555):
    """Return the lowest unused ADB TCP port >= start across known instances."""
    base = base or state_base()
    used = set()
    for name in list_instance_names(base):
        cfg_path = os.path.join(instance_work_dir(name, base), "waydroid.cfg")
        cp = configparser.ConfigParser()
        if cp.read(cfg_path) and "waydroid" in cp:
            raw = cp["waydroid"].get("podman_adb_port")
            if raw is None or raw == "":
                raw = "5555" if is_default(name) else "0"
            try:
                port = int(raw)
                if port > 0:
                    used.add(port)
            except ValueError:
                pass
    port = start
    while port in used:
        port += 1
    return port
