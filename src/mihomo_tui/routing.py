"""Identify pools, providers and node names without contacting the service."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from . import admin, common, settings

if TYPE_CHECKING:
    from . import client


def pool_key(name: str) -> str:
    check_group_name(name)
    if name != name.strip() or name.casefold() == "all":
        common.die("choose a pool name other than All")
    return "pool-links-" + admin.file_digest(name.casefold())[:16]


def pool_route(name: str) -> str:
    return f"{settings.POOL_PREFIX}{name}"


def pool_auto_route(name: str) -> str:
    return f"Pool Auto · {name}"


def pool_names(st: client.State) -> list[str]:
    return sorted(
        (
            name[len(settings.POOL_PREFIX) :]
            for name in st.proxies[settings.GROUP].get("all") or []
            if name.startswith(settings.POOL_PREFIX) and st.rec(name).get("type") == "Selector"
        ),
        key=str.casefold,
    )


def archived_pool_names(st: client.State) -> list[str]:
    active = set(st.proxies[settings.GROUP].get("all") or [])
    return sorted(
        (
            name
            for route, record in st.proxies.items()
            if route.startswith(settings.POOL_PREFIX)
            and route not in active
            and record.get("type") == "Selector"
            and (name := route.removeprefix(settings.POOL_PREFIX))
            and common.menu_text(name) == name
            and len(name) <= 80
            and name == name.strip()
            and name.casefold() != "all"
            and pool_key(name) in st.providers
            and st.rec(pool_auto_route(name)).get("type") == "URLTest"
        ),
        key=str.casefold,
    )


def check_group_name(group: str) -> None:
    if not group or common.menu_text(group) != group or len(group) > 80:
        common.die("group name must contain 1–80 printable characters")


def link_name(line: str) -> str:
    """The node name in a share link: the part after '#', or vmess' "ps"."""
    import base64  # noqa: PLC0415
    import urllib.parse  # noqa: PLC0415  (only deleting needs these)

    line = line.strip()
    if line.startswith("vmess://") and "@" not in line.partition("#")[0]:
        body = line[8:].partition("#")[0]
        try:
            return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).get("ps", "")
        except (ValueError, AttributeError):
            return ""
    return urllib.parse.unquote(line.rsplit("#", 1)[1]) if "#" in line else ""


def is_link_provider(provider: str | None) -> bool:
    return provider == settings.LINKS_PROVIDER or bool(
        provider and settings.POOL_PROVIDER_RE.fullmatch(provider)
    )
