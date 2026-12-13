"""Run background jobs and publish service snapshots to the terminal thread."""

from __future__ import annotations

import contextlib
import io
import os
import queue
import subprocess
import sys
import threading
import time
from typing import NamedTuple

from . import client, common, display, settings, storage


class Snapshot(NamedTuple):
    state: object
    ipv6: bool | None
    config: dict | None = None
    version: str = "?"
    stars: frozenset[str] | None = None
    star_rev: int | None = None


class TtyOutput(io.StringIO):
    def isatty(self):
        # Operations that report to the terminal should still use their
        # terminal path while their output is being collected.
        return True


class WorkerOutput:
    """Route each operation's output to its buffer while other threads keep running."""

    def __init__(self, stream):
        self.stream = stream
        self.local = threading.local()

    def __getattr__(self, name):
        return getattr(getattr(self.local, "output", self.stream), name)


class Worker:
    """Serialize probes and operations. Only the main thread edits UI state."""

    def __init__(self, wake_fd=None):
        self.wake_fd = wake_fd
        self.version = None
        self.jobs = queue.Queue()
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.guard = threading.Lock()
        self.star_rev = 0
        self.stdout = WorkerOutput(sys.stdout)
        self.stderr = WorkerOutput(sys.stderr)
        self.working = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def emit(self, event):
        self.events.put(event)
        with self.guard:
            if self.wake_fd is not None:
                with contextlib.suppress(OSError):
                    os.write(self.wake_fd, b"\0")

    def bump_stars(self):
        with self.guard:
            self.star_rev += 1
            return self.star_rev

    def snapshot(self, *, refresh_version=False):
        with self.guard:
            rev = self.star_rev
        for key in ("/proxies", "/providers/proxies", "/configs"):
            if self.stop.is_set():
                return None
            status, value = client.api(key)
            if status != 200 or not isinstance(value, dict):
                value = {}
            if key == "/proxies":
                if settings.GROUP not in (value.get("proxies") or {}):
                    return None
                proxies = value
            elif key == "/providers/proxies":
                if not value:
                    return None
                providers = value
            else:
                config = value
        if self.version is None or refresh_version:
            status, value = client.api("/version")
            self.version = value.get("version", "?") if status == 200 and isinstance(value, dict) else "?"
        stars = frozenset(storage.load_stars(strict=False))
        return Snapshot(
            client.State(proxies, providers), config.get("ipv6"), config, self.version, stars, rev
        )

    def run(self):
        snapshot = self.snapshot()
        first = True
        interval = 0 if snapshot else settings.LIVE_EVERY
        last = client.last_checked(snapshot.state) if self.count(snapshot) else 0
        age = time.time() - last
        if last and 0 <= age < settings.LIVE_EVERY:
            self.emit(("tested", time.strftime("%H:%M:%S", time.localtime(last)), snapshot, False))
            first = False
            interval = max(1.0, settings.LIVE_EVERY - age)
        else:
            self.emit(("snapshot", snapshot, False))
        deadline = time.monotonic() + interval
        while not self.stop.is_set():
            try:
                kind, arg = self.jobs.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                kind, arg = ("first" if first else "round"), None
            if self.stop.is_set():
                break
            if kind == "job":
                with self.guard:
                    if self.stop.is_set():
                        break
                    self.working = True
                try:
                    modal, action, refresh = arg
                    outcome = self.operation(action)
                    if self.stop.is_set():
                        break
                    if refresh and outcome != (False, "", ""):
                        snapshot = self.snapshot(refresh_version=True)
                        self.emit(("snapshot", snapshot, False))
                    self.emit(("done", modal, outcome))
                finally:
                    with self.guard:
                        self.working = False
            else:
                snapshot = self.probe(snapshot, kind, arg)
                if snapshot and kind in {"first", "sort"}:
                    first = False
            count = self.count(snapshot)
            interval = settings.LIVE_EVERY * max(1, (count + 39) // 40)
            deadline = time.monotonic() + interval

    def count(self, snapshot):
        if snapshot is None:
            return 0
        state = snapshot.state
        return sum(not state.is_group(node) for node in state.rec(settings.GROUP).get("all") or [])

    def probe(self, snapshot, kind, target):
        if snapshot is None or kind == "round":
            snapshot = self.snapshot()
        if not snapshot or self.stop.is_set() or (kind in {"round", "first"} and not self.jobs.empty()):
            self.emit(("snapshot", snapshot, False))
            return snapshot

        name = display.label(target) if target else str(self.count(snapshot))
        self.emit(("probe", name))
        if target:
            _, _, error = self.operation(
                lambda: client.test_one(snapshot.state, target, settings.LIVE_TIMEOUT)
            )
        else:
            _, _, error = self.operation(lambda: client.fresh_test(settings.LIVE_TIMEOUT))
        if error:
            self.emit(("error", error))
        if not self.stop.is_set() and (kind != "round" or self.jobs.empty()):
            snapshot = self.snapshot()
        self.emit(("tested", time.strftime("%H:%M:%S"), snapshot, kind in {"sort", "first"}))
        return snapshot

    def operation(self, action):
        output = TtyOutput()
        self.stdout.local.output = self.stderr.local.output = output
        try:
            result = action()
            return result, output.getvalue(), ""
        except (common.Fail, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            return False, "", str(error) or "Operation failed"
        finally:
            del self.stdout.local.output
            del self.stderr.local.output

    def background(self, owner, action, done):
        def run():
            result, _, error = self.operation(action)
            self.emit(("background", owner, done, result, error))

        threading.Thread(target=run, daemon=True).start()

    def confirm(self, question, detail, yes):
        reply = queue.Queue()
        self.emit(("confirm", question, detail, yes, reply))
        while not self.stop.is_set():
            try:
                return reply.get(timeout=0.1)
            except queue.Empty:
                pass
        return False

    def close(self):
        # Health checks may already be in a socket read. Writes must finish
        # their existing rollback/reload logic before the process goes away.
        with self.guard:
            self.stop.set()
            self.wake_fd = None
            working = self.working
        self.jobs.put(("close", None))
        if working:
            self.thread.join()
