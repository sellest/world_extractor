"""
When the dashboard quits: by its Quit button, or by itself once no browser
tab has been open for IDLE_EXIT_SECONDS. Closing the last tab used to leave
the server running in its terminal until Ctrl+C.

Module state, because NiceGUI runs app.py once per tab: work started in one
tab (name grouping, the developer's run-all) has to keep the server alive
after that tab closes, and a running world update does too.
"""
from __future__ import annotations

import asyncio
import time
from typing import Callable

IDLE_EXIT_SECONDS = 30
CHECK_SECONDS = 5

_busy: set[str] = set()
_watching = False


def hold(name: str, busy: bool) -> None:
    """Marks in-process work that quitting would cut short."""
    if busy:
        _busy.add(name)
    else:
        _busy.discard(name)


def busy() -> set[str]:
    return set(_busy)


async def watch(has_tab: Callable[[], bool], working: Callable[[], bool], quit_: Callable[[], None],
                idle_seconds: float = IDLE_EXIT_SECONDS, check_seconds: float = CHECK_SECONDS) -> None:
    """Calls quit_ once no tab is open and nothing runs for idle_seconds.
    Only one watcher runs, however many tabs start one."""
    global _watching
    if _watching:
        return
    _watching = True
    try:
        idle_since = None
        while True:
            await asyncio.sleep(check_seconds)
            if has_tab() or working() or _busy:
                idle_since = None
                continue
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since >= idle_seconds:
                quit_()
                return
    finally:
        _watching = False
