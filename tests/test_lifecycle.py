"""The dashboard quits by itself once no tab is open and nothing runs."""
import asyncio

from extraction_pipeline.control import lifecycle


def _watch(has_tab, working, idle=0.05, check=0.01, limit=1.0) -> bool:
    quit_called = []

    async def go():
        try:
            await asyncio.wait_for(lifecycle.watch(has_tab, working, lambda: quit_called.append(True),
                                                   idle_seconds=idle, check_seconds=check), limit)
        except asyncio.TimeoutError:
            pass

    asyncio.run(go())
    return bool(quit_called)


def test_quits_once_no_tab_is_open_for_a_while():
    assert _watch(lambda: False, lambda: False)


def test_an_open_tab_or_running_work_keeps_it_up():
    assert not _watch(lambda: True, lambda: False, limit=0.2)
    assert not _watch(lambda: False, lambda: True, limit=0.2)
    lifecycle.hold("grouping", True)
    try:
        assert lifecycle.busy() == {"grouping"}
        assert not _watch(lambda: False, lambda: False, limit=0.2)
    finally:
        lifecycle.hold("grouping", False)
    assert lifecycle.busy() == set()


def test_a_tab_reconnecting_restarts_the_wait():
    calls = iter([False, False, True] + [False] * 1000)
    # idle 0.05 s, checked every 0.01 s: the tab seen at the third check
    # resets the clock, so quitting comes later but still comes.
    assert _watch(lambda: next(calls), lambda: False)
