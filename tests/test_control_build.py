import asyncio
import importlib
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from world_index.worlds import WorldPaths


@pytest.fixture
def dashboard(monkeypatch, tmp_path):
    # Import the real handlers without starting a server or startup timers.
    from nicegui import ui

    monkeypatch.setattr(ui, "run", Mock())
    timers = []

    def timer(_interval, callback, **_kwargs):
        result = SimpleNamespace(callback=callback, cancel=Mock())
        timers.append(result)
        return result

    monkeypatch.setattr(ui, "timer", timer)
    app = importlib.import_module("extraction_pipeline.control.app")
    timers.clear()
    paths = WorldPaths(tmp_path / "vault", tmp_path / "output")
    paths.process.mkdir(parents=True)
    paths.result.mkdir()
    paths.name_groups.write_text(json.dumps({"groups": []}), encoding="utf-8")
    paths.db.touch()
    monkeypatch.setattr(app, "_fn_paths", lambda: paths)
    monkeypatch.setattr(app, "_paths", lambda **_kwargs: paths)
    monkeypatch.setattr(app, "_all_running", False)
    for name in ("fn_all_status", "fn_all_progress", "fn_all_button", "fn_merge_status",
                 "fn_check_status", "fn_combine_status", "fn_build_status", "fn_alias_review_column"):
        monkeypatch.setattr(app, name, Mock())
    monkeypatch.setattr(app, "fn_all_alias_check", Mock(value=False))
    monkeypatch.setattr(app, "fn_schema_select", SimpleNamespace(value=["characters"]))
    monkeypatch.setattr(app, "fn_sources_input", SimpleNamespace(value=""))
    monkeypatch.setattr(ui, "notify", Mock())
    monkeypatch.setattr(app.merge_mod, "merge_all", Mock(return_value=[]))
    monkeypatch.setattr(app.ce, "combine_all", Mock(return_value=[]))
    monkeypatch.setattr(app.fn, "build_world_db", Mock(return_value=subprocess.CompletedProcess([], 0, "", "")))
    monkeypatch.setattr(app.ln, "collect_names", Mock(return_value={"Vex"}))
    monkeypatch.setattr(app.am, "check_names", Mock(return_value=[]))
    monkeypatch.setattr(app, "_client_or_notify", Mock(return_value=object()))

    async def io_bound(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(app.run, "io_bound", io_bound)

    async def render(_container, _results, _groups, on_applied):
        await on_applied()

    monkeypatch.setattr(app, "_render_alias_check_results", render)
    return app, paths, timers


def test_run_all_skips_model_by_default_and_uses_selected_schemas(dashboard):
    app, paths, timers = dashboard
    asyncio.run(app.do_run_all())

    app.am.check_names.assert_not_called()
    app.ln.collect_names.assert_not_called()
    app._client_or_notify.assert_not_called()
    assert app.merge_mod.merge_all.call_args.args == (paths.process, ["characters"])
    assert app.ce.combine_all.call_args.args == (paths.merged, paths.name_groups, paths.result)
    app.fn.build_world_db.assert_called_once_with([(paths.result, "canon")], paths.db)
    assert app.fn_all_progress.set_value.call_args.args == (1.0,)
    assert "Done" in app.fn_all_status.set_text.call_args.args[0]
    assert not app._all_running
    assert all(t.cancel.called for t in timers)


def test_alias_check_opt_in_pauses_and_continues_once_settled(dashboard, monkeypatch):
    app, paths, _ = dashboard
    app.fn_all_alias_check.value = True
    app.am.check_names.return_value = [{"name": "Vex", "status": "proposed"}]
    continuations = []

    async def render(_container, _results, _groups, on_applied):
        continuations.append(on_applied)

    monkeypatch.setattr(app, "_render_alias_check_results", render)
    asyncio.run(app.do_run_all())
    assert app.am.check_names.call_args.args[:2] == (["Vex"], paths.db)
    assert app._all_running
    assert "Waiting for your decision" in app.fn_all_status.set_text.call_args.args[0]
    app.ce.combine_all.assert_not_called()

    # Repeated clicks cannot launch a second build during review.
    asyncio.run(app.do_run_all())
    assert app.merge_mod.merge_all.call_count == 1
    asyncio.run(continuations[0]())
    app.ce.combine_all.assert_called_once()
    app.fn.build_world_db.assert_called_once()
    assert not app._all_running


def test_first_build_skips_opted_in_alias_check(dashboard):
    app, paths, _ = dashboard
    paths.db.unlink()
    app.fn_all_alias_check.value = True
    asyncio.run(app.do_run_all())
    app.am.check_names.assert_not_called()
    app.fn.build_world_db.assert_called_once()
    assert app._all_stages == 3


def test_missing_name_groups_stops_before_combine(dashboard):
    app, paths, _ = dashboard
    paths.name_groups.unlink()
    asyncio.run(app.do_run_all())
    app.ce.combine_all.assert_not_called()
    app.fn.build_world_db.assert_not_called()
    assert "not found" in app.fn_all_status.set_text.call_args.args[0]
    assert not app._all_running


@pytest.mark.parametrize("failure", ["merge", "combine", "build"])
def test_run_all_failure_reports_error_and_releases_button(dashboard, failure):
    app, _, timers = dashboard
    if failure == "merge":
        app.merge_mod.merge_all.side_effect = ValueError("invalid chunk")
    elif failure == "combine":
        app.ce.combine_all.side_effect = ValueError("invalid groups")
    else:
        app.fn.build_world_db.return_value = subprocess.CompletedProcess([], 1, "", "broken database")
    asyncio.run(app.do_run_all())
    assert "Stopped:" in app.fn_all_status.set_text.call_args.args[0]
    assert app.fn_all_progress.set_value.call_args.args[0] < 1
    assert not app._all_running
    app.fn_all_button.enable.assert_called()
    assert all(t.cancel.called for t in timers)


def test_progress_reports_work_items_without_completing_collect_stage(dashboard):
    app, _, timers = dashboard
    app._all_stages = 4

    def worker(*, on_progress):
        on_progress(2, 5, "Baron Vex")
        timers[-1].callback()
        assert "2/5" in app.fn_all_status.set_text.call_args.args[0]
        assert "Baron Vex" in app.fn_all_status.set_text.call_args.args[0]
        assert "elapsed" in app.fn_all_status.set_text.call_args.args[0]
        assert app.fn_all_progress.set_value.call_args.args == (0.35,)

    asyncio.run(app._run_all_step(2, "Alias check (names)", worker, report_progress=True))
    assert timers[-1].cancel.called
    app.fn_all_progress.reset_mock()
    asyncio.run(app._run_all_step(2, "Collect names", lambda: [], complete_stage=False))
    assert app.fn_all_progress.set_value.call_args.args == (0.25,)
