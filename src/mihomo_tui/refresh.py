"""One serial refresh per pool, with progress and retry scoped to each source."""

from __future__ import annotations

import subprocess
from typing import NamedTuple

from . import client, common, pools, routing, settings, telegram


class Source(NamedTuple):
    kind: str
    key: str
    label: str

    def run(self, route, pool):
        if self.kind == "telegram":
            reports = []
            if telegram.refresh_telegram_sources(pool, only=self.key, report_to=reports):
                raise common.Fail(reports[-1] if reports else "Could not update Telegram")
            return reports[-1].splitlines()[-1] if reports else "Updated"
        if self.kind == "subscription":
            ok, report = client.refresh_subscription(self.key)
            if not ok:
                raise common.Fail(report.removeprefix(self.key + ": "))
            return report
        group = routing.pool_auto_route(pool) if pool else route
        url = f"/group/{client.q(group)}/delay?url={client.q(settings.TEST_URL)}"
        status, _ = client.api(
            f"{url}&timeout={settings.LIVE_TIMEOUT}", timeout=settings.LIVE_TIMEOUT / 1000 + 2
        )
        if status != 200:
            raise common.Fail(f"Health check failed (HTTP {status})")
        return "Latency checked"


def attached(route, channels, providers, *, local=False):
    items = [Source("telegram", k, v.channel) for k, v in channels.items()]
    items.extend(Source("subscription", key, key) for key in sorted(providers, key=str.casefold))
    if local or (not items and route != "AUTO"):
        items.append(Source("local", route, "Local configs"))
    return items


class Refresh(NamedTuple):
    route: str
    pool: str | None
    label: str
    targets: tuple[Source, ...] = ()
    local: bool = False

    def run(self, worker):
        targets = self.targets
        if not targets:
            channels = telegram.channels(telegram.telegram_sources(), self.pool) if self.pool else {}
            providers = (
                set(client.State.load().subscriptions()) if self.pool or self.route == "AUTO" else set()
            )
            if self.pool and providers:
                providers &= pools.configured_pool_providers(self.pool)
            targets = attached(self.route, channels, providers, local=self.local)
        if not targets:
            raise common.Fail("No subscriptions yet · s to add one")
        for index, src in enumerate(targets, 1):
            if worker.stop.is_set():
                break
            worker.emit(("refresh-start", self.route, src, index, len(targets)))
            try:
                report = src.run(self.route, self.pool)
            except (common.Fail, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                worker.emit(("refresh-result", self.route, src, False, str(exc)))
            else:
                worker.emit(("refresh-result", self.route, src, True, report))
