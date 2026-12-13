"""Check node availability by region with temporary proxy instances."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import NamedTuple

from . import admin, client, common, display, links, locking, pools, settings, storage


class GeminiResult(NamedTuple):
    status: str  # ok | geo | poison | sorry | blocked | error | unknown
    country: str = ""
    detail: str = ""
    checked: float = 0.0


# ── Gemini region check ─────────────────────────────────────────────────────


def parse_gemini_response(
    status: int,
    headers: dict[str, str],
    body: str,
    *,
    now: float | None = None,
) -> GeminiResult:
    """Classify a single non-redirected GET gemini.google.com response."""
    checked = time.time() if now is None else now
    lower_headers = {k.lower(): v for k, v in headers.items()}
    if 300 <= status < 400:
        location = lower_headers.get("location", "")
        low_loc = location.lower()
        if "/sorry" in low_loc:
            return GeminiResult("sorry", "", "Google /sorry challenge", checked)
        if "consent.google." in low_loc:
            return GeminiResult("unknown", "", "Google consent redirect", checked)
        return GeminiResult("blocked", "", f"HTTP {status} redirect", checked)
    if status != 200:
        return GeminiResult("blocked", "", f"HTTP {status}", checked)

    m2 = settings.GEMINI_CC2_RE.search(body)
    cc2 = m2[1] if m2 and m2[1] != "ZZ" else ""
    m3 = settings.GEMINI_CC3_RE.search(body)
    cc3 = m3[1] if m3 else ""
    cc_blocked = cc2 in settings.GEMINI_BLOCKED_CC2 or cc3 in settings.GEMINI_BLOCKED_CC3
    mapped_cc3 = settings.GEMINI_CC3_TO_CC2.get(cc3, cc3)

    if settings.GEMINI_UNSUPPORTED_RE.search(body):
        cc = cc2 or mapped_cc3
        detail = f"Gemini unsupported ({cc})" if cc else "Gemini unsupported in this region"
        return GeminiResult("geo", cc, detail, checked)
    if cc_blocked:
        cc = cc2 or mapped_cc3
        return GeminiResult("geo", cc, f"Google sees {cc} (unsupported)", checked)
    if cc2:
        return GeminiResult("ok", cc2, f"Google sees {cc2}", checked)
    if cc3:
        return GeminiResult("ok", cc3, f"Google sees {cc3}", checked)
    return GeminiResult("unknown", "", "no Google region marker", checked)


def parse_youtube_geo(
    status: int,
    body: str,
    gemini_result: GeminiResult,
    *,
    now: float | None = None,
) -> GeminiResult:
    """Cross-check a Stage-1 ok result against youtube.com/premium.

    Signed-out gemini.google.com uses a coarser GeoIP database than signed-in
    Gemini and YouTube; IPs poisoned to sanctioned regions still show their
    hosting country on Gemini signed-out while YouTube Premium reports
    "not available in your country" with no countryCode.
    """
    if status != 200 or gemini_result.status != "ok":
        return gemini_result
    checked = gemini_result.checked if now is None else now
    m_gl = settings.GEMINI_YT_GL_RE.search(body)
    yt_gl = m_gl[1] if m_gl else ""
    m_cc = settings.GEMINI_YT_CC_RE.search(body)
    yt_cc = m_cc[1] if m_cc else ""
    if yt_cc in settings.GEMINI_BLOCKED_CC2 or yt_gl in settings.GEMINI_BLOCKED_CC2:
        cc = yt_cc or yt_gl
        return GeminiResult("geo", cc, f"Google consumer GeoIP sees {cc} (unsupported)", checked)
    prem_unavail = "not available in your country" in body.lower()
    if prem_unavail and not yt_cc and gemini_result.country in settings.GEMINI_YT_PREMIUM_CC2:
        return GeminiResult(
            "poison",
            gemini_result.country,
            f"Google GeoIP poisoned (YouTube Premium unavailable in {gemini_result.country})",
            checked,
        )
    return gemini_result


def gemini_badge(result: GeminiResult | None, *, pending: bool = False) -> tuple[str, str]:
    """Compact <=5-cell TUI badge and colour role for a Gemini check result."""
    if pending:
        return "…", "accent"
    if result is None:
        return "", "muted"
    stale = result.checked > 0 and time.time() - result.checked > settings.GEMINI_MAX_AGE
    if result.status == "ok":
        text = f"✓ {result.country[:3]}" if result.country else "✓ ok"
        return text, ("bar" if stale else "ok")
    if result.status == "poison":
        text = f"✗ {result.country[:2]}*" if result.country else "✗ geo"
        return text, "bad"
    if result.status == "geo":
        text = f"✗ {result.country[:3]}" if result.country else "✗ geo"
        return text, "bad"
    if result.status == "sorry":
        return "sorry", "warn"
    if result.status == "blocked":
        code = m[1] if (m := re.search(r"HTTP (\d{3})", result.detail)) else "blk"
        return code, "bad"
    if result.status == "unknown":
        return "?", "muted"
    return "err", "muted"


def gemini_summary(result: GeminiResult) -> str:
    """Human-readable one-line description for Inspector / Node details."""
    age = f" · {display.ago(result.checked)}" if result.checked > 0 else ""
    head = {
        "ok": f"ok ({result.country})" if result.country else "ok",
        "poison": f"poisoned ({result.country})" if result.country else "poisoned",
        "geo": f"blocked ({result.country})" if result.country else "geo-blocked",
        "sorry": "sorry (CAPTCHA)",
        "blocked": result.detail or "blocked",
        "unknown": "unknown",
        "error": "error",
    }.get(result.status, result.status)
    extra = f" · {result.detail}" if result.detail and result.status not in ("ok", "blocked") else ""
    return f"{head}{extra}{age}"


def load_gemini_cache() -> dict[str, GeminiResult]:
    try:
        raw = json.loads(settings.GEMINI_CACHE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, GeminiResult] = {}
    for name, item in raw.items():
        if not isinstance(name, str) or not isinstance(item, dict):
            continue
        status = item.get("status")
        if status not in ("ok", "geo", "poison", "sorry", "blocked", "error", "unknown"):
            continue
        out[name] = GeminiResult(
            status=status,
            country=str(item.get("country") or ""),
            detail=str(item.get("detail") or ""),
            checked=float(item.get("checked") or 0.0),
        )
    return out


def save_gemini_cache(
    updates: dict[str, GeminiResult],
    *,
    valid_names: set[str] | None = None,
) -> dict[str, GeminiResult]:
    cutoff = time.time() - 7 * 86400
    with locking.locked_file(settings.GEMINI_CACHE.with_suffix(".lock"), "another Gemini check is saving"):
        current = load_gemini_cache()
        current.update(updates)
        pruned = {
            name: rec
            for name, rec in current.items()
            if (rec.checked == 0 or rec.checked >= cutoff) and (valid_names is None or name in valid_names)
        }
        storage.save_json(settings.GEMINI_CACHE, {name: rec._asdict() for name, rec in pruned.items()})
        return pruned


def _read_provider_cache(provider: str, record: dict) -> str | None:
    """Read a provider's local file content if accessible without sudo prompts."""
    if provider == settings.LINKS_PROVIDER:
        return admin.read_root_file(settings.LINKS, missing_ok=True)
    if provider == settings.NODES_PROVIDER:
        return admin.read_root_file(settings.NODES, missing_ok=True)
    if settings.POOL_PROVIDER_RE.fullmatch(provider):
        return admin.read_root_file(pools.pool_file(provider), missing_ok=True)
    raw_path = record.get("path")
    if isinstance(raw_path, str) and raw_path:
        path = Path(raw_path)
        if not path.is_absolute():
            path = settings.CONF.parent / path
        if os.access(path, os.R_OK):
            with contextlib.suppress(OSError):
                return path.read_text()
    if admin.admin_supports("read-provider"):
        with contextlib.suppress(common.Fail):
            return admin.admin_call("read-provider", provider=provider, missing_ok=True)
    return None


def _probe_gemini_via_proxy(proxy_url: str, timeout: float = settings.GEMINI_TIMEOUT) -> GeminiResult:
    import gzip  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args):
            return None

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
        _NoRedirect(),
    )

    def fetch(url: str) -> tuple[int, dict[str, str], str]:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": settings.GEMINI_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip",
                "Cookie": settings.GEMINI_SOCS_COOKIE,
                "Connection": "close",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(2 * 1024 * 1024)
                hdrs = dict(resp.headers.items())
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    with contextlib.suppress(OSError):
                        raw = gzip.decompress(raw)
                return resp.status, hdrs, raw.decode(errors="replace")
        except urllib.error.HTTPError as exc:
            hdrs = dict(exc.headers.items()) if exc.headers else {}
            body = ""
            try:
                with contextlib.suppress(OSError):
                    raw = exc.read(65536)
                    if exc.headers and (exc.headers.get("Content-Encoding") or "").lower() == "gzip":
                        with contextlib.suppress(OSError):
                            raw = gzip.decompress(raw)
                    body = raw.decode(errors="replace")
            finally:
                exc.close()
            return exc.code, hdrs, body

    now = time.time()
    try:
        status, hdrs, body = fetch(settings.GEMINI_URL)
        result = parse_gemini_response(status, hdrs, body, now=now)
    except (OSError, ValueError) as exc:
        reason = str(getattr(exc, "reason", exc)) or type(exc).__name__
        return GeminiResult("error", "", reason[:80], now)

    if result.status == "ok" and settings.GEMINI_YT_URL and result.country in settings.GEMINI_YT_PREMIUM_CC2:
        with contextlib.suppress(OSError, ValueError):
            yt_status, _, yt_body = fetch(settings.GEMINI_YT_URL)
            result = parse_youtube_geo(yt_status, yt_body, result, now=now)
    return result


def _free_local_ports(count: int) -> list[int]:
    sockets = []
    ports = []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            sockets.append(s)
            ports.append(s.getsockname()[1])
    finally:
        for s in sockets:
            s.close()
    return ports


def check_gemini_nodes(
    st: client.State,
    names: list[str],
    *,
    on_result=None,
    cancel: threading.Event | None = None,
    timeout: float | None = None,
    workers: int | None = None,
    save: bool = True,
) -> dict[str, GeminiResult]:
    """Probe the given nodes against gemini.google.com via an isolated Mihomo.

    Never touches the live Mihomo routing or active node.
    """
    import concurrent.futures  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    import yaml  # noqa: PLC0415

    targets = list(dict.fromkeys(n for n in names if not st.is_group(n) and st.rec(n)))
    if not targets:
        return {}
    probe_timeout = settings.GEMINI_TIMEOUT if timeout is None else timeout
    worker_count = max(1, min(settings.GEMINI_WORKERS if workers is None else workers, len(targets)))

    config = yaml.safe_load(admin.read_root_file(settings.CONF)) or {}
    cfg_providers = config.get("proxy-providers") or {}
    needed_providers = {prov for n in targets if (prov := st.rec(n).get("provider-name"))}
    inline_names = {n for n in targets if not st.rec(n).get("provider-name")}
    inline_proxies = [
        entry
        for entry in (config.get("proxies") or [])
        if isinstance(entry, dict) and entry.get("name") in inline_names
    ]

    with tempfile.TemporaryDirectory(dir=settings.RUNTIME, prefix="mihomo-gemini.") as d:
        workdir = Path(d)
        probe_providers: dict[str, dict] = {}
        has_http = False
        for idx, pname in enumerate(sorted(needed_providers)):
            rec = cfg_providers.get(pname)
            if not isinstance(rec, dict):
                continue
            cached = _read_provider_cache(pname, rec)
            base_extra = {k: rec[k] for k in ("filter", "exclude-filter", "override") if k in rec}
            if cached and cached.strip():
                suffix = Path(str(rec.get("path") or "")).suffix or ".txt"
                fname = f"prov-{idx}{suffix}"
                (workdir / fname).write_text(cached)
                probe_providers[f"p{idx}"] = {
                    "type": "file",
                    "path": f"./{fname}",
                    "health-check": {"enable": False},
                    **base_extra,
                }
            elif rec.get("type") == "http" and rec.get("url"):
                has_http = True
                entry = {
                    "type": "http",
                    "url": rec["url"],
                    "path": f"./prov-{idx}.yaml",
                    "interval": 86400,
                    "health-check": {"enable": False},
                    **base_extra,
                }
                entry["proxy"] = "DIRECT"
                if "header" in rec:
                    entry["header"] = rec["header"]
                probe_providers[f"p{idx}"] = entry

        if not probe_providers and not inline_proxies:
            common.die("could not load provider configs for Gemini check")

        ports = _free_local_ports(worker_count)
        group_use = list(probe_providers)
        group_proxies = [p["name"] for p in inline_proxies]
        listeners = [
            {
                "name": f"w{i}",
                "type": "http",
                "port": port,
                "listen": "127.0.0.1",
                "proxy": f"W{i}",
            }
            for i, port in enumerate(ports)
        ]
        groups = []
        for i in range(worker_count):
            grp: dict[str, object] = {"name": f"W{i}", "type": "select"}
            if group_proxies:
                grp["proxies"] = group_proxies
            if group_use:
                grp["use"] = group_use
            groups.append(grp)

        probe_cfg: dict[str, object] = {
            "external-controller-unix": "api.sock",
            "log-level": "silent",
            "ipv6": False,
            "listeners": listeners,
            "proxy-groups": groups,
            "rules": ["MATCH,DIRECT"],
        }
        if inline_proxies:
            probe_cfg["proxies"] = inline_proxies
        if probe_providers:
            probe_cfg["proxy-providers"] = probe_providers

        (workdir / "c.yaml").write_text(yaml.safe_dump(probe_cfg, allow_unicode=True, sort_keys=False))
        sock = str(workdir / "api.sock")

        with subprocess.Popen(
            ["mihomo", "-d", d, "-f", str(workdir / "c.yaml")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                deadline = time.monotonic() + (25.0 if has_http else 10.0)
                available: set[str] = set()
                wait = 0.01
                expected_provs = set(probe_providers)
                while time.monotonic() < deadline:
                    if cancel is not None and cancel.is_set():
                        return {}
                    if proc.poll() is not None:
                        break
                    try:
                        status_g, body_g = links.unix_request(sock, "/proxies/W0")
                        if status_g == 200 and isinstance(body_g, dict):
                            members = set(body_g.get("all") or [])
                            if members:
                                available = members
                                if all(t in members for t in targets):
                                    break
                            if not has_http:
                                status_p, body_p = links.unix_request(sock, "/providers/proxies")
                                loaded = (
                                    (body_p.get("providers") or {})
                                    if status_p == 200 and isinstance(body_p, dict)
                                    else {}
                                )
                                if expected_provs <= loaded.keys():
                                    break
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                    time.sleep(wait)
                    wait = min(0.1, wait * 2)
                if not available:
                    common.die("could not start the temporary Mihomo probe for Gemini check")

                work: queue.Queue[str] = queue.Queue()
                for name in targets:
                    work.put(name)
                results: dict[str, GeminiResult] = {}
                lock = threading.Lock()

                def worker(idx: int) -> None:
                    proxy_url = f"http://127.0.0.1:{ports[idx]}"
                    while True:
                        if cancel is not None and cancel.is_set():
                            return
                        try:
                            name = work.get_nowait()
                        except queue.Empty:
                            return
                        if name not in available:
                            res = GeminiResult("error", "", "node unavailable in probe", time.time())
                        else:
                            try:
                                st_put, _ = links.unix_request(
                                    sock, f"/proxies/W{idx}", "PUT", {"name": name}
                                )
                            except OSError as exc:
                                st_put = 0
                                res = GeminiResult("error", "", str(exc)[:80], time.time())
                            else:
                                if st_put != 204:
                                    res = GeminiResult("error", "", f"select HTTP {st_put}", time.time())
                                else:
                                    res = _probe_gemini_via_proxy(proxy_url, timeout=probe_timeout)
                        with lock:
                            results[name] = res
                        if on_result is not None and (cancel is None or not cancel.is_set()):
                            on_result(name, res)

                with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
                    futures = [pool.submit(worker, i) for i in range(worker_count)]
                    for fut in futures:
                        fut.result()
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()

    if save and results:
        save_gemini_cache(results, valid_names=set(st.nodes) | set(st.proxies))
    return results
