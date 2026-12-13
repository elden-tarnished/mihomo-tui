"""Manage HTTP providers and their references in the Mihomo configuration."""

from __future__ import annotations

import contextlib
import json
import re
import time
from pathlib import Path

from . import admin, client, common, links, locking, network, pools, routing, settings, storage


def count_nodes(body: str) -> int:
    """Nodes in a subscription body: Clash YAML `proxies:` or a (base64) link list."""
    import base64  # noqa: PLC0415

    try:
        import yaml  # noqa: PLC0415  (only adding a subscription needs PyYAML)

        d = yaml.safe_load(body)
        if isinstance(d, dict):
            proxies = d.get("proxies")
            return sum(isinstance(node, dict) for node in proxies) if isinstance(proxies, list) else 0
    except Exception:  # not YAML (or no PyYAML): try links
        pass
    with contextlib.suppress(ValueError):  # not base64: count the links as they are
        body = base64.b64decode(body.strip() + "==").decode()
    return sum(bool(settings.LINK_RE.fullmatch(line.strip())) for line in body.splitlines())


def host_of(url: str) -> str:
    return subscription_url(url)


def edit_config(text: str, name: str, url: str, *, ua: str, host: str, groups) -> str:
    """Text edit of config.yaml that keeps its comments: provider block at the
    end of proxy-providers, name appended to the `use: [...]` of each group,
    and the sub's host resolved by the same domestic DNS as "+.ir" (it is
    fetched DIRECT; avoids the respect-rules bootstrap loop). Checked with PyYAML."""
    import yaml  # noqa: PLC0415  (only adding a subscription needs PyYAML)

    d = yaml.safe_load(text) or {}
    lines = text.split("\n")

    def top(i: int) -> bool:
        return re.match(r"[A-Za-z]", lines[i]) is not None

    if name in (d.get("proxy-providers") or {}):
        common.die(f"config edit: provider '{name}' exists")
    # 1) provider block
    if "proxy-providers:" not in lines:
        common.die("config edit: no top-level 'proxy-providers:'")
    i = lines.index("proxy-providers:")
    j = next((k for k in range(i + 1, len(lines)) if top(k)), len(lines))
    while j > i + 1 and not lines[j - 1].strip():
        j -= 1
    # A recreated provider can keep its old cache for hours if its name was reused.
    # Include the pool and source in the path so stale content stays out of the pool.
    pool = next((group for group in groups if group.startswith(settings.POOL_PREFIX)), "")
    # Preserve the old marker text so existing helpers produce the same config digest.
    cache = f"{name}-{admin.file_digest(pool + chr(0) + url)[:16]}" if pool else name
    lines[j:j] = [
        "",
        "  # added by mihomo-tui",
        f"  {name}:",
        "    type: http",
        f"    url: {json.dumps(url)}",
        f"    path: ./providers/{cache}.yaml",
        "    interval: 21600",
        "    proxy: DIRECT",
        "    header:",
        f"      User-Agent: [{json.dumps(ua)}]",
        f"    exclude-filter: {json.dumps(settings.EXCLUDE_FILTER, ensure_ascii=False)}",
        "    health-check:",
        "      enable: true",
        f"      url: {settings.TEST_URL}",
        "      expected-status: 204",
        "      interval: 900",
        "      lazy: false",
    ]
    for group in groups:
        pools.append_group_item(lines, group, "use", name)
    # 3) DNS for the sub host (copy domestic DNS policy when configured)
    pol = (d.get("dns") or {}).get("nameserver-policy") or {}
    ir = pol.get(settings.DNS_POLICY_KEY) if settings.DNS_POLICY_KEY else None
    covered = any(
        host == k or (k.startswith("+.") and (host == k[2:] or host.endswith("." + k[2:]))) for k in pol
    )
    if ir and host and not re.fullmatch(r"[\d.]+|.*:.*", host) and not covered:
        i = next(
            (k for k, line in enumerate(lines) if re.match(r"\s+nameserver-policy:\s*(?:#.*)?$", line)), -1
        )
        if i >= 0:
            ind = " " * (len(lines[i]) - len(lines[i].lstrip()) + 2)
            servers = ", ".join(ir if isinstance(ir, list) else [ir])
            lines[i + 1 : i + 1] = [
                f"{ind}# subscription host (mihomo-tui): fetched DIRECT anyway",
                f"{ind}{json.dumps(host)}: [{servers}]",
            ]
    out = "\n".join(lines)
    new = yaml.safe_load(out)
    ok = new["proxy-providers"][name]["url"] == url and all(
        name in next(x for x in new["proxy-groups"] if x["name"] == g)["use"] for g in groups
    )
    if not ok:
        common.die("config edit: the result doesn't contain the new provider — nothing changed")
    return out


def remove_sub_text(text: str, name: str) -> str:
    """config.yaml without the subscription name: its provider block (with the
    comment lines right above it), its name in every `use: [...]`, and the DNS
    line mihomo-pick -s added for its host (hand-written DNS lines stay).
    Refuses when a `use:` would end up empty (its only subscription)."""
    import yaml  # noqa: PLC0415  (only config edits need PyYAML)

    d = yaml.safe_load(text) or {}
    provs = d.get("proxy-providers") or {}
    if name not in provs:
        common.die(f"no subscription '{name}' in the config")
    host = host_of(provs[name].get("url", ""))
    lines = text.split("\n")
    i = lines.index("proxy-providers:") if "proxy-providers:" in lines else -1
    head = re.compile(rf"  {re.escape(name)}:\s*(#.*)?$")
    k = next((n for n in range(i + 1, len(lines)) if head.match(lines[n])), -1)
    if i < 0 or k < 0:
        common.die(f"config edit: '{name}:' not found under proxy-providers")
    end = next(
        (n for n in range(k + 1, len(lines)) if lines[n].strip() and not lines[n].startswith("   ")),
        len(lines),
    )
    start = k
    while start - 1 > i and re.match(r"  #", lines[start - 1]):
        start -= 1
    if start - 1 > i and not lines[start - 1].strip():
        start -= 1
    del lines[start:end]
    for n, line in enumerate(lines):
        m = re.match(r"(\s*use:\s*\[)([^\]]*)(\].*)$", line)
        if m:
            items = [x.strip() for x in m.group(2).split(",") if x.strip()]
            if name in items:
                items.remove(name)
                if not items:
                    common.die(
                        f"'{name}' is the only subscription of a group (AUTO would be empty): "
                        "add the new "
                        "one first, then remove this one"
                    )
                lines[n] = m.group(1) + ", ".join(items) + m.group(3)
    others = {host_of(p.get("url", "")) for p_name, p in provs.items() if p_name != name}
    if host and host not in others:
        for n in range(1, len(lines)):
            if (
                re.match(rf'\s+"{re.escape(host)}":\s*\[', lines[n])
                and (
                    "subscription host (mihomo-tui)" in lines[n - 1]
                    or "subscription host (mihomo-pick -s)" in lines[n - 1]
                )
            ):
                del lines[n - 1 : n + 1]
                break
    out = "\n".join(lines)
    new = yaml.safe_load(out) or {}
    if name in (new.get("proxy-providers") or {}) or any(
        name in (g.get("use") or []) for g in new.get("proxy-groups") or []
    ):
        common.die("config edit: the subscription is still referenced — nothing changed")
    return out


def subscription_url(url: str) -> str:
    from urllib.parse import urlsplit  # noqa: PLC0415

    try:
        parts = urlsplit(url)
        if settings.SUB_RE.fullmatch(url) and url.isprintable() and parts.hostname and not parts.fragment:
            _ = parts.port
            return parts.hostname.lower()
    except ValueError:
        pass
    return ""


def provider_name(requested: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]", "", requested) or "sub"
    if not name[0].isalpha() or name.lower() in {"y", "n", "yes", "no", "true", "false", "on", "off", "null"}:
        name = f"sub-{name}"
    return name


def probe_subscription(url: str, version: str) -> tuple[str, int] | None:
    for ua in (f"mihomo/{version}", "clash-verge/v2.0.0", "v2rayN/7.0"):
        try:
            with network.web(url, ua=ua, timeout=10) as response:
                body = response.read(settings.IMPORT_BYTES + 1)
        except (OSError, ValueError):
            continue
        if len(body) <= settings.IMPORT_BYTES and (count := count_nodes(body.decode(errors="replace"))):
            return ua, count
    return None


@locking.edit_lock
def import_subscriptions(
    text: str,
    group: str | None,
    *,
    pool: str | None = None,
) -> bool:
    import yaml  # noqa: PLC0415

    entries, skipped = links.import_candidates(text, pool or group, True)
    if not entries:
        common.die("no HTTP(S) subscription URLs found")
    if len(entries) > 30:
        common.die("import up to 30 subscriptions at a time")
    old = conf = admin.read_root_file(settings.CONF)
    config = yaml.safe_load(conf) or {}
    providers = config.get("proxy-providers") or {}
    urls = {record.get("url"): name for name, record in providers.items() if record.get("type") == "http"}
    st = client.State.load()
    pools.pool_target(pool, st)
    pool_groups = (routing.pool_route(pool), routing.pool_auto_route(pool)) if pool is not None else ()
    pool_uses = [
        set(group.get("use") or [])
        for group in config.get("proxy-groups") or []
        if group.get("name") in pool_groups
    ]
    existing_use = set.intersection(*pool_uses) if pool_uses else set()
    taken = set(providers) | set(st.providers) | set(st.proxies) | set(st.nodes)
    words = common.run(["mihomo", "-v"]).stdout.split()
    version = words[2] if len(words) > 2 else "1.19"
    ready = []
    edits = []
    rejected = []
    duplicates = 0
    seen = set()
    for line, url, folder in entries:
        host = subscription_url(url)
        if not host:
            rejected.append(f"Line {line}: malformed subscription URL")
            continue
        if url in seen:
            duplicates += 1
            continue
        seen.add(url)
        if name := urls.get(url):
            if pool is None or name in existing_use:
                duplicates += 1
                continue
            conf = pools.attach_pool_subscription(conf, pool, name)
            ready.append((name, folder))
            edits.append({"operation": "attach-pool", "name": name, "pool": pool})
            continue
        probe = probe_subscription(url, version)
        if probe is None:
            rejected.append(f"Line {line}: no subscription entries returned")
            continue
        ua, _ = probe
        base = provider_name(host.split(".")[0])
        name, n = base, 2
        while name in taken:
            name, n = f"{base}{n}", n + 1
        taken.add(name)
        conf = edit_config(conf, name, url, ua=ua, host=host, groups=pools.pool_sub_groups(pool))
        ready.append((name, folder))
        edits.append({"operation": "add", "name": name, "url": url, "ua": ua, "pool": pool})
    summary = links.import_summary(ready, duplicates, rejected, skipped)
    if not ready:
        common.die(summary)
    data = storage.library()
    data["subscriptions"].update(ready)
    backup = storage.apply_config(conf, old=old, edits=edits)
    try:
        if pool is None:
            storage.save_library(data)
    except OSError:
        if admin.admin_enabled():
            admin.admin_call("rollback", backup=Path(backup).name, after=admin.file_digest(conf))
        else:
            storage.replace_managed_file(settings.CONF, admin.read_root_file(Path(backup)))
        client.restart()
        common.die("could not save VPN groups. Restored the previous config.")
    print(summary)
    remaining = {name for name, _ in ready}
    deadline = time.monotonic() + 6
    while remaining and time.monotonic() < deadline:
        _, body = client.api("/providers/proxies")
        providers = (body.get("providers") or {}) if isinstance(body, dict) else {}
        remaining -= {name for name in remaining if (providers.get(name) or {}).get("proxies")}
        if remaining:
            time.sleep(0.25)
    for name, _ in ready:
        report = client.sub_report(name, "new", "", 0)
        if not report:
            report = f"{name}: configured · waiting for the core to load the provider"
        print(report)
    common.say(f"Imported {len(ready)} subscriptions")
    return True


@locking.edit_lock
def add_sub(url: str, name: str | None = None, *, pool: str | None = None) -> str | None:
    """Add a subscription as a new http provider; returns its name."""
    if not url:
        return None
    if not (host := subscription_url(url)):
        common.die("not a subscription URL (http(s)://host/path). Use Add link for share links.")
    conf = admin.read_root_file(settings.CONF)
    import yaml  # noqa: PLC0415

    providers = (yaml.safe_load(conf) or {}).get("proxy-providers") or {}
    if url in {provider.get("url") for provider in providers.values()}:
        common.die("this subscription is already in the config")
    # provider name: given, or the host's first label; made unique
    name = provider_name(name or host.split(".")[0])
    st = client.State.load()
    pools.pool_target(pool, st)
    taken = set(providers) | set(st.providers) | set(st.proxies) | set(st.nodes)
    base, n = name, 2
    while name in taken:
        name, n = f"{base}{n}", n + 1
    # Panels answer per client: find a User-Agent that returns nodes
    common.notify("checking subscription…", ms=3000)
    words = common.run(["mihomo", "-v"]).stdout.split()
    ver = words[2] if len(words) > 2 else "1.19"
    if (probe := probe_subscription(url, ver)) is None:
        common.die("no nodes from this URL for any client type (expired? wrong link? blocked?)")
    ua, count = probe
    print(f"found {count} entries with User-Agent '{ua}' → provider '{name}'")
    new = edit_config(conf, name, url, ua=ua, host=host, groups=pools.pool_sub_groups(pool))
    storage.apply_config(
        new, old=conf, edits=[{"operation": "add", "name": name, "url": url, "ua": ua, "pool": pool}]
    )
    count = 0
    for _ in range(120):
        _, p = client.api(f"/providers/proxies/{client.q(name)}")
        if count := len((p or {}).get("proxies") or []) if isinstance(p, dict) else 0:
            break
        time.sleep(0.25)
    client.api(f"/providers/proxies/{client.q(name)}/healthcheck", timeout=20)
    common.say(client.sub_report(name, "new", "", 0))
    if not count:
        print(
            f"mihomo has 0 nodes from it: it downloads DIRECT — if the panel is blocked here, "
            f"set 'proxy: PROXY' for '{name}' in {settings.CONF}"
        )
    return name


@locking.edit_lock
def remove_sub(name: str) -> None:
    star_path = storage.stars_file()
    with locking.locked_file(star_path.with_suffix(".lock"), "another star update is in progress"):
        _, body = client.api(f"/providers/proxies/{client.q(name)}")
        sub_nodes = {
            node["name"]
            for node in ((body or {}).get("proxies") or [])
            if isinstance(node, dict) and node.get("name")
        }
        conf = admin.read_root_file(settings.CONF)
        storage.apply_config(
            remove_sub_text(conf, name), old=conf, edits=[{"operation": "remove", "name": name}]
        )
        storage.forget_group_member("subscriptions", name)
        storage._forget_stars_locked(star_path, sub_nodes)
    common.say(f"removed the subscription '{name}' (its cached download stays in mihomo's providers folder)")
