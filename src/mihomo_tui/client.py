"""Talk to the local Mihomo API and manage the system service."""

from __future__ import annotations

import json
import socket
import time

from . import admin, common, display, routing, settings

# ── API ─────────────────────────────────────────────────────────────────────

_secret: str | None = None
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_ENC = tuple(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in range(256))


def q(s: str) -> str:
    """Percent-encode a path segment (urllib.parse.quote(s, safe=""))."""
    return "".join(_ENC[b] for b in s.encode())


def api(path: str, method: str = "GET", body: dict | None = None, timeout: float = 2) -> tuple[int, object]:
    """One call to mihomo's REST API, HTTP/1.1 over a plain socket: (status,
    parsed JSON or None); status 0 = no answer. No proxy: the API is local."""
    global _secret
    if _secret is None:
        try:
            _secret = settings.SECRET_FILE.read_text().strip()
        except OSError:
            _secret = ""
    host, _, port = settings.API.rpartition(":")
    data = b"" if body is None else json.dumps(body).encode()
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: {settings.API}\r\nAuthorization: Bearer {_secret}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n"
    )
    chunks = []
    try:
        with socket.create_connection((host or "127.0.0.1", int(port)), timeout=timeout) as s:
            s.sendall(head.encode() + data)
            while chunk := s.recv(65536):
                chunks.append(chunk)
    except (OSError, ValueError):  # refused, timeout, bad address
        return 0, None
    head_b, _, payload = b"".join(chunks).partition(b"\r\n\r\n")
    try:
        status = int(head_b.split(b" ", 2)[1])
    except (IndexError, ValueError):
        return 0, None
    if b"transfer-encoding: chunked" in head_b.lower():
        payload = dechunk(payload)
    return status, _json(payload)


def dechunk(data: bytes) -> bytes:
    """HTTP/1.1 chunked body → bytes (mihomo chunks anything over ~4 KiB)."""
    out, rest = bytearray(), data
    while rest:
        line, _, rest = rest.partition(b"\r\n")
        try:
            size = int(line.split(b";")[0], 16)
        except ValueError:
            break
        if size == 0:
            break
        out += rest[:size]
        rest = rest[size + 2 :]
    return bytes(out)


def _json(data: bytes) -> object:
    try:
        return json.loads(data) if data else None
    except ValueError:
        return None


def get(path: str) -> dict:
    status, data = api(path)
    if status != 200 or not isinstance(data, dict):
        common.die("API unreachable or bad secret")
    return data


def fresh_test(timeout_ms: int = 5000) -> None:
    """Measure every node of GROUP now, all at once (as long as timeout_ms:
    dead nodes run into it). mihomo keeps the result in each node's history."""
    api(
        f"/group/{q(settings.GROUP)}/delay?url={q(settings.TEST_URL)}&timeout={timeout_ms}",
        timeout=timeout_ms / 1000 + 2,
    )


def last_checked(st: State) -> float:
    """When the least recently measured node of GROUP was last checked; 0 when
    one never was (a link added a moment ago)."""
    nodes = [n for n in st.proxies[settings.GROUP].get("all") or [] if not st.is_group(n)]
    return min((display.when((st.rec(n).get("history") or [{}])[-1]) for n in nodes), default=0)


def restart(bak: str | None = None) -> None:
    """Make the system mihomo load config.yaml again. It runs unprivileged and
    gets the root-only file at start, so an API reload by path can't read it."""
    if settings.TEST_INSTANCE:
        if api("/configs?force=true", "PUT", {"path": str(settings.CONF)}, timeout=30)[0] != 204:
            common.die("mihomo rejected the config reload")
    elif common.run(
        ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "restart", settings.SERVICE]
        if admin.admin_enabled()
        else [*settings.SUDO, "systemctl", "restart", settings.SERVICE]
    ).returncode:
        common.die("restart failed" + (f" — backup: {bak}" if bak else ""))
    deadline = time.monotonic() + 20.0
    wait = 0.02
    while time.monotonic() < deadline:  # until the API answers again
        if api("/version")[0] == 200:
            return
        time.sleep(wait)
        wait = min(0.25, wait * 2)
    common.die("mihomo did not answer after restart" + (f" — backup: {bak}" if bak else ""))


def running() -> bool:
    return common.run(["systemctl", "is-active", "--quiet", settings.SERVICE]).returncode == 0


def power(on: bool) -> None:
    """Start or stop the system mihomo. Off: no TUN, apps connect directly.
    Plain systemctl first (no password when a polkit rule allows this unit),
    then through sudo (the askpass popup). Said on the desktop too: it runs
    from a key, or from the live window, which closes right after."""

    previous = common._notify_in_terminal
    common._notify_in_terminal = True
    try:
        verb = "start" if on else "stop"
        if running() == on:
            common.say(f"the VPN is already {'on' if on else 'off'}")
            return
        if common.run(["systemctl", "--no-ask-password", verb, settings.SERVICE]).returncode:
            common.notify(f"{'starting' if on else 'stopping'} the VPN…", ms=2000)
            if common.run([*settings.SUDO, "systemctl", verb, settings.SERVICE]).returncode:
                common.die(f"could not {verb} mihomo (password cancelled?)")
        if not on:
            common.say("VPN off — apps connect directly, without the VPN")
            return
        deadline = time.monotonic() + 20.0
        wait = 0.02
        while time.monotonic() < deadline:  # until the API answers
            if api("/version")[0] == 200:
                break
            time.sleep(wait)
            wait = min(0.25, wait * 2)
        now = "on"
        status, proxies = api("/proxies")
        if status == 200 and isinstance(proxies, dict):
            st = State(proxies, {})
            end = st.chain()[-1]
            hs = display.hist(st.rec(end))
            now = f"{display.label(end)} · {display.ms(hs[-1])}" if hs else display.label(end)
        print(f"VPN on   now: {now}")
        common.notify(now, title="VPN on")
    finally:
        common._notify_in_terminal = previous


class State:
    """One snapshot of the API. Groups and nodes written in the config are in
    /proxies; nodes from providers only in /providers/proxies, with their
    health-check history."""

    def __init__(self, proxies: dict, providers: dict):
        self.proxies = proxies.get("proxies") or {}
        self.providers = {
            k: v for k, v in (providers.get("providers") or {}).items()
            if v.get("vehicleType") != "Compatible"  # a group's own pseudo-provider
        }  # fmt: skip
        self.nodes: dict[str, dict] = {}
        for prov in self.providers.values():
            for n in prov.get("proxies") or []:
                self.nodes.setdefault(n["name"], n)
        if settings.GROUP not in self.proxies:
            common.die(f"no group '{settings.GROUP}' in the running config")
        self.pool_links = {routing.pool_key(name): name for name in routing.pool_names(self)}

    @classmethod
    def load(cls) -> State:
        return cls(get("/proxies"), get("/providers/proxies"))

    def rec(self, name: str) -> dict:
        return self.proxies.get(name) or self.nodes.get(name) or {}

    def is_group(self, name: str) -> bool:
        return self.rec(name).get("type") in settings.GROUP_TYPES

    def chain(self, name: str = settings.GROUP) -> list[str]:
        """group → group → … → the node traffic really uses."""
        out = [name]
        while (nxt := self.rec(out[-1]).get("now")) and nxt not in out:
            out.append(nxt)
        return out

    def subscriptions(self) -> list[str]:
        return [k for k, v in self.providers.items() if v.get("vehicleType") == "HTTP"]


# ── info ────────────────────────────────────────────────────────────────────


def test_one(st: State, name: str, timeout_ms: int = 5000) -> int:
    """Measure one node or group now: its delay, 0 = dead."""
    prov = st.rec(name).get("provider-name")
    path = (
        f"/providers/proxies/{q(prov)}/{q(name)}/healthcheck" if prov and not st.is_group(name)
        else f"/proxies/{q(name)}/delay"
    )  # fmt: skip
    status, data = api(
        f"{path}?url={q(settings.TEST_URL)}&timeout={timeout_ms}", timeout=timeout_ms / 1000 + 2
    )
    return data.get("delay", 0) if status == 200 and isinstance(data, dict) else 0


# ── changing things ─────────────────────────────────────────────────────────


def set_to(name: str) -> None:
    status, _ = api(f"/proxies/{q(settings.GROUP)}", "PUT", {"name": name})
    if status != 204:
        common.die(f"could not select '{name}' (HTTP {status})")
    # A node pinned inside a url-test/fallback group (dashboards do that on
    # click) is also stored in cache.db and beats "fastest"/"first alive" until
    # removed. Unpin them all so MAIN/HAND/AUTO always mean automatic.
    proxies = get("/proxies")["proxies"]
    for g in proxies.values():
        if g.get("type") in ("URLTest", "Fallback") and g.get("fixed"):
            api(f"/proxies/{q(g['name'])}", "DELETE")
    api("/connections", "DELETE")
    target = (
        display.pool_label(name)
        if name in proxies and proxies[name].get("type") in settings.GROUP_TYPES
        else display.label(name)
    )
    print(f"Selected · {target}")
    common.notify(target, title="VPN selection")


def refresh_subscription(name: str) -> tuple[bool, str]:
    _, before = api(f"/providers/proxies/{q(name)}")
    count = len((before or {}).get("proxies") or []) if isinstance(before, dict) else 0
    status, body = api(f"/providers/proxies/{q(name)}", "PUT", timeout=30)
    err = "download or parse failed" if isinstance(body, dict) and body.get("message") else ""
    if status == 204:
        api(f"/providers/proxies/{q(name)}/healthcheck", timeout=20)
    return status == 204, (sub_report(name, str(status), err, count) or f"{name}: no answer from API")


def sub_report(name: str, code: str, err: str, before: int) -> str:
    """One line for a subscription provider. code: HTTP status of the update
    ("204" ok) or "new"; before: its node count before."""
    status, p = api(f"/providers/proxies/{q(name)}")
    if status != 200 or not isinstance(p, dict):
        return ""
    nodes = p.get("proxies") or []
    head = (
        "updated" if code == "204" else "added" if code == "new"
        else f"FAILED ({err or f'HTTP {code}'}), kept old list"
    )  # fmt: skip
    out = f"{name}: {head} · {before} → {len(nodes)} nodes, {sum(1 for n in nodes if n.get('alive'))} alive"
    s = p.get("subscriptionInfo") or {}
    if s.get("Total", 0) > 0:
        out += f" · {(s['Total'] - s.get('Upload', 0) - s.get('Download', 0)) / 2**30:.1f} GiB left"
    if s.get("Expire", 0) > 0:
        out += f", expires {time.strftime('%F', time.localtime(s['Expire']))}"
    return out
