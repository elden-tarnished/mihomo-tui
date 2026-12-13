"""Persist groups and stars, replace providers and roll back failed config changes."""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import admin, client, common, locking, settings


def library() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(settings.LIBRARY.read_text())
    except FileNotFoundError:
        return {"links": {}, "subscriptions": {}}
    except (OSError, ValueError):
        common.die("could not read saved VPN groups")
    if not isinstance(data, dict) or any(
        not isinstance(data.get(kind), dict)
        or any(not isinstance(value, str) for value in data[kind].values())
        for kind in ("links", "subscriptions")
    ):
        common.die("invalid saved VPN groups")
    return data


def save_json(path: Path, data: dict) -> None:
    import tempfile  # noqa: PLC0415

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        staged = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False)
            f.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def save_library(data: dict[str, dict[str, str]]) -> None:
    save_json(settings.LIBRARY, data)


def forget_group_member(kind: str, name: str) -> None:
    data = library()
    if data[kind].pop(name, None) is not None:
        save_library(data)


def stars_file() -> Path:
    if settings.STARS == settings._DEFAULT_STARS and settings.LIBRARY != settings._DEFAULT_LIBRARY:
        return settings.LIBRARY.with_name("pick-stars.json")
    return settings.STARS


def load_stars(*, strict: bool = True) -> set[str]:
    path = stars_file()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        if not strict:
            return set()
        common.die(f"could not read starred configs in {path}")
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("stars"), list)
        or any(not isinstance(name, str) or not name for name in raw["stars"])
    ):
        if not strict:
            return set()
        common.die(f"invalid starred configs in {path}")
    return set(raw["stars"])


def _save_stars_locked(path: Path, stars: set[str]) -> None:
    save_json(path, {"stars": sorted(stars)})


def toggle_stars(names: list[str]) -> tuple[bool, set[str]]:
    """Star all if any target is unstarred; unstar all if every target is already starred."""
    targets = [n for n in dict.fromkeys(names) if isinstance(n, str) and n]
    if not targets:
        return False, load_stars()
    path = stars_file()
    with locking.locked_file(path.with_suffix(".lock"), "another star update is in progress"):
        current = load_stars()
        star = any(n not in current for n in targets)
        if star:
            current.update(targets)
        else:
            current.difference_update(targets)
        _save_stars_locked(path, current)
        return star, current


def _forget_stars_locked(path: Path, names: list[str] | set[str]) -> None:
    if not names or not path.exists():
        return
    current = load_stars()
    before = len(current)
    current.difference_update(names)
    if len(current) != before:
        _save_stars_locked(path, current)


def replace_managed_file(path: Path, text: str) -> None:
    """Stage in the same directory and keep the provider's ownership and mode."""
    if admin.admin_enabled() and (managed := admin.admin_file_key(path)) and managed[0] == "links":
        action = "write-pool-links" if managed[1] else "write-links"
        admin.admin_call(action, provider=managed[1], text=text)
        return
    temp = common.run([*settings.SUDO, "mktemp", f"{path}.XXXXXX"])
    if temp.returncode:
        common.die(f"could not stage {path}")
    staged = temp.stdout.strip()
    try:
        preserve = [*settings.SUDO, "cp", "--attributes-only", "--preserve=mode,ownership", str(path), staged]
        if (
            common.run([*settings.SUDO, "test", "-e", str(path)]).returncode == 0
            and common.run(preserve).returncode
        ):
            common.die(f"could not preserve ownership and mode of {path}")
        admin.write_root_file(Path(staged), text)
        if common.run([*settings.SUDO, "mv", "-fT", staged, str(path)]).returncode:
            common.die(f"could not replace {path}")
    finally:
        common.run([*settings.SUDO, "rm", "-f", staged])


def apply_config(new: str, *, old: str | None = None, edits: list[dict] | None = None) -> str:
    """Validate a new config.yaml with mihomo -t, back up the old one, write,
    restart. Returns the backup's path."""
    if edits is not None and old is not None and admin.admin_enabled():
        after = admin.file_digest(new)
        backup = admin.admin_call("config", before=admin.file_digest(old), after=after, edits=edits)
        bak = str(settings.CONF.with_name(backup))
        print(f"config updated (backup: {bak}), restarting mihomo…")
        try:
            client.restart(bak)
        except common.Fail:
            admin.admin_call("rollback", backup=backup, after=after)
            client.restart()
            common.die("restored the previous config after the new config failed to start")
        return bak

    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory(dir=settings.RUNTIME, prefix="mihomo-tui.") as tmp:
        Path(tmp, "config.yaml").write_text(new)
        # same check as the guide: SAFE_PATHS for the file providers in /etc/mihomo
        t = common.run(
            [
                *settings.SUDO,
                "env",
                f"SAFE_PATHS={settings.CONF.parent}",
                "mihomo",
                "-t",
                "-d",
                str(settings.CONF.parent),
                "-f",
                f"{tmp}/config.yaml",
            ]
        )
        if t.returncode or "test is successful" not in t.stdout + t.stderr:
            common.die("new config failed 'mihomo -t' — nothing changed")
    bak = f"{settings.CONF}.bak-{time.strftime('%F-%H%M%S')}-{time.time_ns() % 10**9:09d}"
    if common.run([*settings.SUDO, "cp", "-p", str(settings.CONF), bak]).returncode:
        common.die(f"could not back up {settings.CONF} — nothing changed")
    replace_managed_file(settings.CONF, new)
    print(f"config updated (backup: {bak}), restarting mihomo…")
    try:
        client.restart(bak)
    except common.Fail:
        replace_managed_file(settings.CONF, admin.read_root_file(Path(bak)))
        client.restart()
        common.die("restored the previous config after the new config failed to start")
    return bak
