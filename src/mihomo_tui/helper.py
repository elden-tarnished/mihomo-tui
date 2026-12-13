"""Validate bounded requests inside the separately installed Mihomo helper."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import admin, common, configs, network, pools, routing, settings, subscriptions


def admin_replace(path: Path, text: str, *, validate: bool = False) -> None:
    """Replace a fixed service file using the service account's permissions."""
    import stat  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(text)
            file.close()
            tmp.chmod(mode)
            if validate:
                check = common.run(
                    ["/usr/bin/mihomo", "-t", "-d", str(path.parent), "-f", str(tmp)],
                    env={**os.environ, "SAFE_PATHS": str(path.parent)},
                    timeout=45,
                )
                if check.returncode:
                    raise ValueError("config validation failed")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def admin_config_edit(text: str, edits: list[dict]) -> str:
    import yaml  # noqa: PLC0415

    if not isinstance(edits, list) or not 1 <= len(edits) <= 30:
        raise ValueError("invalid number of subscription edits")
    for edit in edits:
        if edit["operation"] == "create-independent-pool":
            text = pools.edit_pool_config(text, edit["pool"])
            continue
        if edit["operation"] in ("archive-pool", "restore-pool"):
            text = pools.edit_pool_visibility(text, edit["pool"], restore=edit["operation"] == "restore-pool")
            continue
        if edit["operation"] == "clear-pool":
            text = pools.edit_clear_pool(text, edit["pool"], edit["generation"])
            continue
        if edit["operation"] == "default-order":
            text = pools.edit_default_order(text, edit["routes"])
            continue
        if edit["operation"] == "traffic-mode":
            text = network.traffic_mode_text(text, tun=edit["tun"], port=edit.get("port"))
            continue
        if edit["operation"] == "ipv6":
            if not isinstance(edit.get("on"), bool):
                raise ValueError("IPv6 setting must be true or false")
            text = network.ipv6_text(text, edit["on"])
            continue
        name = edit["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,80}", name):
            raise ValueError("invalid subscription name")
        if edit["operation"] == "add":
            url, ua = edit["url"], edit["ua"]
            ver_agent = re.fullmatch(r"mihomo/[.0-9]{1,24}", ua)
            host = subscriptions.subscription_url(url)
            if len(url) > 8192 or not host or not (ver_agent or ua in ("clash-verge/v2.0.0", "v2rayN/7.0")):
                raise ValueError("invalid subscription URL or user agent")
            pool = edit.get("pool")
            if pool is not None:
                routing.pool_key(pool)
            text = subscriptions.edit_config(
                text, name, url, ua=ua, host=host, groups=pools.pool_sub_groups(pool)
            )
        elif edit["operation"] == "remove":
            providers = (yaml.safe_load(text) or {}).get("proxy-providers") or {}
            if (providers.get(name) or {}).get("type") != "http":
                raise ValueError("only HTTP subscription providers can be removed")
            text = subscriptions.remove_sub_text(text, name)
        elif edit["operation"] == "attach-pool":
            text = pools.attach_pool_subscription(text, edit["pool"], name)
        else:
            raise ValueError("unknown subscription operation")
    return text


def admin_links_path(files: dict[str, Path], provider: str) -> Path:
    if not settings.POOL_PROVIDER_RE.fullmatch(provider):
        raise ValueError("invalid pool provider")
    return files["links"].with_name(pools.pool_file_name(files["config"].read_text(), provider))


def admin_provider_path(files: dict[str, Path], provider: str) -> Path:
    import yaml  # noqa: PLC0415

    if not isinstance(provider, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,80}", provider):
        raise ValueError("invalid provider name")
    config = yaml.safe_load(files["config"].read_text()) or {}
    record = (config.get("proxy-providers") or {}).get(provider)
    if not isinstance(record, dict) or not isinstance(record.get("path"), str) or not record["path"]:
        raise ValueError("unknown provider")
    base = files["config"].parent.resolve()
    allowed = (base / "providers").resolve()
    raw = Path(record["path"])
    resolved = (raw if raw.is_absolute() else base / raw).resolve()
    if not resolved.is_relative_to(allowed):
        raise ValueError("provider path outside providers directory")
    return resolved


def admin_action(request: dict, files: dict[str, Path]):
    """Handle a bounded request from the picker. Paths and config fields are fixed."""
    import secrets  # noqa: PLC0415

    action = request["action"]
    conf = files["config"]
    if action in ("read", "read-pool-links", "read-provider"):
        label = "links" if action == "read-pool-links" else request.get("file", "provider")
        path = (
            admin_links_path(files, request["provider"])
            if action == "read-pool-links"
            else admin_provider_path(files, request["provider"])
            if action == "read-provider"
            else files[label]
        )
        try:
            return path.read_text()
        except FileNotFoundError:
            if request.get("missing_ok") is True and (label == "links" or action == "read-provider"):
                return ""
            raise
    if action in ("write-links", "write-pool-links"):
        path = (
            admin_links_path(files, request["provider"]) if action == "write-pool-links" else files["links"]
        )
        text = request["text"]
        if request.get("append") is True and path.exists():
            text = path.read_text() + text
        for line in text.split("\n"):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not settings.LINK_RE.fullmatch(line.strip()) or common.menu_text(line) != line:
                raise ValueError("provider accepts share links only")
        admin_replace(path, text)
    elif action == "delete-yaml-node":
        path = files["nodes"]
        admin_replace(path, configs.remove_yaml_node(path.read_text(), request["name"]))
    elif action == "delete-yaml-nodes":
        names = request["names"]
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
            raise ValueError("invalid node names")
        path = files["nodes"]
        new, _ = configs.remove_yaml_nodes(path.read_text(), set(names))
        admin_replace(path, new)
    elif action == "config":
        old = conf.read_text()
        if request["before"] != admin.file_digest(old):
            raise ValueError("the config changed while editing")
        new = admin_config_edit(old, request["edits"])
        if request["after"] != admin.file_digest(new):
            raise ValueError("picker and helper disagree on the config edit")
        for edit in request["edits"]:
            if edit["operation"] == "clear-pool":
                basename = pools.pool_file_name(new, routing.pool_key(edit["pool"]))
                if files["links"].with_name(basename).exists():
                    raise ValueError("there is already a file for the new pool generation")
        backup = conf.with_name(f"{conf.name}.pick-{secrets.token_hex(16)}.bak")
        admin_replace(backup, old)
        admin_replace(conf, new, validate=True)
        stale = sorted(
            conf.parent.glob(f"{conf.name}.pick-*.bak"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )[5:]
        for old_bak in stale:
            old_bak.unlink(missing_ok=True)
        return backup.name
    elif action == "rollback":
        name = request["backup"]
        if not re.fullmatch(r"config\.yaml\.pick-[0-9a-f]{32}\.bak", name):
            raise ValueError("invalid backup name")
        if request["after"] != admin.file_digest(conf.read_text()):
            raise ValueError("the config changed before rollback")
        admin_replace(conf, conf.with_name(name).read_text(), validate=True)
    else:
        raise ValueError("unknown administration action")
    return None


def admin_main() -> int:
    import fcntl  # noqa: PLC0415
    import pwd  # noqa: PLC0415

    if os.geteuid() != pwd.getpwnam("mihomo").pw_uid or Path(sys.argv[0]).resolve() != settings.ADMIN:
        print("administration helper must run as the Mihomo service account", file=sys.stderr)
        return 1
    try:
        data = sys.stdin.buffer.read(6 * settings.IMPORT_BYTES + 1)
        if len(data) > 6 * settings.IMPORT_BYTES:
            raise ValueError("request is too large")
        request = json.loads(data)
        with open(settings.ADMIN_FILES["config"].with_name(".mihomo-tui-admin.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            print(json.dumps(admin_action(request, settings.ADMIN_FILES)))
    except common.Fail:
        return 1
    except ValueError as error:
        print(str(error) or "could not validate the administration request", file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, subprocess.SubprocessError):
        print("could not validate or complete the administration request", file=sys.stderr)
        return 1
    return 0
