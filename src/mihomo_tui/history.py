"""Remember the previous selector choice, never the transient winner of Auto."""

from __future__ import annotations

import contextlib
import json

from . import client, common, display, pools, routing, settings, storage


def selection(state):
    route = state.rec(settings.GROUP).get("now")
    if route and route.startswith(settings.POOL_PREFIX) and state.is_group(route):
        return [route, state.rec(route).get("now")]
    return [route, None]


def path():
    return storage.stars_file().with_name("pick-previous.json")


def switch(target, pool):
    previous = selection(client.State.load())
    if pool is None:
        client.set_to(target)
        current = [target, None]
    else:
        pools.select_pool(pool, target)
        current = [routing.pool_route(pool), target or routing.pool_auto_route(pool)]
    if previous != current and previous[0]:
        with contextlib.suppress(OSError):
            storage.save_json(path(), {"previous": previous, "current": current})


def undo():
    state = client.State.load()
    try:
        record = json.loads(path().read_text())
        if selection(state) != record["current"]:
            raise ValueError
        route, choice = record["previous"]
        if not isinstance(route, str) or route not in state.rec(settings.GROUP).get("all", []):
            raise ValueError
        if choice is not None:
            if (
                not isinstance(choice, str)
                or not route.startswith(settings.POOL_PREFIX)
                or choice not in state.rec(route).get("all", [])
            ):
                raise ValueError
            pool = display.pool_label(route)
            switch(None if choice == routing.pool_auto_route(pool) else choice, pool)
            return
    except (OSError, ValueError, TypeError, KeyError):
        common.die("No previous selection available for this route")
    switch(route, None)
