"""Read and update managed files through the installed service-account helper."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from . import common, settings


def admin_enabled() -> bool:
    return (
        not settings.TEST_INSTANCE
        and settings.ADMIN.is_file()
        and tuple(settings.ADMIN_FILES.values()) == (settings.CONF, settings.LINKS, settings.NODES)
        and settings.SUB_GROUPS == ("AUTO", "PROXY")
    )


def admin_call(action: str, **fields):
    result = common.run(
        ["/usr/bin/sudo", "-n", "-u", "mihomo", str(settings.ADMIN), "--admin"],
        input=json.dumps({"action": action, **fields}),
    )
    if result.returncode:
        reason = result.stderr.strip().splitlines()
        common.die("Mihomo administration failed" + (f" — {reason[0]}" if reason else ""))
    try:
        return json.loads(result.stdout)
    except ValueError:
        common.die("Mihomo administration returned an invalid response")


def file_digest(text: str) -> str:
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(text.encode()).hexdigest()


def admin_file_key(path: Path) -> tuple[str, str | None] | None:
    if path.parent == settings.LINKS.parent and (match := settings.POOL_FILE_RE.fullmatch(path.name)):
        return "links", match[1]
    return next(((key, None) for key, value in settings.ADMIN_FILES.items() if value == path), None)


def read_root_file(path: Path, missing_ok: bool = False) -> str:
    """A file that may be root-only: read directly when allowed, else sudo."""
    try:
        return path.read_text()
    except FileNotFoundError:
        if missing_ok:
            return ""
        common.die(f"{path} doesn't exist")
    except PermissionError:
        pass
    if admin_enabled() and (managed := admin_file_key(path)):
        key, provider = managed
        if provider:
            return admin_call("read-pool-links", provider=provider, missing_ok=missing_ok)
        return admin_call("read", file=key, missing_ok=missing_ok)
    r = common.run([*settings.SUDO, "cat", str(path)])
    if r.returncode:
        if missing_ok and "No such file" in r.stderr:
            return ""
        common.die(f"can't read {path}")
    return r.stdout


def write_root_file(path: Path, text: str, append: bool = False) -> None:
    """Write through sudo tee: in place, so the file keeps its owner and mode."""
    if admin_enabled() and (managed := admin_file_key(path)) and managed[0] == "links":
        action = "write-pool-links" if managed[1] else "write-links"
        admin_call(action, provider=managed[1], text=text, append=append)
        return
    if common.run([*settings.SUDO, "tee", *(["-a"] if append else []), str(path)], input=text).returncode:
        common.die(f"could not write {path}")


def admin_supports(operation: str) -> bool:
    """Older installed helpers only support a subset of the current edits."""
    if not admin_enabled():
        return False
    with contextlib.suppress(OSError):
        data = settings.ADMIN.read_bytes()
        return f'"{operation}"'.encode() in data
    return False
