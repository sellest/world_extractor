import subprocess
import sys
from pathlib import Path

import pytest

from extraction_pipeline.control import finish_note as fn
from extraction_pipeline.control.queue_manager import REPO_ROOT


def _fake_run(returncode=0, stdout="", stderr=""):
    calls = []

    def run_fn(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)

    return run_fn, calls


def test_build_world_db_passes_every_source_and_out(tmp_path):
    run_fn, calls = _fake_run()
    canon, account, db = tmp_path / "m", tmp_path / "p", tmp_path / "world.db"

    fn.build_world_db([(canon, "canon"), (account, "account")], db, run_fn=run_fn)

    cmd, kwargs = calls[0]
    assert cmd == [
        sys.executable, "-m", "world_index.build",
        "--result", f"{canon}=canon", "--result", f"{account}=account", "--out", str(db),
    ]
    assert kwargs["cwd"] == REPO_ROOT


def test_build_world_db_passes_a_single_source(tmp_path):
    run_fn, calls = _fake_run()
    fn.build_world_db([(tmp_path / "m", "canon")], tmp_path / "world.db", run_fn=run_fn)
    assert calls[0][0].count("--result") == 1


def test_build_world_db_requires_at_least_one_source(tmp_path):
    with pytest.raises(ValueError, match="at least one"):
        fn.build_world_db([], tmp_path / "world.db")


def test_build_world_db_returns_the_run_fns_result(tmp_path):
    run_fn, _ = _fake_run(returncode=1, stderr="boom")
    result = fn.build_world_db([(tmp_path / "m", "canon")], tmp_path / "world.db", run_fn=run_fn)
    assert result.returncode == 1
    assert result.stderr == "boom"
