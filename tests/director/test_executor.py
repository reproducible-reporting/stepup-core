# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Unit tests for stepup.core.director.executor"""

import asyncio
import contextlib
import signal
import threading
from types import SimpleNamespace

import attrs
import pytest
from core_common import StuckWork

import stepup.core.launch.copy as copy_mod
import stepup.core.launch.worker as worker_mod
from stepup.core.director.executor import Executor, NoOverwriteDict, Run
from stepup.core.director.hash_queue import HashJob
from stepup.core.enums import HashUpdateCause, Need, StepState, StopLevel
from stepup.core.exceptions import HashCancelledError, PathError
from stepup.core.graph.file import File, FileState
from stepup.core.graph.outcome import ChildOutcome, ResourceUsage
from stepup.core.graph.step import Step
from stepup.core.graph.workflow import Workflow
from stepup.core.hash import FileHash, StepHash, compute_inp_hashes
from stepup.core.launch.worker import ThreadWorker, Worker
from stepup.core.path import Path


def _make_executor(
    *, reporter=None, scheduler=None, workflow=None, db=None, keep_going=False
) -> Executor:
    """Build an `Executor` with dummy collaborators, sufficient for `report()` tests."""
    return Executor(
        scheduler=scheduler,
        workflow=workflow,
        db=db,
        reporter=reporter,
        explain_rerun=False,
        keep_going=keep_going,
        live_progress=False,
        write_joblog=False,
    )


class _FakeReporter:
    """Records `report()` and progress-bar calls instead of sending them anywhere."""

    def __init__(self):
        self.calls = []
        self.jobs = []

    async def __call__(self, tag, label, pages=None):
        self.calls.append((tag, label, pages))

    def job_started(self, job_i, letter, label):
        self.jobs.append(("start", job_i, letter, label))

    def job_stopped(self, job_i):
        self.jobs.append(("stop", job_i))


class _NullDB:
    """A no-op stand-in for `DBSession`, sufficient for `report()`'s `async with self.db:`."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


def _make_failed_run() -> Run:
    step = SimpleNamespace(
        i=1, label="false", command_and_workdir=("false", "."), uses_shell=lambda: None
    )
    run = Run(step, job_i=1)
    run.success = False
    run.outcome = ChildOutcome(1, "", "")
    return run


def test_report_drains_scheduler_after_failure_by_default():
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler, db=_NullDB())
    run = _make_failed_run()

    asyncio.run(executor._report_run(run))

    tag, _label, _pages = reporter.calls[0]
    assert tag == "FAIL"
    assert scheduler.draining is True


def test_report_leaves_scheduler_running_with_keep_going():
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler, db=_NullDB(), keep_going=True)
    run = _make_failed_run()

    asyncio.run(executor._report_run(run))

    tag, _label, _pages = reporter.calls[0]
    assert tag == "FAIL"
    assert scheduler.draining is False


def _make_worker_run(job_i: int) -> Run:
    step = SimpleNamespace(i=1, label="./step.sh")
    return Run(step, job_i=job_i)


class _WorkCancelledError(Exception):
    """Raised by a fake `work` callable to simulate reacting to `cancel_event`."""


async def testrun_work_thread_happy_path():
    executor = _make_executor()
    run = _make_worker_run(11)

    def work(cancel_event):
        return "done"

    result = await executor._run_work_thread(run, work)

    assert result == "done"
    assert run.worker is None
    assert 11 not in executor.running


async def testrun_work_thread_interrupt():
    started = threading.Event()

    def work(cancel_event):
        started.set()
        assert cancel_event.wait(10)
        raise _WorkCancelledError("boom")

    executor = _make_executor()
    run = _make_worker_run(12)
    task = asyncio.ensure_future(executor._run_work_thread(run, work))
    await asyncio.to_thread(started.wait, 10)

    # Exercises the ThreadWorker branch in interrupt(), which cancels the work at every level.
    executor.interrupt(StopLevel.TERMINATE)

    # Must not propagate as a task exception: any error from the work callable fails
    # just this run, instead of crashing the job loop (see testrun_work_thread_exception).
    result = await task
    assert result is None
    assert run.success is False
    assert "boom" in run.outcome.stderr
    assert run.worker is None
    assert 12 not in executor.running


async def testrun_work_thread_exception():
    def work(cancel_event):
        raise ValueError("boom")

    executor = _make_executor()
    run = _make_worker_run(13)

    result = await executor._run_work_thread(run, work)

    assert result is None
    assert run.success is False
    assert "boom" in run.outcome.stderr
    assert run.worker is None
    assert 13 not in executor.running


async def testrun_work_thread_abandoned():
    executor = _make_executor()
    run = _make_worker_run(14)
    with StuckWork() as work:
        task = asyncio.create_task(executor._run_work_thread(run, work))
        await work.wait_started()
        executor.interrupt(StopLevel.KILL)
        result = await asyncio.wait_for(task, 5)

    assert result is None
    assert run.success is False
    assert "abandoned" in run.outcome.stderr
    assert run.worker is None
    assert 14 not in executor.running


async def testrun_work_thread_skipped_after_kill():
    """Work started after a kill could never be stopped, so it is not started at all."""
    executor = _make_executor()
    executor.interrupt(StopLevel.KILL)
    run = _make_worker_run(15)
    calls = []

    result = await executor._run_work_thread(run, calls.append)

    assert result is None
    assert calls == []
    assert run.success is False
    assert "skipped" in run.outcome.stderr
    assert 15 not in executor.running


class _FakeProcessWorker(Worker):
    """A worker that records the signals it is sent instead of touching a process."""

    def __init__(self, job_i: int):
        super().__init__(job_i=job_i)
        self.calls = []

    def _describe(self) -> str:
        return "fake process"

    def _signal(self, sig: int) -> None:
        self.calls.append(sig)


def test_interrupt_delivers_the_stop_level_to_every_process_worker():
    """How a level reaches a process is up to the worker, the executor only passes it on."""
    executor = _make_executor()
    stops = []
    for job_i in 31, 32:
        run = _make_worker_run(job_i)
        run.worker = _FakeProcessWorker(job_i)
        run.worker._stop = lambda level, job_i=job_i: stops.append((job_i, level))
        executor.running[job_i] = run
    idle = _make_worker_run(33)
    executor.running[33] = idle

    executor.interrupt(StopLevel.INTERRUPT)
    executor.interrupt(StopLevel.KILL)

    assert stops == [
        (31, StopLevel.INTERRUPT),
        (32, StopLevel.INTERRUPT),
        (31, StopLevel.KILL),
        (32, StopLevel.KILL),
    ]


def test_suspend_resume_without_job_control(monkeypatch: pytest.MonkeyPatch):
    """Where steps cannot be stopped, a suspension only does the bookkeeping."""
    monkeypatch.setattr(worker_mod, "suspend_available", lambda: False)
    executor = _make_executor()
    run = _make_worker_run(23)
    worker = _FakeProcessWorker(23)
    run.worker = worker
    executor.running[23] = run

    executor.suspend()
    nrun, seconds = executor.resume()

    assert worker.calls == []
    assert nrun == 1
    assert executor.suspended_total == seconds


@pytest.mark.requires_suspend
def test_suspend_resume_signal_process_workers():
    """Steps are stopped with `SIGSTOP` and continued with `SIGCONT`."""
    executor = _make_executor()
    run = _make_worker_run(21)
    worker = _FakeProcessWorker(21)
    run.worker = worker
    executor.running[21] = run

    executor.suspend()
    assert worker.calls == [signal.SIGSTOP]
    nrun, seconds = executor.resume()
    assert worker.calls == [signal.SIGSTOP, signal.SIGCONT]
    assert nrun == 1
    assert seconds >= 0.0
    assert executor.suspended_total == seconds


async def test_suspend_leaves_hash_threads_alone():
    """A `ThreadWorker` runs inside the director, which is suspended as a whole."""
    executor = _make_executor()
    run = _make_worker_run(22)
    run.worker = ThreadWorker(job_i=22, work=lambda cancel_event: None)
    executor.running[22] = run

    executor.suspend()
    executor.resume()

    # Unlike interrupt(), suspension must not cancel the computation.
    assert not run.worker._cancel_event.is_set()


def test_suspend_is_idempotent_and_resume_needs_a_suspend():
    """A second suspension does not restart the clock, and a stray resume does nothing."""
    executor = _make_executor()
    assert executor.resume() == (0, 0.0)

    executor.suspend()
    first_start = executor._suspend_start
    executor.suspend()
    assert executor._suspend_start == first_start

    executor.resume()
    assert executor._suspend_start is None
    total = executor.suspended_total
    assert executor.resume() == (0, 0.0)
    assert executor.suspended_total == total


def _make_command_run(job_i: int) -> Run:
    """Build a `Run` whose step answers everything `_run_command` asks of it."""
    step = SimpleNamespace(
        i=1,
        label="./step.sh",
        command_and_workdir=("./step.sh", Path(".")),
        uses_shell=lambda: False,
        get_need=lambda: Need.DEFAULT,
        get_env_overrides=dict,
        out_paths=lambda: (),
        vol_paths=lambda: (),
    )
    return Run(step, job_i=job_i)


@pytest.mark.parametrize(
    ("wtime", "expected"), [(10.0, 5.0), (1.0, 0.0)], ids=["discounted", "clamped"]
)
async def test_run_command_discounts_suspended_time(
    monkeypatch: pytest.MonkeyPatch, wtime: float, expected: float
):
    """Time spent suspended is not recorded as time the step spent working.

    The second case checks the clamp at zero, which the `CHECK(wtime >= 0)` constraint
    on the `step_outcome` table depends on.
    """
    workflow = SimpleNamespace(create_dirs=lambda paths: None, infra_env={})
    executor = _make_executor(reporter=_FakeReporter(), db=_NullDB(), workflow=workflow)
    run = _make_command_run(23)

    async def fake_launch_command(*args, **kwargs):
        executor.suspend()
        # Pretend the suspension lasted 5 seconds instead of waiting for it.
        executor._suspend_start -= 5.0
        executor.resume()
        return ChildOutcome(0, "", "", ResourceUsage(wtime=wtime))

    monkeypatch.setattr("stepup.core.director.executor.launch_command", fake_launch_command)
    await executor._run_command(run)

    assert executor.suspended_total >= 5.0
    assert run.outcome.usage.wtime == pytest.approx(max(0.0, wtime - executor.suspended_total))
    assert run.outcome.usage.wtime == pytest.approx(expected, abs=0.1)


async def test_run_command_not_started_after_kill(monkeypatch: pytest.MonkeyPatch):
    """A command started after a kill would not be stopped by it."""
    workflow = SimpleNamespace(create_dirs=lambda paths: None, infra_env={})
    executor = _make_executor(reporter=_FakeReporter(), db=_NullDB(), workflow=workflow)
    run = _make_command_run(24)

    async def forbidden_launch_command(*args, **kwargs):
        raise AssertionError("No command may start after a kill.")

    monkeypatch.setattr("stepup.core.director.executor.launch_command", forbidden_launch_command)
    executor.interrupt(StopLevel.KILL)
    await executor._run_command(run)

    assert run.success is False
    assert run.outcome.returncode == 1
    assert "not started" in run.outcome.stderr
    assert 24 not in executor.running


async def test_run_command_not_started_without_dirs(monkeypatch: pytest.MonkeyPatch):
    """A step whose directories cannot be created fails without launching its command."""
    message = "Could not create the directory sub/deeper: Not a directory: sub"

    def create_dirs(paths):
        raise PathError(message) from NotADirectoryError(20, "Not a directory", "sub")

    workflow = SimpleNamespace(create_dirs=create_dirs, infra_env={})
    executor = _make_executor(reporter=_FakeReporter(), db=_NullDB(), workflow=workflow)
    run = _make_command_run(25)

    async def forbidden_launch_command(*args, **kwargs):
        raise AssertionError("No command may start without its directories.")

    monkeypatch.setattr("stepup.core.director.executor.launch_command", forbidden_launch_command)
    await executor._run_command(run)

    assert run.success is False
    assert run.outcome.returncode == 1
    assert run.outcome.stdout == ""
    assert run.outcome.stderr == f"{message}\n"
    assert 25 not in executor.running


async def test_base_env_applies_overlay_of_workflow(wfs: Workflow, monkeypatch):
    """The environment of a step agrees with `Workflow.getenv`, which is stored and hashed."""
    monkeypatch.setenv("ENV_VAR_TEST_STEPUP_OVERLAID", "environ")
    monkeypatch.setenv("ENV_VAR_TEST_STEPUP_PLAIN", "environ")
    monkeypatch.delenv("ENV_VAR_TEST_STEPUP_EXTRA", raising=False)
    wfs.infra_env["ENV_VAR_TEST_STEPUP_OVERLAID"] = "overlay"
    wfs.infra_env["ENV_VAR_TEST_STEPUP_EXTRA"] = "overlay"
    executor = _make_executor(workflow=wfs, db=wfs.db)

    assert executor.base_env["ENV_VAR_TEST_STEPUP_OVERLAID"] == "overlay"
    assert executor.base_env["ENV_VAR_TEST_STEPUP_EXTRA"] == "overlay"
    assert executor.base_env["ENV_VAR_TEST_STEPUP_PLAIN"] == "environ"
    for name in executor.base_env:
        assert executor.base_env[name] == wfs.getenv(name)


async def test_base_env_follows_new_startup_i(wfs: Workflow):
    """After a recheck, the steps see the new `STEPUP_STARTUP_I`, not the cached one."""
    async with wfs.db:
        wfs.assign_startup_i()
    executor = _make_executor(workflow=wfs, db=wfs.db)
    assert executor.base_env["STEPUP_STARTUP_I"] == "1"

    async with wfs.db:
        wfs.assign_startup_i()
    assert executor.base_env["STEPUP_STARTUP_I"] == "2"
    # Without a change, the cache is reused.
    assert executor.base_env is executor.base_env


async def test_execute_job_hashes_nothing_after_abandoning_a_copy(wfs: Workflow, monkeypatch):
    """A copy stuck on a dead mount must not be followed by a hash that gets stuck as well."""
    async with wfs.db:
        wfs.define_step(wfs.root, "cp -p a.txt b.txt")
        step = wfs.find(Step, "cp -p a.txt b.txt")
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(
        draining=False,
        record_run_started=lambda step_i: None,
        record_run_stopped=lambda step_i, *, succeeded: None,
    )
    executor = _make_executor(reporter=reporter, scheduler=scheduler, workflow=wfs, db=wfs.db)
    hash_calls = []
    monkeypatch.setattr(
        "stepup.core.director.executor.compute_both_hashes", lambda *args: hash_calls.append(args)
    )

    with StuckWork() as work:
        monkeypatch.setattr(copy_mod, "_copy_file", work)
        task = asyncio.create_task(executor.execute_job(1, step, {}, []))
        await work.wait_started()
        executor.interrupt(StopLevel.KILL)
        await asyncio.wait_for(task, 5)

    assert hash_calls == []
    async with wfs.db:
        assert step.get_state() == StepState.FAILED
    tag, _label, pages = reporter.calls[-1]
    assert tag == "FAIL"
    stderr = "\n".join(body for title, body in pages if "error" in title.lower())
    assert "Abandoned the copy to" in stderr
    assert "Hash computation was skipped" in stderr


def test_no_overwrite_dict_allows_insertion_of_new_keys():
    d = NoOverwriteDict()
    d[1] = "a"
    d[2] = "b"
    assert d[1] == "a"
    assert d[2] == "b"
    with pytest.raises(KeyError):
        d[2] = "c"


#
# Hash cancellation during shutdown must fail the step gracefully, not crash the job loop
# (see the `except HashCancelledError` clause in `Executor._run_work_thread`, shared by
# `_new_run`, `_compute_out_step_hash`, and `_compute_full_step_hash`).
#


async def _raise_hash_cancelled(self):
    raise HashCancelledError("/some/path")


async def testnew_run_cancelled_reports_failure_instead_of_raising(wfs: Workflow, monkeypatch):
    async with wfs.db:
        wfs.define_step(wfs.root, "echo hi")
        step = wfs.find(Step, "echo hi")

    monkeypatch.setattr(ThreadWorker, "run_in_thread", _raise_hash_cancelled)
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(
        draining=False, record_run_stopped=lambda step_i, *, succeeded: None
    )
    executor = _make_executor(reporter=reporter, scheduler=scheduler, db=wfs.db)

    run, new_hash = await executor._new_run(1, step, [], [])

    assert new_hash is None
    assert run.success is False
    assert "cancelled" in run.outcome.stderr
    async with wfs.db:
        assert step.get_state() == StepState.FAILED
    assert reporter.calls[-1][0] == "FAIL"


async def test_compute_out_step_hash_cancelled_reports_failure(wfs: Workflow, monkeypatch):
    async with wfs.db:
        wfs.define_step(wfs.root, "echo hi")
        step = wfs.find(Step, "echo hi")

    monkeypatch.setattr(ThreadWorker, "run_in_thread", _raise_hash_cancelled)
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(
        draining=False, record_run_stopped=lambda step_i, *, succeeded: None
    )
    executor = _make_executor(reporter=reporter, scheduler=scheduler, db=wfs.db)
    run = Run(step, job_i=1)
    step_hash = StepHash.from_inp(step.label, {}, {}, explained=False)

    new_hash, all_out_hashes = await executor._compute_out_step_hash(run, step_hash)

    assert new_hash is None
    assert all_out_hashes == {}
    assert run.success is False
    assert "cancelled" in run.outcome.stderr


async def test_compute_out_step_hash_returns_unchanged_outputs(wfs: Workflow, tmpdir):
    """An output whose content did not change is returned with its fresh stat.

    The workflow can only store that stat if the hash reaches it,
    and without it stored, `FileHash.refreshed` digests the output again on every run.
    """
    with contextlib.chdir(tmpdir):
        with open("out.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("hello")
        fresh = FileHash.unknown().refreshed("out.txt")
        stale = attrs.evolve(fresh, mtime=fresh.mtime - 10.0, inode=fresh.inode + 1)
        async with wfs.db:
            wfs.define_step(wfs.root, "make out.txt", out_paths=["out.txt"])
            step = wfs.find(Step, "make out.txt")
            wfs.update_file_hash("out.txt", stale, cause=HashUpdateCause.SUCCEEDED)
            step.reset_for_rerun()
            assert wfs.find(File, "out.txt").get_state() == FileState.OUTDATED

        executor = _make_executor(reporter=_FakeReporter(), workflow=wfs, db=wfs.db)
        run = Run(step, job_i=1)
        step_hash = StepHash.from_inp(step.label, {}, {}, explained=False)

        new_hash, all_out_hashes = await executor._compute_out_step_hash(run, step_hash)

        assert new_hash is not None
        assert run.success
        assert list(all_out_hashes) == ["out.txt"]
        # `==` cannot see the difference, so the stat fields are compared directly.
        assert all_out_hashes["out.txt"] == stale
        assert all_out_hashes["out.txt"].stat_differs(stale)


async def test_compute_full_step_hash_cancelled_returns_sentinel_without_raising(
    wfs: Workflow, monkeypatch
):
    """Unlike `_new_run` and `_compute_out_step_hash`, `_compute_full_step_hash` does not
    finalize the run itself: `execute_job` already finalizes unconditionally afterward,
    and does so correctly given `run.success = False` and no new hashes to report."""
    async with wfs.db:
        wfs.define_step(wfs.root, "echo hi")
        step = wfs.find(Step, "echo hi")
        state_before = step.get_state()

    monkeypatch.setattr(ThreadWorker, "run_in_thread", _raise_hash_cancelled)
    reporter = _FakeReporter()
    executor = _make_executor(reporter=reporter, db=wfs.db)
    run = Run(step, job_i=1)

    new_hash, new_inp_hashes, all_out_hashes = await executor._compute_full_step_hash(run)

    assert new_hash is None
    assert new_inp_hashes == {}
    assert all_out_hashes == {}
    assert run.success is False
    assert "cancelled" in run.outcome.stderr
    # _compute_full_step_hash must not finalize the step or report anything itself.
    async with wfs.db:
        assert step.get_state() == state_before
    assert reporter.calls == []


@pytest.mark.parametrize(
    ("stderr_before", "separator"),
    [("warning\n", "\n"), ("", "")],
)
async def test_compute_full_step_hash_cancelled_keeps_command_outcome(
    wfs: Workflow, monkeypatch, stderr_before: str, separator: str
):
    """A cancellation after the command ran must not discard what the command produced.

    `_compute_full_step_hash` is the only `_run_work_thread` call site that runs after
    `_run_command` (see `execute_job`), so `run.outcome` already holds the child's real
    return code, output and resource usage. The cancellation note is appended to its
    stderr instead of replacing the whole outcome, which would otherwise report and
    persist an empty stdout and a fabricated `returncode=1` in `step_outcome`.
    The separating newline is only added when there is stderr to separate it from.
    """
    async with wfs.db:
        wfs.define_step(wfs.root, "echo hi")
        step = wfs.find(Step, "echo hi")

    monkeypatch.setattr(ThreadWorker, "run_in_thread", _raise_hash_cancelled)
    executor = _make_executor(reporter=_FakeReporter(), db=wfs.db)
    run = Run(step, job_i=1)
    usage = ResourceUsage(utime=1.0, stime=0.5, wtime=2.0)
    run.outcome = ChildOutcome(0, "hi\n", stderr_before, usage)

    new_hash, new_inp_hashes, all_out_hashes = await executor._compute_full_step_hash(run)

    assert new_hash is None
    assert new_inp_hashes == {}
    assert all_out_hashes == {}
    assert run.success is False
    # The command's own outcome survives, only stderr gains the cancellation note.
    assert run.outcome.returncode == 0
    assert run.outcome.stdout == "hi\n"
    assert run.outcome.usage == usage
    assert run.outcome.stderr == (
        stderr_before + separator + "Hash computation was cancelled because the build is shutting "
        "down."
    )


async def test_try_skip_job_bails_out_when_out_hash_cancelled(wfs: Workflow, monkeypatch):
    """End-to-end check that `try_skip_job` does not use a `None` step hash from a cancelled
    `_compute_out_step_hash` call, mirroring the existing check after `_new_run`."""
    async with wfs.db:
        wfs.define_step(wfs.root, "echo hi")
        step = wfs.find(Step, "echo hi")

    orig_run_in_thread = ThreadWorker.run_in_thread

    async def _raise_for_out_hash(self):
        # Let the input-hash computation inside `_new_run` succeed normally, and only
        # cancel the output-hash computation done by `_compute_out_step_hash`.
        if self.work.func is compute_inp_hashes:
            return await orig_run_in_thread(self)
        raise HashCancelledError("/some/output")

    monkeypatch.setattr(ThreadWorker, "run_in_thread", _raise_for_out_hash)
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(
        draining=False, record_run_stopped=lambda step_i, *, succeeded: None
    )
    executor = _make_executor(reporter=reporter, scheduler=scheduler, db=wfs.db)
    step_hash = StepHash.from_inp(step.label, {}, {}, explained=False)

    # try_skip_job must not raise, even though _compute_out_step_hash is cancelled.
    await executor.try_skip_job(1, step, [], [], step_hash)

    async with wfs.db:
        assert step.get_state() == StepState.FAILED
    assert reporter.calls[-1][0] == "FAIL"


#
# Executor.run_hash_job
#


async def test_run_hash_job_resolves_future_without_touching_workflow(wfs: Workflow, tmpdir):
    """The job only computes a hash and resolves its future.

    Applying the result is the awaiter's job, so the file is left UNCONFIRMED here.
    """
    with contextlib.chdir(tmpdir):
        async with wfs.db:
            wfs.declare_static_files(wfs.root, ["foo.txt"])
        with open("foo.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("hello")
        real_hash = FileHash.unknown().refreshed("foo.txt")

        executor = _make_executor(reporter=_FakeReporter(), workflow=wfs, db=wfs.db)
        hash_job = HashJob("foo.txt", FileHash.unknown(), -1)

        await executor.run_hash_job(hash_job)

        assert hash_job.future.result() == real_hash
        async with wfs.db:
            assert wfs.find(File, "foo.txt").get_state() == FileState.UNCONFIRMED


async def test_run_hash_job_brackets_progress_bar(wfs: Workflow, tmpdir):
    """Hash jobs are user-visible progress items, using the `H` letter and
    `HashJob.job_i`/`.path` in place of `Step.i`/`.label`. The bracket lives in
    `run_hash_job` because hash jobs are started from three different places."""
    with contextlib.chdir(tmpdir):
        with open("foo.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("hello")
        async with wfs.db:
            wfs.declare_static_files(wfs.root, ["foo.txt"])
        reporter = _FakeReporter()
        executor = _make_executor(reporter=reporter, workflow=wfs, db=wfs.db)
        hash_job = HashJob("foo.txt", FileHash.unknown(), -1)

        await executor.run_hash_job(hash_job)

    assert reporter.jobs == [("start", -1, "H", "foo.txt"), ("stop", -1)]


async def test_run_hash_job_stops_progress_bar_when_it_raises(monkeypatch):
    """Even an error that `run_hash_job` does not handle must not leave a dangling
    `job_started` in the progress bar."""

    async def _boom(self, hash_job):
        raise ValueError("boom")

    monkeypatch.setattr(Executor, "_run_hash_job", _boom)
    reporter = _FakeReporter()
    executor = _make_executor(reporter=reporter)
    hash_job = HashJob("foo.txt", FileHash.unknown(), -2)

    with pytest.raises(ValueError, match="boom"):
        await executor.run_hash_job(hash_job)

    assert reporter.jobs == [("start", -2, "H", "foo.txt"), ("stop", -2)]


async def test_run_hash_job_cancelled_cancels_future_without_raising(monkeypatch):
    def _raise_cancelled(old_hash, path, cancel_event=None):
        raise HashCancelledError(path)

    monkeypatch.setattr(FileHash, "refreshed", _raise_cancelled)
    executor = _make_executor(reporter=_FakeReporter())
    hash_job = HashJob("foo.txt", FileHash.unknown(), -1)

    await executor.run_hash_job(hash_job)  # must not raise

    assert hash_job.future.cancelled()


async def test_run_hash_job_abandoned_cancels_future_without_draining(monkeypatch):
    """An abandoned hash says nothing about the file, unlike one that failed."""
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler)
    hash_job = HashJob("foo.txt", FileHash.unknown(), -1)
    with StuckWork() as work:
        monkeypatch.setattr(FileHash, "refreshed", work)
        task = asyncio.create_task(executor.run_hash_job(hash_job))
        await work.wait_started()
        executor.interrupt(StopLevel.KILL)
        await asyncio.wait_for(task, 5)  # must not raise

    assert hash_job.future.cancelled()
    assert scheduler.draining is False
    tag, label, _pages = reporter.calls[-1]
    assert tag == "ERROR"
    assert label.startswith("Hash abandoned for foo.txt")
    assert -1 not in executor.running


async def test_run_hash_job_skipped_after_kill(monkeypatch):
    calls = []
    monkeypatch.setattr(FileHash, "refreshed", lambda *args: calls.append(args))
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler)
    executor.interrupt(StopLevel.KILL)
    hash_job = HashJob("foo.txt", FileHash.unknown(), -1)

    await executor.run_hash_job(hash_job)  # must not raise

    assert calls == []
    assert hash_job.future.cancelled()
    assert scheduler.draining is False
    tag, label, _pages = reporter.calls[-1]
    assert tag == "ERROR"
    assert label.startswith("Hash skipped for foo.txt")


async def test_run_hash_job_exception_resolves_future_without_raising(wfs: Workflow, monkeypatch):
    """A stat error (e.g. a permission problem) must resolve the future with the exception,
    not propagate: an exception escaping a builder task crashes job_loop via
    handle_done_tasks. It must also drain the scheduler: a fire-and-forget submitter
    (static/step) never awaits this future, so draining's existing
    "stop dispatching new steps" + report_unbuilt warning is what actually surfaces the
    failure to the user instead of it being silently lost."""

    def _raise_permission_error(old_hash, path, cancel_event=None):
        raise PermissionError("denied")

    async with wfs.db:
        wfs.define_step(wfs.root, "cat foo.txt", inp_paths=["foo.txt"])
        wfs.declare_static_files(wfs.root, ["foo.txt"])

    monkeypatch.setattr(FileHash, "refreshed", _raise_permission_error)
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler, workflow=wfs, db=wfs.db)
    hash_job = HashJob("foo.txt", FileHash.unknown(), -1)

    await executor.run_hash_job(hash_job)  # must not raise

    assert isinstance(hash_job.future.exception(), PermissionError)
    tag, _label, pages = reporter.calls[-1]
    assert tag == "ERROR"
    # The error names the steps involved with the file, so the user can find the plan.py call.
    assert pages[0][0] == "Provenance of foo.txt"
    assert "step:cat foo.txt" in pages[0][1]
    assert scheduler.draining is True


async def test_run_hash_job_exception_without_file_node_reports_no_provenance(
    wfs: Workflow, monkeypatch
):
    """A file that vanished from the workflow while its hash ran still reports the error."""

    def _raise_permission_error(old_hash, path, cancel_event=None):
        raise PermissionError("denied")

    monkeypatch.setattr(FileHash, "refreshed", _raise_permission_error)
    reporter = _FakeReporter()
    scheduler = SimpleNamespace(draining=False)
    executor = _make_executor(reporter=reporter, scheduler=scheduler, workflow=wfs, db=wfs.db)
    hash_job = HashJob("gone.txt", FileHash.unknown(), -1)

    await executor.run_hash_job(hash_job)  # must not raise

    # Retrieve the exception, like `HashQueue._job_done` does in production:
    # otherwise asyncio warns "Future exception was never retrieved" once this
    # test-only future (never routed through `HashQueue`) is garbage collected.
    assert isinstance(hash_job.future.exception(), PermissionError)
    tag, _label, pages = reporter.calls[-1]
    assert tag == "ERROR"
    assert pages == []
