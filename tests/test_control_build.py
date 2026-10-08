import asyncio
import importlib
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from world_index.worlds import WorldPaths
from extraction_pipeline.control.world_pipeline import WorldPipeline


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
    monkeypatch.setattr(app, "_grouping_running", False)
    monkeypatch.setattr(app, "_refresh_readiness", Mock())
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"provider": "ollama"}))
    monkeypatch.setattr(app.gn.api_keys, "key_for", lambda _provider: None)
    for name in ("fn_all_status", "fn_all_progress", "fn_all_button", "fn_merge_status",
                 "fn_check_status", "fn_combine_status", "fn_build_status", "fn_alias_review_column", "ar_status_label"):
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


@pytest.mark.parametrize("extraction_fails", [False, True])
def test_world_workflow_waits_for_extraction_and_stops_on_failure(dashboard, monkeypatch, tmp_path, extraction_fails):
    app, paths, _ = dashboard
    paths.vault.mkdir()
    pipeline = WorldPipeline(tmp_path / "updates.json")
    monkeypatch.setattr(app, "world_pipeline", pipeline)
    monkeypatch.setattr(app, "_world_running", False)
    monkeypatch.setattr(app, "_world_issue", lambda *_: None)
    monkeypatch.setattr(app, "world_folder_select", Mock(value=["Journal"]))
    monkeypatch.setattr(app, "world_layer_select", Mock(value="account"))
    for name in ("world_ready_label", "world_status_label", "world_progress", "world_summary_label"):
        monkeypatch.setattr(app, name, Mock())
    calls = []

    async def extract(*args):
        calls.append("extract started")
        await asyncio.sleep(0)
        if extraction_fails:
            raise RuntimeError("model unavailable")
        calls.append("extract finished")
        return "2 notes"

    monkeypatch.setattr(app, "_extract_world", extract)

    def merge(*args):
        assert calls[-1] == "extract finished"
        calls.append("merge")
        return []

    app.merge_mod.merge_all.side_effect = merge
    monkeypatch.setattr(app.gn, "ensure_frontier_groups", Mock(return_value={"groups": []}))
    asyncio.run(app.do_world_update())
    record = pipeline.get(app._world_key(paths))
    assert not app._world_running
    if extraction_fails:
        assert record["status"] == "failed" and record["next_step"] == 0
        app.merge_mod.merge_all.assert_not_called()
        app.fn.build_world_db.assert_not_called()
    else:
        assert record["status"] == "completed"
        assert calls == ["extract started", "extract finished", "merge"]
        app.gn.ensure_frontier_groups.assert_called_once()
        app.ce.combine_all.assert_called_once()
        app.fn.build_world_db.assert_called_once()


@pytest.mark.parametrize("exit_code, stopped", [(0, False), (1, False), (0, True)])
def test_world_extraction_checks_its_own_job_result(dashboard, monkeypatch, exit_code, stopped):
    app, paths, _ = dashboard
    queue = Mock(active=None)
    queue.start_exclusive_job.return_value = SimpleNamespace(id="own-job")
    queue.get_history.return_value = [
        {"id": "different-job", "exit_code": 0},
        {"id": "own-job", "exit_code": exit_code, "stopped_by_user": stopped,
         "log_tail": "model error", "final_status": {"done": 3}},
    ]
    monkeypatch.setattr(app, "qm", queue)
    monkeypatch.setattr(app, "_world_stop_requested", False)
    if stopped:
        with pytest.raises(app.PipelineStopped):
            asyncio.run(app._extract_world(paths, ["Journal"], "account"))
    elif exit_code:
        with pytest.raises(RuntimeError, match="model error"):
            asyncio.run(app._extract_world(paths, ["Journal"], "account"))
    else:
        assert asyncio.run(app._extract_world(paths, ["Journal"], "account")) == "3 units processed"
    assert queue.start_exclusive_job.call_args.args == (str(paths.vault), str(paths.root), ["Journal/*"], list(app.UI_SCHEMAS), "account")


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


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_api_build_groups_names_before_combine_on_first_run(dashboard, monkeypatch, provider):
    app, paths, _ = dashboard
    paths.name_groups.unlink()
    paths.db.unlink()
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"provider": provider}))

    def group(root, out, settings):
        assert root == paths.merged
        assert settings.provider == provider
        assert not app.ce.combine_all.called
        report = {"groups": [{"names": ["Vex"], "confidence": "high"}], "issues": {}}
        out.write_text(json.dumps(report), encoding="utf-8")
        return report

    grouping = Mock(side_effect=group)
    monkeypatch.setattr(app.gn, "ensure_frontier_groups", grouping)
    asyncio.run(app.do_run_all())
    grouping.assert_called_once()
    app.ce.combine_all.assert_called_once()
    app.fn.build_world_db.assert_called_once()
    assert app._all_stages == 4
    assert "Done" in app.fn_all_status.set_text.call_args.args[0]


def test_failed_auto_grouping_preserves_database_and_releases_build(dashboard, monkeypatch):
    app, paths, _ = dashboard
    original = paths.name_groups.read_bytes()
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"provider": "openai"}))
    monkeypatch.setattr(app.gn, "ensure_frontier_groups", Mock(side_effect=ValueError("API unavailable")))
    asyncio.run(app.do_run_all())
    app.ce.combine_all.assert_not_called()
    app.fn.build_world_db.assert_not_called()
    assert paths.name_groups.read_bytes() == original
    assert "API unavailable" in app.fn_all_status.set_text.call_args.args[0]
    assert not app._all_running
    app.fn_all_button.enable.assert_called()


def test_local_extraction_uses_an_available_api_key_for_grouping(dashboard, monkeypatch):
    app, _, _ = dashboard
    monkeypatch.setattr(app.gn.api_keys, "key_for", lambda p: "fake" if p == "openai" else None)
    grouping = Mock(return_value={"groups": [], "reused": True})
    monkeypatch.setattr(app.gn, "ensure_frontier_groups", grouping)
    asyncio.run(app.do_run_all())
    grouping.assert_called_once()
    app.fn.build_world_db.assert_called_once()
    assert app._all_stages == 4


def test_auto_grouping_and_alias_check_run_as_separate_stages(dashboard, monkeypatch):
    app, _, _ = dashboard
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"provider": "anthropic"}))
    monkeypatch.setattr(app.gn, "ensure_frontier_groups", Mock(return_value={"groups": [], "reused": True}))
    app.fn_all_alias_check.value = True
    asyncio.run(app.do_run_all())
    app.gn.ensure_frontier_groups.assert_called_once()
    app.am.check_names.assert_called_once()
    app.fn.build_world_db.assert_called_once()
    assert app._all_stages == 5
    assert app.fn_all_progress.set_value.call_args.args == (1.0,)


def test_switching_mcp_client_updates_the_config_path_and_preview(dashboard, monkeypatch, tmp_path):
    app, _, _ = dashboard
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(app, "mcp_client_select", Mock(value="chatgpt"))
    monkeypatch.setattr(app, "mcp_config_input", Mock(value=str(tmp_path / "config.toml")))
    monkeypatch.setattr(app, "mcp_preview", Mock())
    monkeypatch.setattr(app, "mcp_status_label", Mock())
    asyncio.run(app.do_mcp_client_change())
    app.mcp_config_input.set_value.assert_called_once_with(str(tmp_path / "config.toml"))
    assert "```toml" in app.mcp_preview.set_content.call_args.args[0]
    assert "[mcp_servers.world]" in app.mcp_preview.set_content.call_args.args[0]
    assert "not configured yet" in app.mcp_status_label.set_text.call_args.args[0]


def test_mcp_install_uses_the_selected_client(dashboard, monkeypatch, tmp_path):
    app, _, _ = dashboard
    path = tmp_path / "config.toml"
    monkeypatch.setattr(app, "mcp_client_select", Mock(value="chatgpt"))
    monkeypatch.setattr(app, "mcp_config_input", Mock(value=str(path)))
    monkeypatch.setattr(app, "mcp_preview", Mock())
    monkeypatch.setattr(app, "mcp_status_label", Mock())
    install = Mock()
    monkeypatch.setattr(app.mcps, "install", install)
    asyncio.run(app.do_mcp_install())
    assert install.call_args.args == (path, app._mcp_entry(), "chatgpt")


def test_mcp_install_error_is_shown_without_claiming_success(dashboard, monkeypatch, tmp_path):
    app, _, _ = dashboard
    monkeypatch.setattr(app, "mcp_client_select", Mock(value="chatgpt"))
    monkeypatch.setattr(app, "mcp_config_input", Mock(value=str(tmp_path / "config.toml")))
    monkeypatch.setattr(app, "mcp_status_label", Mock())
    monkeypatch.setattr(app.mcps, "install", Mock(side_effect=ValueError("invalid config")))
    asyncio.run(app.do_mcp_install())
    assert "invalid config" in app.mcp_status_label.set_text.call_args.args[0]
    assert app.ui.notify.call_args.kwargs["type"] == "negative"


def test_canceling_a_new_world_restores_the_selected_world_and_folders(dashboard, monkeypatch):
    app, _, _ = dashboard
    monkeypatch.setattr(app, "_world_editing", False)
    monkeypatch.setattr(app, "_world_edit_snapshot", None)
    select = Mock(value="Original")
    select.set_value.side_effect = lambda v: setattr(select, "value", v)
    monkeypatch.setattr(app, "world_select", select)
    for field, value in (("vault_input", "/original/notes"), ("out_input", "/original/output"),
                         ("world_name_input", "Original"), ("fn_sources_input", "")):
        monkeypatch.setattr(app, field, Mock(value=value))
    monkeypatch.setattr(app, "folder_select", Mock(value=["Journal"]))
    monkeypatch.setattr(app, "pdf_state", {"pdf": "book.pdf", "folder": "/converted"})
    monkeypatch.setattr(app, "world_dialog", Mock())
    monkeypatch.setattr(app, "world_dialog_title", Mock())
    monkeypatch.setattr(app, "render_world_fields", Mock(return_value=(app.world_name_input, app.vault_input, app.out_input)))
    monkeypatch.setattr(app, "refresh_paths", Mock())
    monkeypatch.setattr(app, "refresh_folder_options", Mock())
    app.do_world_new()
    assert app._world_editing and select.value is None
    assert app.world_name_input.value == ""
    app.world_name_input.value = "Unsaved draft"
    app.vault_input.value = "/different/notes"
    app.do_world_cancel()
    assert not app._world_editing and app._world_edit_snapshot is None
    assert select.value == "Original"
    assert app.world_name_input.value == "Original"
    assert app.vault_input.value == "/original/notes"
    assert app.out_input.value == "/original/output"
    app.folder_select.set_value.assert_called_once_with(["Journal"])
    app.world_dialog.close.assert_called_once()


def test_build_in_progress_blocks_opening_world_editor(dashboard, monkeypatch):
    app, _, _ = dashboard
    monkeypatch.setattr(app, "_all_running", True)
    monkeypatch.setattr(app, "world_dialog", Mock())
    app.do_world_new()
    app.world_dialog.open.assert_not_called()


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
