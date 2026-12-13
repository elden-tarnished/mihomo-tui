"""Serialize file updates across the picker and background refresh timer."""

from __future__ import annotations

import contextlib
from pathlib import Path

from . import common, settings


@contextlib.contextmanager
def locked_file(path: Path, busy: str):
    import fcntl  # noqa: PLC0415

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            common.die(busy)
        yield


def edit_lock(action):
    """Serialize config and provider edits across menus and scheduled refreshes."""
    import functools  # noqa: PLC0415

    @functools.wraps(action)
    def locked(*args, **kwargs):
        with locked_file(settings.LIBRARY.with_suffix(".lock"), "another VPN edit is in progress"):
            return action(*args, **kwargs)

    return locked
