"""Run the terminal event loop and clean up signal handlers and the window PID."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import time
from pathlib import Path

from . import client, display, settings
from .keys import Keys
from .menu import Menu
from .renderer import Renderer
from .terminal import Terminal
from .widgets import BusyModal, CardModal, SpeedModal


def run_live_menu(keep=None, window=False):
    terminal = Terminal(display.palette())
    pidfile = Path(settings.RUNTIME, "mihomo-tui.window.pid")

    def exit_on_signal(*_):
        raise SystemExit(0)

    with contextlib.ExitStack() as cleanup:
        wake_read, wake_write = os.pipe()
        cleanup.callback(os.close, wake_read)
        cleanup.callback(os.close, wake_write)
        os.set_blocking(wake_read, False)
        os.set_blocking(wake_write, False)
        menu = Menu(keep, window, wake_write)
        keys = Keys(terminal.fd, wake_read)

        def resize(*_):
            with contextlib.suppress(OSError):
                os.write(wake_write, b"\0")

        for sig, handler in (
            (signal.SIGTERM, exit_on_signal),
            (signal.SIGHUP, exit_on_signal),
            (signal.SIGWINCH, resize),
        ):
            previous = signal.signal(sig, handler)
            cleanup.callback(signal.signal, sig, previous)
        try:
            if window:
                pidfile.write_text(str(os.getpid()))
            cleanup.enter_context(contextlib.redirect_stdout(menu.worker.stdout))
            cleanup.enter_context(contextlib.redirect_stderr(menu.worker.stderr))
            if not settings.TEST_INSTANCE and not client.running():
                menu.offer_start()
            menu.worker.thread.start()
            with terminal.alternate():
                previous_frame = None
                keypresses = []
                while not menu.finished:
                    changed = menu.events()
                    if menu.finished:
                        break
                    size = shutil.get_terminal_size((100, 22))
                    renderer = Renderer(menu, size.columns, size.lines)
                    modal = menu.modal
                    animating = (
                        menu.probing
                        or bool(menu.refreshing)
                        or bool(menu.gemini_pending)
                        or isinstance(modal, BusyModal)
                        or (isinstance(modal, CardModal) and modal.pending)
                        or (isinstance(modal, SpeedModal) and modal.running)
                    )
                    toast_visible = menu.toast is not None and menu.toast[2] > renderer.now
                    frame_state = (size, renderer.spinner() if animating else None, toast_visible)
                    if changed or keypresses or frame_state != previous_frame:
                        terminal.paint(*renderer.render())
                    previous_frame = frame_state
                    timeout = None
                    if keys.pending:
                        timeout = 0.035
                    elif animating:
                        timeout = 0.10
                    elif toast_visible:
                        timeout = max(0.01, menu.toast[2] - time.monotonic())
                    keypresses = keys.read(timeout)
                    for key in keypresses:
                        menu.key(key)
                        if menu.finished:
                            break
            if menu.final_output and not window:
                terminal.write(menu.final_output.rstrip() + "\n")
        finally:
            if menu.gemini_cancel is not None:
                menu.gemini_cancel.set()
            while menu.modals:
                menu.pop()
            menu.worker.close()
            with contextlib.suppress(OSError):
                if window and pidfile.read_text() == str(os.getpid()):
                    pidfile.unlink()
