"""Edit routing pools, membership and fallback order."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import admin, client, common, display, locking, routing, settings, storage


def pool_target(name: str | None, st: client.State) -> tuple[str, Path]:
    if name is None:
        return settings.LINKS_PROVIDER, settings.LINKS
    provider = routing.pool_key(name)
    if name not in routing.pool_names(st) or provider not in st.providers:
        common.die(f"no routing pool named '{name}'")
    return provider, pool_file(provider)


def pool_file_name(text: str, provider: str) -> str:
    import yaml  # noqa: PLC0415

    config = yaml.safe_load(text) or {}
    record = (config.get("proxy-providers") or {}).get(provider) or {}
    path = record.get("path") or ""
    basename = path.removeprefix("./providers/")
    match = settings.POOL_FILE_RE.fullmatch(basename)
    if record.get("type") != "file" or path == basename or not match or match[1] != provider:
        raise ValueError("unknown pool provider")
    return basename


def pool_file(provider: str) -> Path:
    try:
        return settings.LINKS.with_name(pool_file_name(admin.read_root_file(settings.CONF), provider))
    except ValueError as error:
        common.die(str(error))


def config_section_end(lines: list[str], key: str) -> int:
    if f"{key}:" not in lines:
        common.die(f"config edit: no top-level '{key}:'")
    start = lines.index(f"{key}:") + 1
    end = next((i for i in range(start, len(lines)) if re.match(r"[A-Za-z]", lines[i])), len(lines))
    while end > start and not lines[end - 1].strip():
        end -= 1
    return end


def _yaml_quote(text: str) -> str:
    """Quote a YAML double-quoted scalar without emitting invalid UTF-16 surrogates for non-BMP chars."""
    return json.dumps(text, ensure_ascii=all(ord(c) <= 0xFFFF for c in text))


def group_flow_list(lines: list[str], group: str, field: str):
    import yaml  # noqa: PLC0415

    forms = dict.fromkeys(
        (group, _yaml_quote(group), json.dumps(group, ensure_ascii=False), json.dumps(group))
    )
    spellings = "|".join(re.escape(s) for s in forms)
    start = re.compile(rf"\s*- name: (?:{spellings})(?:\s|$)")
    i = next((i for i, line in enumerate(lines) if start.match(line)), -1)
    if i < 0:
        common.die(f"config edit: group '{group}' not found")
    for j in range(i + 1, len(lines)):
        if re.match(r"\s*- name:|[A-Za-z]", lines[j]):
            break
        if match := re.match(rf"(\s*{field}:\s*)(\[.*)$", lines[j]):
            node = yaml.compose(match[2], Loader=yaml.SafeLoader)
            if not isinstance(node, yaml.SequenceNode):
                break
            return j, len(match[1]), node
    common.die(f"config edit: group '{group}' has no '{field}: [...]' line")


def append_group_item(lines: list[str], group: str, field: str, item: str) -> None:
    i, offset, node = group_flow_list(lines, group, field)
    close = offset + node.end_mark.index - 1
    before = lines[i][:close].rstrip()
    comma = ", " if node.value and not before.endswith(",") else ""
    lines[i] = f"{before}{comma}{item}{lines[i][close:]}"


def fallback_routes(groups: dict[str, dict], *, runtime: bool = False) -> dict[str, str]:
    """Eligible automatic routes, keyed by Mihomo group name."""
    members = groups.get(settings.GROUP, {}).get("all" if runtime else "proxies") or []
    options = {}
    for route in members:
        if route not in settings.BUILTIN_POOLS and not route.startswith(settings.POOL_PREFIX):
            continue
        label = display.pool_label(route)
        target = route if route in settings.BUILTIN_POOLS else routing.pool_auto_route(label)
        if groups.get(target, {}).get("type") == ("URLTest" if runtime else "url-test"):
            options[target] = label
    return options


def write_default_order(lines: list[str], routes: list[str]) -> None:
    i, offset, node = group_flow_list(lines, "MAIN", "proxies")
    sequence = ", ".join(
        route if route in settings.BUILTIN_POOLS else json.dumps(route, ensure_ascii=False)
        for route in routes
    )
    lines[i] = f"{lines[i][:offset]}[{sequence}]{lines[i][offset + node.end_mark.index :]}"


def edit_default_order(text: str, routes: list[str]) -> str:
    import yaml  # noqa: PLC0415

    config = yaml.safe_load(text) or {}
    groups = {group["name"]: group for group in config.get("proxy-groups") or []}
    allowed = fallback_routes(groups)
    if groups.get("MAIN", {}).get("type") != "fallback":
        common.die("Failover requires a Mihomo fallback group")
    if (
        not isinstance(routes, list)
        or not routes
        or not all(isinstance(route, str) for route in routes)
        or len(set(routes)) != len(routes)
        or not all(route in allowed for route in routes)
    ):
        common.die("Choose one or more different pools for failover")
    lines = text.split("\n")
    write_default_order(lines, routes)
    return "\n".join(lines)


@locking.edit_lock
def set_default_order(routes: list[str]) -> None:
    if not settings.TEST_INSTANCE and not admin.admin_enabled():
        common.die("install the Mihomo administration helper before editing failover")
    old = admin.read_root_file(settings.CONF)
    new = edit_default_order(old, routes)
    if new != old:
        storage.apply_config(new, old=old, edits=[{"operation": "default-order", "routes": routes}])
        common.say("Saved fallback order")


def edit_pool_visibility(text: str, name: str, *, restore: bool) -> str:
    """Remove or restore the selector entry while retaining pool membership and profiles."""
    import yaml  # noqa: PLC0415

    provider, route, auto = routing.pool_key(name), routing.pool_route(name), routing.pool_auto_route(name)
    config = yaml.safe_load(text) or {}
    groups = {group["name"]: group for group in config.get("proxy-groups") or []}
    selector, automatic = groups.get(route, {}), groups.get(auto, {})
    pool_file_name(text, provider)
    if (
        selector.get("type") != "select"
        or automatic.get("type") != "url-test"
        or auto not in (selector.get("proxies") or [])
        or provider not in (selector.get("use") or [])
        or provider not in (automatic.get("use") or [])
    ):
        common.die(f"no managed routing pool named '{name}'")

    lines = text.split("\n")
    i, offset, node = group_flow_list(lines, settings.GROUP, "proxies")
    items = node.value
    matches = [index for index, item in enumerate(items) if item.value == route]
    if restore:
        if matches:
            common.die(f"routing pool '{name}' is already active")
        append_group_item(lines, settings.GROUP, "proxies", _yaml_quote(route))
    else:
        if len(matches) != 1 or not any(item.value == "MAIN" for item in items):
            common.die(f"could not remove routing pool '{name}' from the default selector")
        j = matches[0]
        if j < len(items) - 1:
            start, end = items[j].start_mark.index, items[j + 1].start_mark.index
        else:
            start, end = items[j - 1].end_mark.index, items[j].end_mark.index
        lines[i] = lines[i][: offset + start] + lines[i][offset + end :]
        fallback = groups.get("MAIN", {}).get("proxies") or []
        if auto in fallback or route in fallback:
            remaining = [candidate for candidate in fallback if candidate not in (auto, route)]
            write_default_order(lines, remaining or [r for r in settings.BUILTIN_POOLS if r in groups])
    return "\n".join(lines)


def edit_clear_pool(text: str, name: str, generation: str) -> str:
    """Point at a fresh file and detach subscriptions in a single config edit."""
    provider = routing.pool_key(name)
    if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
        raise ValueError("invalid pool generation")
    basename = pool_file_name(text, provider)
    path = f"    path: ./providers/{basename}\n"
    if text.count(path) != 1:
        common.die("could not locate the pool file path in the config")
    lines = text.replace(path, f"    path: ./providers/{provider}-{generation}.txt\n", 1).split("\n")
    for group in (routing.pool_route(name), routing.pool_auto_route(name)):
        i, offset, node = group_flow_list(lines, group, "use")
        if not any(item.value == provider for item in node.value):
            common.die("could not locate the file provider in the pool")
        lines[i] = f"{lines[i][:offset]}[{provider}]{lines[i][offset + node.end_mark.index :]}"
    return "\n".join(lines)


def attach_pool_subscription(text: str, pool: str, provider: str) -> str:
    import yaml  # noqa: PLC0415

    pool_file_name(text, routing.pool_key(pool))
    config = yaml.safe_load(text) or {}
    if (
        not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,80}", provider)
        or ((config.get("proxy-providers") or {}).get(provider) or {}).get("type") != "http"
    ):
        common.die("only named HTTP subscription providers can be attached")
    lines = text.split("\n")
    for group in (routing.pool_route(pool), routing.pool_auto_route(pool)):
        _, _, node = group_flow_list(lines, group, "use")
        if not any(item.value == provider for item in node.value):
            append_group_item(lines, group, "use", provider)
    return "\n".join(lines)


def edit_pool_config(text: str, name: str) -> str:
    import yaml  # noqa: PLC0415

    provider, group = routing.pool_key(name), routing.pool_route(name)
    previous = yaml.safe_load(text) or {}
    groups = {g["name"]: g for g in previous.get("proxy-groups") or []}
    providers = previous.get("proxy-providers") or {}
    auto = routing.pool_auto_route(name)
    if group in groups or auto in groups or provider in providers:
        common.die(f"routing pool '{name}' already exists")

    lines = text.split("\n")
    end = config_section_end(lines, "proxy-providers")
    lines[end:end] = [
        "",
        f"  {provider}:",
        "    type: file",
        f"    path: ./providers/{provider}.txt",
        "    health-check:",
        "      enable: true",
        f"      url: {settings.TEST_URL}",
        "      expected-status: 204",
        "      interval: 900",
        "      lazy: false",
    ]
    end = config_section_end(lines, "proxy-groups")
    lines[end:end] = [
        "",
        f"  - name: {_yaml_quote(group)}",
        "    type: select",
        f"    proxies: [{_yaml_quote(auto)}]",
        f"    use: [{provider}]",
        "    empty-fallback: REJECT",
        f"  - name: {_yaml_quote(auto)}",
        "    type: url-test",
        f"    use: [{provider}]",
        "    empty-fallback: REJECT",
        f"    url: {settings.TEST_URL}",
        "    expected-status: 204",
        "    interval: 60",
        "    lazy: true",
    ]
    append_group_item(lines, settings.GROUP, "use", provider)
    append_group_item(lines, settings.GROUP, "proxies", _yaml_quote(group))
    return "\n".join(lines)


@locking.edit_lock
def create_pool(name: str) -> None:
    if not settings.TEST_INSTANCE and not admin.admin_enabled():
        common.die("install the Mihomo administration helper before creating pools")
    old = admin.read_root_file(settings.CONF)
    new = edit_pool_config(old, name)
    storage.apply_config(new, old=old, edits=[{"operation": "create-independent-pool", "pool": name}])
    for _ in range(20):
        if client.api(f"/proxies/{client.q(routing.pool_route(name))}")[0] == 200:
            common.say(f"Created routing pool '{name}'")
            return
        time.sleep(0.25)
    common.die(f"saved routing pool '{name}', but mihomo has not exposed it yet")


@locking.edit_lock
def set_pool_visibility(name: str, *, restore: bool = False) -> None:
    if not settings.TEST_INSTANCE and not admin.admin_enabled():
        common.die("install the Mihomo administration helper before managing pools")
    old = admin.read_root_file(settings.CONF)
    new = edit_pool_visibility(old, name, restore=restore)
    operation = "restore-pool" if restore else "archive-pool"
    storage.apply_config(new, old=old, edits=[{"operation": operation, "pool": name}])
    common.say(f"{'Restored' if restore else 'Removed'} routing pool '{name}'")


@locking.edit_lock
def clear_pool(name: str) -> None:
    import secrets  # noqa: PLC0415

    st = client.State.load()
    provider, old_path = pool_target(name, st)
    if not settings.TEST_INSTANCE and not admin.admin_enabled():
        common.die("install the Mihomo administration helper before managing pools")
    with locking.locked_file(storage.stars_file().with_suffix(".lock"), "another star update is in progress"):
        starred = storage.load_stars()
        kept_lines: list[str] = []
        if starred:
            current = admin.read_root_file(old_path, missing_ok=True)
            seen_names: set[str] = set()
            for line in current.splitlines():
                stripped = line.strip()
                if (
                    settings.LINK_RE.fullmatch(stripped)
                    and (node_name := routing.link_name(stripped)) in starred
                    and node_name not in seen_names
                ):
                    kept_lines.append(stripped)
                    seen_names.add(node_name)
        old = admin.read_root_file(settings.CONF)
        generation = secrets.token_hex(16)
        new = edit_clear_pool(old, name, generation)
        backup = storage.apply_config(
            new, old=old, edits=[{"operation": "clear-pool", "pool": name, "generation": generation}]
        )
        if kept_lines:
            kept_names = {routing.link_name(line) for line in kept_lines}
            try:
                new_path = pool_file(provider)
                storage.replace_managed_file(new_path, "\n".join(kept_lines) + "\n")
                if client.api(f"/providers/proxies/{client.q(provider)}", "PUT", timeout=15)[0] != 204:
                    client.restart()
                status_read, loaded = client.api(f"/providers/proxies/{client.q(provider)}")
                loaded_names = {
                    node["name"]
                    for node in ((loaded or {}).get("proxies") or [])
                    if isinstance(node, dict) and node.get("name")
                }
                if status_read != 200 or not kept_names <= loaded_names:
                    common.die("Mihomo did not load all starred configs")
            except (common.Fail, OSError, KeyboardInterrupt):
                if admin.admin_enabled():
                    admin.admin_call("rollback", backup=Path(backup).name, after=admin.file_digest(new))
                else:
                    storage.replace_managed_file(settings.CONF, admin.read_root_file(Path(backup)))
                client.restart()
                common.die(
                    f"Could not restore starred configs in pool '{name}'. Restored the previous config."
                )
            proxies = client.get("/proxies")["proxies"]
            route = routing.pool_route(name)
            now_in_pool = (proxies.get(route) or {}).get("now")
            if now_in_pool and now_in_pool != routing.pool_auto_route(name) and now_in_pool not in kept_names:
                client.api(f"/proxies/{client.q(route)}", "PUT", {"name": routing.pool_auto_route(name)})
                client.api("/connections", "DELETE")
            noun = "config" if len(kept_lines) == 1 else "configs"
            common.say(f"Cleared routing pool '{name}' (kept {len(kept_lines)} starred {noun}).")
        else:
            if client.get("/proxies")["proxies"][settings.GROUP].get("now") == routing.pool_route(name):
                client.set_to("MAIN")
            common.say(f"Cleared routing pool '{name}'. Paste fresh configs with Import from clipboard.")


def pool_sub_groups(pool: str | None) -> tuple[str, ...]:
    return (
        (*settings.SUB_GROUPS, routing.pool_route(pool), routing.pool_auto_route(pool))
        if pool is not None
        else settings.SUB_GROUPS
    )


def select_pool(name: str, choice: str | None = None) -> None:
    st = client.State.load()
    pool_target(name, st)
    route = routing.pool_route(name)
    status, _ = client.api(
        f"/proxies/{client.q(route)}", "PUT", {"name": choice or routing.pool_auto_route(name)}
    )
    if status != 204:
        common.die(f"could not select the route in pool '{name}'")
    client.set_to(route)


def configured_pool_providers(name: str) -> set[str]:
    import yaml  # noqa: PLC0415

    config = yaml.safe_load(admin.read_root_file(settings.CONF)) or {}
    group = next(
        (g for g in config.get("proxy-groups") or [] if g.get("name") == routing.pool_route(name)), {}
    )
    return set(group.get("use") or [])
