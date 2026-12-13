"""Manage traffic mode, IPv6 and requests through the active VPN."""

from __future__ import annotations

import re

from . import admin, client, common, locking, settings, storage

IPV6_RE = re.compile(r"^ipv6:[ \t]*(?:true|false|yes|no|on|off)\b.*$", re.M | re.I)


def ipv6_text(text: str, on: bool) -> str:
    """config.yaml with the top-level ipv6 set (added after mode: when
    missing). Turning it on also adds dns: ipv6: false when the dns block
    doesn't say: AAAA answers would send apps to IPv6 addresses that most
    nodes can't reach, so names keep resolving to IPv4 only."""
    line = f"ipv6: {'true' if on else 'false'}"
    if IPV6_RE.search(text):
        text = IPV6_RE.sub(line, text, count=1)
    elif m := re.search(r"^mode:.*\n", text, re.M):
        text = f"{text[: m.end()]}{line}\n{text[m.end() :]}"
    else:
        text = f"{line}\n{text}"
    dns = re.search(r"^dns:[ \t]*(#.*)?\n((?:[ \t]+.*\n|[ \t]*\n)*)", text, re.M)
    if on and dns and not re.search(r"^[ \t]+ipv6:", dns[2], re.M):
        indent = (re.search(r"^([ \t]+)\S", dns[2], re.M) or [None, "  "])[1]
        add = f"{indent}ipv6: false  # IPv4 answers only; IPv6 still can't go around the TUN\n"
        text = text[: dns.start(2)] + add + text[dns.start(2) :]
    return text


def ipv6_now() -> bool:
    """Whether the running mihomo takes IPv6 (its ipv6 setting)."""
    _, cfg = client.api("/configs")
    return isinstance(cfg, dict) and bool(cfg.get("ipv6"))


@locking.edit_lock
def set_ipv6(on: bool | None = None) -> None:
    """IPv6: on/off (None: the other one). Edits, checks, restarts."""
    now = ipv6_now()
    on = not now if on is None else on
    if on != now:
        old = admin.read_root_file(settings.CONF)
        new = ipv6_text(old, on)
        edits = [{"operation": "ipv6", "on": on}] if admin.admin_supports("ipv6") else None
        storage.apply_config(new, old=old, edits=edits)
    common.say("IPv6 through the VPN: it can't go around the tunnel" if on else
        "IPv6 around the VPN: on a network with IPv6, apps can use your real address")  # fmt: skip


def traffic_mode(cfg: dict | None = None) -> tuple[bool, int]:
    if cfg is None:
        status, data = client.api("/configs")
        cfg = data if status == 200 and isinstance(data, dict) else {}
    return bool((cfg.get("tun") or {}).get("enable")), int(cfg.get("mixed-port") or cfg.get("port") or 0)


def traffic_mode_label(tun: bool, port: int) -> str:
    if tun:
        return f"TUN (system-wide) · mixed-port {port}"
    return f"Proxy 127.0.0.1:{port} (HTTP/SOCKS5, TUN off)"


def valid_proxy_port(port: int) -> bool:
    return (
        isinstance(port, int)
        and not isinstance(port, bool)
        and settings.MIN_PROXY_PORT <= port <= settings.MAX_PROXY_PORT
    )


def parse_proxy_port(value: str) -> int:
    if re.fullmatch(r"[0-9]{1,5}", value) and valid_proxy_port(int(value)):
        return int(value)
    raise ValueError(f"Enter a port from {settings.MIN_PROXY_PORT} to {settings.MAX_PROXY_PORT}")


def traffic_mode_text(text: str, *, tun: bool, port: int | None = None) -> str:
    """Edit just the traffic settings, using YAML marks to preserve surrounding text."""
    import yaml  # noqa: PLC0415

    if not isinstance(tun, bool):
        raise ValueError("TUN mode must be true or false")
    if port is not None and not valid_proxy_port(port):
        raise ValueError(f"Enter a port from {settings.MIN_PROXY_PORT} to {settings.MAX_PROXY_PORT}")
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ValueError("Could not read Mihomo config as YAML") from error
    mapping = isinstance(root, yaml.MappingNode)
    if root is not None and not mapping and root.value != "":
        raise ValueError("Mihomo config must be a YAML mapping")

    value_text = "true" if tun else "false"
    enabled = f"enable: {value_text}"
    tun_defaults = (
        '  stack: system\n  auto-route: true\n  auto-detect-interface: true\n  dns-hijack: ["any:53"]\n'
        if tun
        else ""
    )
    tun_body = f"  {enabled}\n{tun_defaults}"
    changes = []
    top = []
    fields = {key.value: (key, value) for key, value in root.value} if mapping else {}
    flow = mapping and root.flow_style

    def replace_scalar(field, value, replacement):
        start = value.start_mark.index
        if not isinstance(value, yaml.ScalarNode) or start < field.end_mark.index:
            raise ValueError(f"{field.value} must be a scalar value")
        space = " " if start == field.end_mark.index + 1 else ""
        changes.append((start, value.end_mark.index, space + replacement))

    def insert_flow(block, entries):
        start = block.value[0][0].start_mark.index if block.value else block.end_mark.index - 1
        changes.append((start, start, ", ".join(entries) + (", " if block.value else "")))

    port_key, mixed = fields.get("mixed-port", (None, None))
    if (
        not tun
        and port is None
        and (
            mixed is None
            or mixed.tag == "tag:yaml.org,2002:null"
            or (
                isinstance(mixed, yaml.ScalarNode)
                and re.fullmatch(r"[+-]?(?:0[0_]*|0[xob]0[0_]*)", mixed.value)
            )
        )
    ):
        port = settings.DEFAULT_PROXY_PORT
    if port is not None:
        if mixed is None:
            top.append(f"mixed-port: {port}")
        else:
            replace_scalar(port_key, mixed, str(port))

    key, block = fields.get("tun", (None, None))
    tun_flow = "{" + ", ".join(line.strip() for line in tun_body.splitlines()) + "}"
    if block is None:
        top.append(f"tun: {tun_flow}" if flow else "tun:\n" + tun_body.rstrip("\n"))
    elif block.start_mark.index < key.end_mark.index:
        raise ValueError("Cannot edit a TUN alias")
    elif isinstance(block, yaml.MappingNode):
        enable = next(((k, v) for k, v in reversed(block.value) if k.value == "enable"), None)
        if enable:
            replace_scalar(*enable, value_text)
        elif block.flow_style:
            insert_flow(block, [enabled])
        else:
            first = block.value[0][0].start_mark
            changes.append((first.index, first.index, enabled + "\n" + " " * first.column))
    elif block.tag == "tag:yaml.org,2002:null":
        if flow:
            replace_scalar(key, block, tun_flow)
        else:
            end = text.find("\n", block.end_mark.index)
            changes.append((block.start_mark.index, block.end_mark.index, ""))
            body = "".join(" " * key.start_mark.column + line + "\n" for line in tun_body.splitlines())
            start = len(text) if end == -1 else end + 1
            changes.append((start, start, ("\n" if end == -1 else "") + body))
    else:
        raise ValueError("TUN settings must be a YAML mapping")
    if top:
        if flow:
            insert_flow(root, top)
        else:
            indent = root.start_mark.column if mapping else 0
            start = root.start_mark.index - indent if root is not None else 0
            prefix = "".join(" " * indent + line + "\n" for line in "\n".join(top).splitlines())
            changes.append((start, start, prefix))
    for start, end, replacement in sorted(changes, key=lambda change: change[:2], reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


@locking.edit_lock
def set_traffic_mode(tun: bool | None = None, port: int | None = None) -> tuple[bool, int]:
    cur_tun, cur_port = traffic_mode(client.get("/configs"))
    target_tun = not cur_tun if tun is None else tun
    if target_tun != cur_tun or port is not None or (not target_tun and not cur_port):
        old = admin.read_root_file(settings.CONF)
        new = traffic_mode_text(old, tun=target_tun, port=port)
        if new != old or target_tun != cur_tun or (port is not None and port != cur_port):
            edits = [{"operation": "traffic-mode", "tun": target_tun, "port": port}]
            storage.apply_config(new, old=old, edits=edits if admin.admin_supports("traffic-mode") else None)
            target_tun, cur_port = traffic_mode(client.get("/configs"))
    if target_tun:
        common.say("Traffic mode: TUN (system-wide VPN)")
    else:
        common.say(f"Traffic mode: Proxy on 127.0.0.1:{cur_port} (HTTP/SOCKS5 · TUN off)")
    return target_tun, cur_port


def web(url: str, ua: str = "mihomo-tui", timeout: float = 10):
    """Open an internet URL through Mihomo's TUN or local proxy."""
    import urllib.request  # noqa: PLC0415  (heavy; only the actions that go online need it)

    proxies = {}
    tun, port = traffic_mode()
    if not tun and port > 0:
        proxy = f"http://127.0.0.1:{port}"
        proxies = {"http": proxy, "https": proxy}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return opener.open(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=timeout)


def exit_ip() -> str:
    try:
        with web(settings.TRACE_URL, timeout=4) as r:
            kv = dict(line.split("=", 1) for line in r.read().decode().splitlines() if "=" in line)
        return f"{kv.get('ip', '?')} · {kv.get('loc', '?')}"
    except (OSError, ValueError):
        return "no answer in 4 s"
