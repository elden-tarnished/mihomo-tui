"""Schedule source refreshes and reconcile Telegram links with pool contents."""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from . import admin, client, common, display, links, locking, pools, routing, settings, storage


class TelegramSource(NamedTuple):
    channel: str
    schedule: str = "6h"
    posts: int = 30
    keep: int = 10
    refreshed: float = 0
    attempted: float = 0


# The first channel retains its original pool key and node markers. Additional
# channels have stable IDs, independent of their editable channel handles.
SEPARATOR = "\x1f"  # not allowed in a printable pool name


def owner(key: str) -> str:
    return key.partition(SEPARATOR)[0]


def source_marker(key: str) -> str:
    if SEPARATOR in key:
        return admin.file_digest(key)[:16]
    return routing.pool_key(key)[-16:]


def channels(sources, pool):
    return {key: source for key, source in sources.items() if owner(key) == pool}


def telegram_sources(*, strict=True) -> dict[str, TelegramSource]:
    try:
        data = json.loads(settings.TELEGRAM_SOURCES.read_text())
        return {pool: TelegramSource(**source) for pool, source in data.items()}
    except FileNotFoundError:
        return {}
    except (AttributeError, TypeError, ValueError, OSError):
        if not strict:
            return {}
        common.die(f"invalid Telegram source settings in {settings.TELEGRAM_SOURCES}")


def telegram_settings(channel: str, schedule: str, posts: int, keep: int) -> TelegramSource:
    channel = channel.strip().lower().rstrip("/")
    if private := re.fullmatch(r"https?://t\.me/c/([0-9]+)(?:/[0-9]+)*", channel):
        channel = "-100" + private[1]
    elif public := re.fullmatch(r"https?://t\.me/(?:s/)?([a-z0-9_]+)(?:/[0-9]+)?", channel):
        channel = "@" + public[1]
    elif not channel.startswith(("@", "-")):
        channel = "@" + channel
    if not re.fullmatch(r"@[a-z][a-z0-9_]{2,31}|-100[0-9]+", channel):
        common.die("use a Telegram channel URL, @username or -100… channel ID")
    schedule = schedule.strip().lower()
    interval = re.fullmatch(r"([1-9][0-9]{0,4})([mh])", schedule)
    if schedule != "off" and not interval:
        slots = {slot.strip() for slot in schedule.split(",")}
        if not all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", slot) for slot in slots):
            common.die("use a schedule like 6h, 08:00,20:00 or off")
        schedule = ",".join(sorted(slots))
    if not 1 <= posts <= 100 or not 0 <= keep <= 100:
        common.die("choose 1–100 posts and 0–100 old configs to keep")
    return TelegramSource(channel, schedule, posts, keep)


def telegram_due(source: TelegramSource, now: float) -> bool:
    if source.schedule == "off" or (source.attempted > source.refreshed and now - source.attempted < 300):
        return False
    if interval := re.fullmatch(r"([0-9]+)([mh])", source.schedule):
        return now - source.refreshed >= int(interval[1]) * (3600 if interval[2] == "h" else 60)
    today = datetime.fromtimestamp(now)
    slots = source.schedule.split(",")
    for slot in reversed(slots):
        hour, minute = map(int, slot.split(":"))
        start = today.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        if start <= now:
            return source.refreshed < start
    if source.refreshed > 0:
        hour, minute = map(int, slots[-1].split(":"))
        yesterday = (today - timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return source.refreshed < yesterday.timestamp()
    return False


def save_telegram_source(pool: str, source: TelegramSource | None, *, key=None, extra=False) -> None:
    import secrets  # noqa: PLC0415

    key = pool + SEPARATOR + secrets.token_hex(8) if extra else key or pool
    if owner(key) != pool:
        common.die("Invalid source for this pool")
    if source is not None:
        pools.pool_target(pool, client.State.load())
    with locking.locked_file(
        settings.TELEGRAM_SOURCES.with_suffix(".lock"), "a Telegram refresh is in progress"
    ):
        sources = telegram_sources()
        if source is None:
            sources.pop(key, None)
        else:
            if any(k != key and v.channel == source.channel for k, v in channels(sources, pool).items()):
                common.die("Channel already linked to this pool")
            previous = sources.get(key)
            if previous and previous.channel == source.channel:
                source = source._replace(refreshed=previous.refreshed, attempted=previous.attempted)
            sources[key] = source
        storage.save_json(settings.TELEGRAM_SOURCES, {name: item._asdict() for name, item in sources.items()})

    if source and source.schedule != "off" and not settings.TEST_INSTANCE:
        systemctl = ["systemctl", "--user"]
        if common.run([*systemctl, "is-enabled", "--quiet", settings.TELEGRAM_TIMER]).returncode != 0:
            common.run([*systemctl, "daemon-reload"])
        if common.run([*systemctl, "enable", "--now", settings.TELEGRAM_TIMER]).returncode:
            common.die(
                f"source saved. Start scheduled refresh with "
                f"systemctl --user enable --now {settings.TELEGRAM_TIMER}"
            )


def telegram_fetch(source: TelegramSource) -> tuple[int, str]:
    uv = settings.HOME / ".local/bin/uv"
    worker = [
        "uv" if not uv.is_file() else str(uv),
        "run",
        "--offline",
        "--script",
        str(Path(__file__).with_name("telegram_worker.py")),
    ]
    try:
        result = common.run(
            [*worker, "--limit", str(source.posts), source.channel], timeout=45, stdin=subprocess.DEVNULL
        )
    except subprocess.TimeoutExpired:
        common.die(f"{source.channel}: Telegram took too long to respond")
    except FileNotFoundError:
        common.die("install uv to fetch Telegram posts")
    if result.returncode:
        detail = next((line for line in reversed(result.stderr.splitlines()) if line.strip()), "")
        common.die(f"{source.channel}: Telegram fetch failed" + (f" — {detail}" if detail else ""))
    try:
        posts = [json.loads(line) for line in result.stdout.splitlines()]
        text = "\n".join("\n".join([post["text"], *post["links"]]) for post in posts)
    except (KeyError, TypeError, ValueError):
        common.die(f"{source.channel}: invalid response from the Telegram fetcher")
    if len(text.encode()) > settings.IMPORT_BYTES:
        common.die(f"{source.channel}: Telegram posts exceed 2 MiB")
    return len(posts), text


@locking.edit_lock
def replace_telegram_links(pool: str, text: str, keep: int, *, key=None) -> str:
    st = client.State.load()
    provider, path = pools.pool_target(pool, st)
    current = admin.read_root_file(path, missing_ok=True)
    pool_id = source_marker(key or pool)

    def is_managed(name: str) -> bool:
        marker = settings.TELEGRAM_NODE.search(name)
        return marker is not None and marker[1] == pool_id

    old, manual = {}, []
    for line in current.splitlines():
        name = routing.link_name(line)
        if settings.LINK_RE.fullmatch(line.strip()) and is_managed(name):
            old[name] = line
        else:
            manual.append(line)
    existing = {links.link_identity(line): name for name, line in old.items()}
    records = {node["name"]: node for node in st.providers[provider].get("proxies") or []}
    with locking.locked_file(storage.stars_file().with_suffix(".lock"), "another star update is in progress"):
        starred = storage.load_stars() & old.keys()
        ranked = []
        for name in old:
            if name in starred:
                continue
            history = display.hist(records.get(name, {}))
            if not history or history[-1] > 0:
                ranked.append((history[-1] if history else float("inf"), name))
        retained = {name for _, name in sorted(ranked)[:keep]} | starred
        for route in (settings.GROUP, routing.pool_route(pool)):
            if (pinned := st.rec(route).get("now")) in old:
                retained.add(pinned)

        entries, _ = links.import_candidates(text, pool, False)
        seen = {links.link_identity(line) for line in manual if settings.LINK_RE.fullmatch(line)}
        fresh, pending = {}, {}
        for _, raw, _ in entries:
            uri, error = links.prepare_link(raw)
            key = links.link_identity(uri)
            if error or key in seen or common.menu_text(uri) != uri:
                continue
            seen.add(key)
            if key in existing:
                name = existing[key]
                fresh[name] = old[name]
            else:
                pending[key] = uri

        parsed = links.parse_links(list(pending.values()))
        for (key, uri), node in zip(pending.items(), parsed, strict=True):
            if node is None:
                continue
            name = common.menu_text(node[0]).strip()
            name = "Telegram config" if not name or name.startswith(("+", "-")) else display.cut(name, 56)
            fingerprint = admin.file_digest(repr(key))[:12]
            name += f" · tg-{pool_id}-{fingerprint}"
            fresh[name] = links.rename_link(uri, name)
        if not fresh:
            return "No usable share links. Kept the previous configs."
        wanted = {name: uri for name, uri in old.items() if name in retained}
        wanted.update(fresh)
        if old == wanted and {name for name in records if is_managed(name)} == wanted.keys():
            return f"{len(wanted)} Telegram configs already current"

        if not (settings.TEST_INSTANCE or admin.admin_enabled()):
            common.die("install the Mihomo administration helper before refreshing Telegram pool links")
        endpoint = f"/providers/proxies/{client.q(provider)}"
        storage.replace_managed_file(path, "\n".join([*manual, *wanted.values()]) + "\n")
        status, _ = client.api(endpoint, "PUT", timeout=15)
        status_read, loaded = client.api(endpoint)
        records = loaded.get("proxies") or [] if isinstance(loaded, dict) else []
        names = {node["name"] for node in records if is_managed(node["name"])}
        if status != 204 or status_read != 200 or names != wanted.keys():
            storage.replace_managed_file(path, current)
            if client.api(endpoint, "PUT", timeout=15)[0] != 204 and names != old.keys():
                client.restart()
            common.die("Mihomo rejected the Telegram refresh. Restored the previous links file.")
        kept_names = wanted.keys() - fresh.keys()
        kept = len(kept_names)
        starred_kept = len(kept_names & starred)
        replaced = len(old.keys() - wanted.keys())
        kept_text = f"{kept} older kept ({starred_kept} starred)" if starred_kept else f"{kept} older kept"
        return f"{len(fresh)} from Telegram · {kept_text} · {replaced} replaced"


def refresh_telegram_sources(pool: str | None = None, *, due: bool = False, only=None, report_to=None) -> int:
    if due and not settings.TELEGRAM_SOURCES.exists():
        return 0
    failed = False
    with locking.locked_file(
        settings.TELEGRAM_SOURCES.with_suffix(".lock"), "a Telegram refresh is in progress"
    ):
        sources = telegram_sources()
        if pool is not None and not channels(sources, pool):
            common.die(f"no Telegram source linked to pool '{pool}'")
        now = time.time()
        targets = [
            name
            for name, source in sources.items()
            if (pool is None or owner(name) == pool)
            and (only is None or name == only)
            and (not due or telegram_due(source, now))
        ]
        if only is not None and not targets:
            common.die("Source is no longer linked")
        if not targets:
            if not due:
                print("No Telegram sources linked. Open a pool's Telegram source menu.")
            return 0
        if not settings.TEST_INSTANCE and not client.running():
            if due:
                return 0
            common.die("start Mihomo before refreshing Telegram sources")
        active = routing.pool_names(client.State.load())
        reports = []
        for name in targets:
            if due and owner(name) not in active:
                continue  # archived pools resume when restored
            source = sources[name]._replace(attempted=time.time())
            previous_suppress = common._suppress_notify
            if due:
                common._suppress_notify = True
            try:
                posts, text = telegram_fetch(source)
                report = replace_telegram_links(owner(name), text, source.keep, key=name)
                if report.startswith("No usable"):
                    common.die(report)
            except common.Fail as error:
                failed = True
                if only is not None:
                    reports.append(str(error))
            else:
                source = source._replace(refreshed=time.time())
                reports.append(f"{owner(name)} · {source.channel} · {posts} posts\n{report}")
            finally:
                common._suppress_notify = previous_suppress
            sources[name] = source
            storage.save_json(
                settings.TELEGRAM_SOURCES, {key: item._asdict() for key, item in sources.items()}
            )
    if report_to is not None:
        report_to.extend(reports)
    elif reports:
        print("\n\n".join(reports))
    return int(failed)
