"""Validate share links and import individual nodes or clipboard batches."""

from __future__ import annotations

import contextlib
import json
import re
import socket
import subprocess
import time
from pathlib import Path

from . import admin, client, clipboard, common, display, locking, pools, routing, settings, storage


def unix_request(
    sock: str,
    path: str,
    method: str = "GET",
    body: dict | None = None,
    timeout: float = 2,
) -> tuple[int, object]:
    import http.client  # noqa: PLC0415

    conn = http.client.HTTPConnection("mihomo", timeout=timeout)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as transport:
        transport.settimeout(timeout)
        transport.connect(sock)
        conn.sock = transport
        try:
            payload = None if body is None else json.dumps(body).encode()
            headers = {"Content-Type": "application/json"} if payload is not None else {}
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            return response.status, client._json(response.read())
        finally:
            conn.close()


def parse_links(links: list[str]) -> list[tuple[str, str] | None]:
    """Parse each URI with the installed core, in a single socket-only process.
    Separate temporary providers preserve the original names and identify rejects."""
    import tempfile  # noqa: PLC0415

    if not links:
        return []
    with tempfile.TemporaryDirectory(dir=settings.RUNTIME, prefix="mihomo-tui.") as d:
        path = Path(d)
        providers = []
        for i, link in enumerate(links):
            filename = f"link-{i}.txt"
            (path / filename).write_text(link + "\n")
            providers.append(f"  p{i}: {{type: file, path: ./{filename}}}\n")
        (path / "c.yaml").write_text(
            "external-controller-unix: api.sock\nlog-level: silent\n"
            "proxy-providers:\n"
            + "".join(providers)
            + "proxy-groups: [{name: G, type: select, use: ["
            + ", ".join(f"p{i}" for i in range(len(links)))
            + "]}]\n"
            'rules: ["MATCH,G"]\n'
        )
        with subprocess.Popen(
            ["mihomo", "-d", d, "-f", str(path / "c.yaml")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                deadline = time.monotonic() + 5.0
                wait = 0.01
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        break
                    try:
                        sock = f"{d}/api.sock"
                        _, body = unix_request(sock, "/providers/proxies")
                        loaded = body["providers"]
                        if not isinstance(loaded, dict) or f"p{len(links) - 1}" not in loaded:
                            raise KeyError("providers still initializing")
                    except (OSError, ValueError, KeyError, TypeError):
                        time.sleep(wait)
                        wait = min(0.1, wait * 2)
                        continue
                    parsed = []
                    for i in range(len(links)):
                        name = f"p{i}"
                        nodes = (loaded[name] or {}).get("proxies") or []
                        if not nodes:
                            status, _ = unix_request(sock, f"/providers/proxies/{name}", "PUT")
                            if status == 204:
                                _, record = unix_request(sock, f"/providers/proxies/{name}")
                                nodes = (record or {}).get("proxies") or []
                        parsed.append((nodes[0]["name"], nodes[0]["type"]) if nodes else None)
                    return parsed
            finally:
                if proc.poll() is None:
                    proc.kill()
    common.die("could not start the temporary mihomo parser")


def parse_link(link: str) -> tuple[str, str] | None:
    return parse_links([link])[0]


def clipboard_text() -> str:
    text = clipboard.paste(timeout=3)
    if len(text.encode()) > settings.IMPORT_BYTES:
        common.die("import exceeds 2 MiB")
    return text


def import_candidates(
    text: str,
    group: str | None,
    subscriptions: bool,
) -> tuple[list[tuple[int, str, str]], int]:
    """Collect complete URI tokens and carry the location of each Telegram post forward."""
    entries = []
    skipped = 0
    region = ""
    for line_no, line in enumerate(text.splitlines(), 1):
        if re.match(r"^\s*\[\d", line):
            region = ""
        if re.match(r"^\s*(?:لوکیشن|موقعیت|location|country)\s*[:：]", line, re.I):
            flag = settings.FLAG_RE.search(line)
            region = f" / {flag[0]}" if flag else ""
        for match in settings.URI_RE.finditer(line):
            uri = match[0]
            supported = (settings.SUB_RE if subscriptions else settings.LINK_RE).fullmatch(uri)
            if supported:
                name = group or ("Subscriptions" if subscriptions else "Imported links")
                entries.append((line_no, uri, name + (region if group is None else "")))
            elif not uri.startswith(("http://", "https://")) or subscriptions:
                skipped += 1
        if len(entries) + skipped > settings.IMPORT_LIMIT:
            common.die(f"import exceeds {settings.IMPORT_LIMIT} entries")
    return entries, skipped


def link_identity(link: str) -> tuple:
    """Compare connection parameters while ignoring display fragments."""
    import base64  # noqa: PLC0415
    from urllib.parse import parse_qsl, urlsplit  # noqa: PLC0415

    body = link.partition("#")[0]
    with contextlib.suppress(ValueError, UnicodeError):
        uri = urlsplit(body)
        if uri.scheme == "vmess" and "@" not in body:
            encoded = body[8:]
            node = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            if isinstance(node, dict):
                node.pop("ps", None)
                return (uri.scheme, json.dumps(node, sort_keys=True))
        params = dict(parse_qsl(uri.query, keep_blank_values=False))
        # Where the installed VLESS converter supplies defaults, compare them consistently.
        if uri.scheme == "vless":
            if params.get("security") == "none":
                params.pop("security")
            if params.get("encryption") == "none":
                params.pop("encryption")
            if params.get("type") == "tcp":
                params.pop("type")
            if params.get("headerType") == "none":
                params.pop("headerType")
            if "type" not in params and "headerType" not in params:
                params.pop("host", None)
            if "security" not in params and "pbk" not in params:
                params.pop("sni", None)
            if params.get("fp") == "chrome" and params.get("security") in ("tls", "reality"):
                params.pop("fp")
        query = sorted(parse_qsl(uri.query, keep_blank_values=True))
        if len({k for k, _ in query}) == len(query):
            query = sorted(params.items()) if uri.scheme == "vless" else query
        else:
            # Mihomo uses the first value of repeated parameters.
            from urllib.parse import parse_qs  # noqa: PLC0415

            query = sorted((k, tuple(v)) for k, v in parse_qs(uri.query, keep_blank_values=True).items())
        return (uri.scheme, uri.netloc, uri.path, tuple(query))
    return (body,)


def prepare_link(uri: str) -> tuple[str, str | None]:
    from urllib.parse import parse_qs, quote, urlsplit  # noqa: PLC0415

    try:
        url = urlsplit(uri)
        params = parse_qs(url.query)
        if url.scheme in ("vless", "vmess") and "pqv" in params:
            return uri, "REALITY pqv is unsupported by this URI importer"
        if (
            url.scheme == "trojan"
            and "pinSHA256" in params
            and (params["pinSHA256"][0].lower() != params.get("pcs", [""])[0].lower())
        ):
            return uri, "Trojan certificate pin would be dropped"
        if not url.fragment and (url.scheme != "vmess" or url.username):
            host = url.hostname or "node"
            uri = uri.partition("#")[0] + "#hand-" + quote(host, safe="")
    except ValueError:
        return uri, "malformed URI"
    return uri, None


def rename_link(uri: str, name: str) -> str:
    import base64  # noqa: PLC0415
    from urllib.parse import quote  # noqa: PLC0415

    if uri.startswith("vmess://") and "@" not in uri.partition("#")[0]:
        encoded = uri[8:].partition("#")[0]
        with contextlib.suppress(ValueError):
            node = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            if isinstance(node, dict):
                node["ps"] = name
                return "vmess://" + base64.b64encode(json.dumps(node, ensure_ascii=False).encode()).decode()
    return uri.partition("#")[0] + "#" + quote(name, safe="")


def import_summary(
    accepted: list[tuple[str, str]],
    duplicates: int,
    rejected: list[str],
    skipped: int,
) -> str:
    counts: dict[str, int] = {}
    for _, group in accepted:
        counts[group] = counts.get(group, 0) + 1
    lines = [
        f"{len(accepted)} ready · {duplicates} duplicates · {len(rejected)} rejected"
        f" · {skipped} unsupported URLs"
    ]
    lines.extend(f"{count:>3}  {name}" for name, count in sorted(counts.items()))
    lines.extend(rejected[:8])
    if len(rejected) > 8:
        lines.append(f"… {len(rejected) - 8} more rejected")
    return "\n".join(lines)


@locking.edit_lock
def import_links(
    text: str,
    group: str | None,
    *,
    pool: str | None = None,
) -> bool:
    entries, skipped = import_candidates(text, pool or group, False)
    if not entries:
        common.die("no supported share links found")
    st = client.State.load()
    provider_name_, path = pools.pool_target(pool, st)
    if pool is not None and not (settings.TEST_INSTANCE or admin.admin_enabled()):
        common.die("install the Mihomo administration helper before editing pool links")
    if provider_name_ not in st.providers:
        common.die(f"no '{provider_name_}' provider in the running config")
    current = admin.read_root_file(path, missing_ok=True)
    seen = {
        link_identity(line.strip())
        for line in current.splitlines()
        if settings.LINK_RE.fullmatch(line.strip())
    }
    taken = set(st.nodes) | set(st.proxies) | {routing.link_name(line) for line in current.splitlines()}
    pending = []
    duplicates = 0
    rejected = []
    for line, raw, folder in entries:
        uri, error = prepare_link(raw)
        if error:
            rejected.append(f"Line {line}: {error}")
            continue
        key = link_identity(uri)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        pending.append((line, uri, folder))
    ready = []
    for (line, uri, folder), parsed in zip(pending, parse_links([item[1] for item in pending]), strict=True):
        if not parsed:
            rejected.append(f"Line {line}: mihomo could not parse the link")
            continue
        base = parsed[0]
        if (
            not base.strip()
            or re.fullmatch(r"-\d+", base)
            or common.menu_text(base) != base
            or base.startswith("+")
        ):
            base = f"Imported link {line}"
        name, suffix = base, 2
        while name in taken:
            name, suffix = f"{base} ({suffix})", suffix + 1
        taken.add(name)
        ready.append((name, folder, uri if name == parsed[0] else rename_link(uri, name)))
    summary = import_summary([(name, folder) for name, folder, _ in ready], duplicates, rejected, skipped)
    if not ready:
        common.die(summary)
    data = storage.library()
    data["links"].update({name: folder for name, folder, _ in ready})
    new = current.rstrip("\n") + ("\n" if current else "") + "\n".join(uri for _, _, uri in ready) + "\n"
    storage.replace_managed_file(path, new)
    names = {name for name, _, _ in ready}
    client.api(f"/providers/proxies/{client.q(provider_name_)}", "PUT", timeout=15)
    _, provider = client.api(f"/providers/proxies/{client.q(provider_name_)}")
    nodes = (provider.get("proxies") or []) if isinstance(provider, dict) else []
    loaded = {node["name"] for node in nodes}
    try:
        if not names <= loaded:
            common.die("mihomo did not load the complete batch")
        if pool is None:
            storage.save_library(data)
    except (common.Fail, OSError):
        storage.replace_managed_file(path, current)
        if (
            client.api(f"/providers/proxies/{client.q(provider_name_)}", "PUT", timeout=15)[0] != 204
            and names & loaded
        ):
            client.restart()
        common.die("batch import failed. Restored the previous links file.")
    print(summary)
    destination = f"pool '{pool}'" if pool else f"{len({folder for _, folder, _ in ready})} import batches"
    common.say(f"Imported {len(ready)} links into {destination}")
    return True


@locking.edit_lock
def add_link(link: str) -> str | None:
    """Append a share link to the links provider; returns the new node's name."""
    if not link:
        return None
    if not settings.LINK_RE.match(link):
        common.die("not a share link (ss:// vless:// vmess:// trojan:// hysteria2:// tuic:// …). "
            "Use Add subscription for subscription URLs.")  # fmt: skip
    status, prov = client.api(f"/providers/proxies/{settings.LINKS_PROVIDER}")
    if status != 200 or not isinstance(prov, dict) or "proxies" not in prov:
        common.die(f"no '{settings.LINKS_PROVIDER}' provider in the running config")
    # mihomo names a node after the part behind '#'; without it a vless node
    # is called "" and an ss node "-01", so name unnamed links after their server.
    link, error = prepare_link(link)
    if error:
        common.die(error)
    current = admin.read_root_file(settings.LINKS, missing_ok=True)
    if link in current.splitlines():
        common.die(f"this link is already in {settings.LINKS}")
    parsed = parse_link(link)
    if not parsed:
        common.die("mihomo can't read this link (typo or unsupported option?)")
    name, typ = parsed
    if not name or re.fullmatch(r"-\d+", name):
        common.die("this link has no usable name — add #SomeName at its end")
    st = client.State.load()
    if name in st.nodes or name in st.proxies:
        common.die(f"a node named '{name}' already exists — change the name after # in the link")
    if common.menu_text(name) != name or name.startswith("+"):
        common.die("this link has a name the picker cannot display")
    # Append, then make mihomo re-read the file now instead of waiting for its watcher.
    sep = "\n" if current and not current.endswith("\n") else ""
    admin.write_root_file(settings.LINKS, sep + link + "\n", append=True)
    client.api(f"/providers/proxies/{settings.LINKS_PROVIDER}", "PUT", timeout=10)
    client.api(f"/providers/proxies/{settings.LINKS_PROVIDER}/healthcheck", timeout=10)
    _, prov = client.api(f"/providers/proxies/{settings.LINKS_PROVIDER}")
    node = next((n for n in (prov or {}).get("proxies") or [] if n["name"] == name), None)
    if node is None:
        common.die(
            f"added to {settings.LINKS}, but mihomo did not load '{name}' (check: journalctl -u mihomo)"
        )
    d = (display.hist(node) or [0])[-1]
    common.say(f"added '{name}' ({typ}) to HAND · " + (f"{d} ms" if d > 0 else "not reachable right now"))
    return name
