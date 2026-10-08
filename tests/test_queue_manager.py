from pathlib import Path

from extraction_pipeline.control.queue_manager import QueueManager, log_path_for


class FakeProcess:
    def __init__(self):
        self._running = True
        self.terminated = False

    def poll(self):
        return None if self._running else 0

    def terminate(self):
        self.terminated = True
        self._running = False

    def finish(self):
        self._running = False


def make_qm(tmp_path: Path, launches: list):
    def launch_fn(job, status_path):
        proc = FakeProcess()
        launches.append((job, proc))
        return proc
    return QueueManager(tmp_path, launch_fn=launch_fn)


def test_add_and_remove_job(tmp_path: Path):
    qm = make_qm(tmp_path, [])
    job = qm.add_job("vault", "out", ["chapters/*"], None)
    assert len(qm.queue) == 1
    assert qm.remove_job(job.id) is True
    assert qm.queue == []
    assert qm.remove_job("nope") is False


def test_exclusive_extraction_starts_immediately_and_leaves_queue_paused(tmp_path):
    launches = []
    qm = make_qm(tmp_path, launches)
    job = qm.start_exclusive_job("vault", "output", ["*"], ["characters"], "canon")
    assert launches[0][0] == job
    assert qm.active["job"] == job
    assert qm.paused and not qm.queue
    launches[0][1].finish()
    qm.poll()
    assert qm.active is None
    assert qm.get_history()[0]["id"] == job.id


def test_exclusive_extraction_refuses_to_overtake_queued_work(tmp_path):
    import pytest

    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["*"], None)
    with pytest.raises(RuntimeError, match="Finish or clear"):
        qm.start_exclusive_job("other", "out", ["*"], ["characters"], "canon")
    assert not launches
    assert len(qm.queue) == 1


def test_try_start_next_launches_the_first_queued_job(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)
    qm.add_job("vault", "out", ["guilds/*"], None)
    qm.paused = False

    qm.try_start_next()

    assert len(launches) == 1
    assert launches[0][0].only_globs == ["chapters/*"]
    assert len(qm.queue) == 1  # second job still waiting
    assert qm.active is not None


def test_a_fresh_queue_starts_paused_and_does_not_auto_launch(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)

    qm.poll()  # the UI's periodic tick

    assert launches == []
    assert qm.active is None


def test_poll_starts_the_first_job_once_the_queue_is_resumed(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)
    qm.resume_queue()

    assert len(launches) == 1


def test_poll_advances_queue_when_active_job_finishes(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)
    qm.add_job("vault", "out", ["guilds/*"], None)
    qm.paused = False
    qm.try_start_next()

    launches[0][1].finish()
    qm.poll()

    assert len(launches) == 2  # second job auto-started
    assert launches[1][0].only_globs == ["guilds/*"]
    history = qm.get_history()
    assert len(history) == 1
    assert history[0]["only_globs"] == ["chapters/*"]
    assert history[0]["exit_code"] == 0


def test_stop_active_pauses_the_queue_instead_of_advancing(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)
    qm.add_job("vault", "out", ["guilds/*"], None)
    qm.paused = False
    qm.try_start_next()

    assert qm.stop_active() is True
    assert launches[0][1].terminated is True
    assert qm.paused is True

    launches[0][1].finish()
    qm.poll()

    assert len(launches) == 1  # queue did NOT auto-advance
    assert qm.active is None
    history = qm.get_history()
    assert history[0]["stopped_by_user"] is True


def test_resume_queue_unpauses_and_starts_the_next_job(tmp_path: Path):
    launches = []
    qm = make_qm(tmp_path, launches)
    qm.add_job("vault", "out", ["chapters/*"], None)
    qm.paused = False
    qm.try_start_next()
    qm.stop_active()
    launches[0][1].finish()
    qm.poll()

    qm.add_job("vault", "out", ["guilds/*"], None)
    qm.resume_queue()

    assert qm.paused is False
    assert len(launches) == 2


def test_state_survives_a_new_queue_manager_instance(tmp_path: Path):
    qm1 = make_qm(tmp_path, [])
    qm1.add_job("vault", "out", ["chapters/*"], None)

    qm2 = make_qm(tmp_path, [])  # fresh instance, same state_dir
    assert len(qm2.queue) == 1
    assert qm2.queue[0].only_globs == ["chapters/*"]


# ---------------- why a crashed job crashed ----------------

class CrashingProcess(FakeProcess):
    def __init__(self, exit_code: int):
        super().__init__()
        self._exit_code = exit_code

    def poll(self):
        return None if self._running else self._exit_code


def _qm_with_exit(tmp_path: Path, exit_code: int, log_text: str | None):
    """A job that ends with exit_code, having written log_text where
    _default_launch would have pointed its stdout."""
    def launch_fn(job, status_path):
        if log_text is not None:
            path = log_path_for(status_path.parent, job)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(log_text, encoding="utf-8")
        return CrashingProcess(exit_code)
    qm = QueueManager(tmp_path, launch_fn=launch_fn)
    qm.add_job("vault", "out", ["*"], None)
    qm.paused = False
    qm.try_start_next()
    qm.active["process"].finish()
    qm.poll()
    return qm


def test_a_crashed_job_carries_its_log_into_history(tmp_path: Path):
    trace = "Traceback (most recent call last):\n  ...\nAPIConnectionError: Connection error."
    qm = _qm_with_exit(tmp_path, exit_code=1, log_text=f"[####----] 696/1010\n{trace}\n")
    entry = qm.get_history()[0]
    assert entry["exit_code"] == 1
    assert "APIConnectionError" in entry["log_tail"]
    assert entry["log_path"].endswith(".log")


def test_a_clean_run_carries_no_log_to_read(tmp_path: Path):
    qm = _qm_with_exit(tmp_path, exit_code=0, log_text="[########] 1010/1010\nsummary written\n")
    entry = qm.get_history()[0]
    assert entry["log_tail"] is None
    assert entry["log_path"] is None


def test_the_progress_bar_does_not_crowd_out_the_traceback(tmp_path: Path):
    # The bar rewrites one line with \r; naive tailing returns only that.
    bar = "".join(f"\r[##] {i}/1010" for i in range(900))
    qm = _qm_with_exit(tmp_path, exit_code=1, log_text=f"{bar}\nValueError: the real reason\n")
    assert "ValueError: the real reason" in qm.get_history()[0]["log_tail"]
