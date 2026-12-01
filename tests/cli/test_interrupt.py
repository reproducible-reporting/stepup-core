# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""End-to-end tests for aborting a build with a terminal signal.

These run `stepup build` as a real child process, because the behavior under test is about
process groups, signal delivery and exit codes, none of which survive being mocked out.
Ctrl-C is exercised on a pseudo terminal: writing the interrupt character to the pty makes
the line discipline generate a `SIGINT` for the whole foreground process group,
exactly as a key press does.
"""

import contextlib
import os
import re
import signal
import stat
import subprocess
import sys
import time

import pytest

from stepup.core.enums import ReturnCode
from stepup.core.path import Path
from stepup.core.platform.oscompat import raw_terminal_available

if raw_terminal_available():
    import pty
    import termios

PLAN = """#!/usr/bin/env python3
from stepup.core.api import step

step({command!r}, out=["never.txt"], shell={shell!r})
"""

LEAF = "sleep 300"
"""The long-running process each scenario waits for and expects to be stopped."""

TIMEOUT = 60.0
"""Hard cap for a single interrupt scenario, well above all shutdown grace periods."""

pytestmark = [pytest.mark.timeout(3 * TIMEOUT), pytest.mark.requires_termios]
"""The pseudo terminal that every scenario runs on, and the budget for a whole scenario.

A scenario polices its own deadlines with `TIMEOUT`.
Setup, call and teardown share the budget,
and it must stay above their combined worst case,
so that a scenario that runs out of time fails on its own assertion,
which says which process was in which state,
rather than on the much less informative timeout of the test suite.
"""

INTERRUPT_CHAR = b"\x03"
"""Ctrl-C, which the terminal line discipline turns into a SIGINT for the foreground group."""

BOOTSTRAP = (
    "import fcntl, os, sys, termios;"
    # Claim the pty (already this process's stdin) as the controlling terminal, then become
    # StepUp. Doing this in a throwaway process that immediately execs, rather than in a
    # `preexec_fn`, keeps arbitrary Python out of the fork of a multi-threaded pytest worker.
    "fcntl.ioctl(0, termios.TIOCSCTTY, 0);"
    "os.execv(sys.executable, [sys.executable, '-m', 'stepup.core', 'build', '--no-progress'])"
)
"""Child-side bootstrap that turns the pty into a controlling terminal and execs StepUp."""


def find_descendants(pid: int) -> dict[int, str]:
    """Return the `pid: command` mapping of all descendant processes of `pid`.

    Descendants rather than children, because a step that is a shell pipeline keeps the
    shell as a wrapper around the process that does the actual work.
    """
    # An empty header suppresses the header line, also with the `ps` of macOS,
    # which has no `--no-headers`.
    # The columns are separate options, because a header extends to the end of its option.
    result = subprocess.run(
        ["ps", "-e", "-o", "pid=", "-o", "ppid=", "-o", "args="],
        capture_output=True,
        text=True,
        check=True,
    )
    commands = {}
    children = {}
    for line in result.stdout.splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) == 3:
            commands[int(fields[0])] = fields[2]
            children.setdefault(int(fields[1]), []).append(int(fields[0]))
    descendants = {}
    todo = list(children.get(pid, []))
    while todo:
        current = todo.pop()
        descendants[current] = commands[current]
        todo.extend(children.get(current, []))
    return descendants


def is_alive(pid: int) -> bool:
    """Whether a process still exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_gone(pid: int, timeout: float) -> bool:
    """Wait until a process is gone, returning `False` on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and is_alive(pid):
        time.sleep(0.1)
    return not is_alive(pid)


def spawn_on_pty(path_tmp: Path) -> tuple[subprocess.Popen, int]:
    """Start `stepup build` as the foreground process group of its own pseudo terminal.

    Returns
    -------
    process
        The terminal user interface subprocess.
    master
        The pty master file descriptor, to write the interrupt character to.
    """
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", BOOTSTRAP],
        cwd=path_tmp,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        # Make the child a session leader, so it can claim the pty as its controlling
        # terminal and terminal signals are delivered to it (and not to pytest).
        start_new_session=True,
    )
    os.close(slave)
    # Reads must never block: `drain` is called from polling loops that have to keep going
    # even when StepUp has nothing to say.
    os.set_blocking(master, False)
    return process, master


def drain(master: int) -> bytes:
    """Read whatever the pty has buffered, so the child never blocks on a full buffer.

    Returns
    -------
    output
        The bytes read, for the tests that assert on what StepUp wrote to the terminal.
    """
    chunks = []
    with contextlib.suppress(BlockingIOError, OSError):
        while True:
            chunk = os.read(master, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


def wait_for_director(path_tmp: Path, master: int) -> int:
    """Wait until the director logged its pid, and return it."""
    path_log = path_tmp / ".stepup" / "director.log"
    deadline = time.monotonic() + TIMEOUT / 2
    while time.monotonic() < deadline:
        drain(master)
        if path_log.is_file():
            match = re.search(r"^PID (\d+)$", path_log.read_text(encoding="utf-8"), re.MULTILINE)
            if match is not None:
                return int(match.group(1))
        time.sleep(0.1)
    raise AssertionError("The director did not start in time.")


def wait_for_leaf(director_pid: int, master: int) -> int:
    """Wait until the long-running process of the step runs, and return its pid.

    It is located among the descendants of this director, so that a concurrently
    running test cannot be mistaken for it.
    """
    deadline = time.monotonic() + TIMEOUT / 2
    while time.monotonic() < deadline:
        drain(master)
        for pid, command in find_descendants(director_pid).items():
            if command == LEAF:
                return pid
        time.sleep(0.1)
    raise AssertionError(f"The {LEAF!r} process did not start in time.")


def wait_exit(process: subprocess.Popen, master: int, timeout: float) -> int:
    """Wait for the terminal user interface to exit on its own and return its exit code."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        drain(master)
        returncode = process.poll()
        if returncode is not None:
            if returncode < 0:
                signal_name = signal.Signals(-returncode).name
                raise AssertionError(f"stepup was killed by {signal_name} instead of exiting.")
            return returncode
        time.sleep(0.05)
    raise AssertionError(f"stepup did not exit within {timeout} s after the signal.")


@pytest.fixture
def stepup_on_pty(request: pytest.FixtureRequest, path_tmp: Path):
    """Run `stepup build` with one long-running step, and clean up whatever survives it.

    The `(command, shell)` pair of the step can be overridden with indirect parametrization,
    as long as the command still runs `LEAF` somewhere.
    """
    command, shell = getattr(request, "param", (LEAF, False))
    path_plan = path_tmp / "plan.py"
    path_plan.write_text(PLAN.format(command=command, shell=shell), encoding="utf-8")
    path_plan.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    process, master = spawn_on_pty(path_tmp)
    leaf_pid = None
    try:
        director_pid = wait_for_director(path_tmp, master)
        leaf_pid = wait_for_leaf(director_pid, master)
        yield process, master, leaf_pid
    finally:
        for pid in filter(None, [leaf_pid, process.pid]):
            if is_alive(pid):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        process.wait()
        os.close(master)


def test_ctrl_c_aborts_the_build(stepup_on_pty) -> None:
    """A single Ctrl-C stops the running step, and StepUp exits on its own."""
    process, master, leaf_pid = stepup_on_pty
    os.write(master, INTERRUPT_CHAR)
    returncode = wait_exit(process, master, TIMEOUT)
    assert returncode & ReturnCode.INTERRUPTED.value, (
        f"An aborted build must set the INTERRUPTED bit, got returncode {returncode}."
    )
    assert wait_gone(leaf_pid, TIMEOUT / 2), "The running step outlived the build."


def test_ctrl_c_lets_the_director_finish_its_shutdown(stepup_on_pty, path_tmp: Path) -> None:
    """The terminal user interface waits for the director instead of cutting it short."""
    process, master, _ = stepup_on_pty
    os.write(master, INTERRUPT_CHAR)
    wait_exit(process, master, TIMEOUT)
    assert "Traceback" not in (path_tmp / ".stepup" / "director.log").read_text(encoding="utf-8")
    # 'See you!' is the last thing the director reports, after writing its logs.
    assert "See you!" in (path_tmp / ".stepup" / "success.log").read_text(encoding="utf-8")


def test_sigterm_leaves_no_orphans(stepup_on_pty) -> None:
    """SIGTERM reaches only the TUI, so it must be propagated to the director and its steps."""
    process, master, leaf_pid = stepup_on_pty
    process.send_signal(signal.SIGTERM)
    returncode = wait_exit(process, master, TIMEOUT)
    assert returncode & ReturnCode.INTERRUPTED.value
    assert wait_gone(leaf_pid, TIMEOUT / 2), "The running step was orphaned instead of stopped."


@pytest.mark.parametrize("stepup_on_pty", [(f"{LEAF} | cat", True)], indirect=True)
def test_ctrl_c_stops_work_behind_a_shell_wrapper(stepup_on_pty) -> None:
    """A pipeline keeps the shell as a wrapper, so signalling that one process is not enough.

    Steps run in their own session, which is what lets the director signal the whole
    process group and reach the process doing the actual work.
    """
    process, master, leaf_pid = stepup_on_pty
    os.write(master, INTERRUPT_CHAR)
    wait_exit(process, master, TIMEOUT)
    assert wait_gone(leaf_pid, TIMEOUT / 2), "The process behind the shell wrapper kept running."


#
# Ctrl-Z, which needs job control on top of a pseudo terminal
#


SUSPEND_CHAR = b"\x1a"
"""Ctrl-Z, which the terminal line discipline turns into a SIGTSTP for the foreground group."""

STATES_STOPPED = "T"
"""The process state of a suspended process."""

STATES_RUNNING = "RSDUI"
"""The process states of a process that is not suspended.

Uninterruptible sleep (`D`, or `U` on macOS) counts as running here,
because a process waiting for a system call to return is not stopped.
It is a state a loaded machine makes easy to catch,
and rejecting it would turn a busy disk into a test failure.
macOS also reports a process that has been sleeping for more than 20 seconds as idle (`I`).
"""

JOB_CONTROL_BOOTSTRAP = """
import fcntl, os, sys, termios

# Claim the pty (this process's stdin) as the controlling terminal, then act as the shell
# would: run StepUp in a process group of its own and hand it the terminal.
# Without this stand-in for a shell, StepUp's process group would be orphaned, because its
# parent lives in another session, and the kernel discards SIGTSTP for an orphaned group.
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
pid = os.fork()
if pid == 0:
    os.setpgid(0, 0)
    os.execv(sys.executable, [sys.executable, "-m", "stepup.core", "build"])
try:
    # Also set here, so the handover below can never run before the group exists.
    # The kernel refuses this once the child has exec'd, which is not a problem:
    # the child put itself in the group before it got that far.
    os.setpgid(pid, pid)
except PermissionError:
    pass
os.tcsetpgrp(0, pid)
_, status = os.waitpid(pid, 0)
sys.exit(os.waitstatus_to_exitcode(status))
"""
"""Child-side stand-in for an interactive shell, which starts StepUp as a job."""


def proc_state(pid: int) -> str:
    """Return the single-letter process state of `pid`, e.g. `S` (sleeping) or `T` (stopped)."""
    # `ps` works on macOS, unlike `/proc`.
    # The state may be followed by modifiers, e.g. `Ss+` on macOS.
    result = subprocess.run(
        ["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()[0]


def is_raw(master: int) -> bool:
    """Whether the terminal is set up for single keystrokes, with echo and line buffer off."""
    return not termios.tcgetattr(master)[3] & (termios.ICANON | termios.ECHO)


def wait_raw(master: int, timeout: float) -> None:
    """Wait until StepUp has taken the terminal over for single keystrokes.

    Raises
    ------
    AssertionError
        When the terminal is still canonical when the timeout expires.
    """
    deadline = time.monotonic() + timeout
    while not is_raw(master):
        drain(master)
        if time.monotonic() > deadline:
            raise AssertionError("StepUp did not take the terminal over for single keystrokes.")
        time.sleep(0.05)


def wait_for_terminal(process: subprocess.Popen, master: int, pgid: int) -> None:
    """Wait until StepUp owns the terminal, as the foreground process group and in raw mode.

    Neither follows from the step having started, and a scenario needs both before it may
    write the suspend character:
    the line discipline generates a terminal signal for the foreground process group only,
    and the terminal user interface enters raw mode on a schedule of its own.
    Without this condition, a scenario that ran too early failed much later
    and much less clearly, as a suspension that simply never happened.
    """
    deadline = time.monotonic() + TIMEOUT / 2
    while time.monotonic() < deadline:
        drain(master)
        # A pty whose session leader is gone has no foreground process group to report.
        with contextlib.suppress(OSError):
            if os.tcgetpgrp(master) == pgid and is_raw(master):
                return
        if process.poll() is not None:
            raise AssertionError(
                f"The shell stand-in exited with code {process.returncode} "
                "instead of running StepUp as a job."
            )
        time.sleep(0.05)
    raise AssertionError("StepUp did not take ownership of the terminal in time.")


def wait_states(pids: list[int], states: str, master: int, timeout: float) -> bytes:
    """Wait until every pid is in one of the given states, and return the pty output seen.

    Raises
    ------
    AssertionError
        When a process is still in another state when the timeout expires.
    """
    output = b""
    deadline = time.monotonic() + timeout
    while True:
        output += drain(master)
        actual = {pid: proc_state(pid) for pid in pids}
        if all(state in states for state in actual.values()):
            return output
        if time.monotonic() > deadline:
            raise AssertionError(f"Expected states in {states!r}, got {actual}.")
        time.sleep(0.05)


@pytest.fixture
def stepup_job_on_pty(path_tmp: Path):
    """Run `stepup build` as the job of a shell stand-in, so that Ctrl-Z is delivered.

    Yields
    ------
    process, master, pids
        The shell stand-in, the pty primary fd, and the pids of the terminal user
        interface, the director and the long-running step, in that order.
    """
    path_plan = path_tmp / "plan.py"
    path_plan.write_text(PLAN.format(command=LEAF, shell=False), encoding="utf-8")
    path_plan.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", JOB_CONTROL_BOOTSTRAP],
        cwd=path_tmp,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        # A live progress display is part of what a suspension has to clean up.
        env={**os.environ, "TERM": "xterm-256color"},
        start_new_session=True,
    )
    os.close(slave)
    os.set_blocking(master, False)
    pids = []
    try:
        director_pid = wait_for_director(path_tmp, master)
        leaf_pid = wait_for_leaf(director_pid, master)
        # The terminal user interface leads the process group its own children inherit.
        pids = [os.getpgid(director_pid), director_pid, leaf_pid]
        wait_for_terminal(process, master, pids[0])
        yield process, master, pids
    finally:
        for pid in [*pids, process.pid]:
            # SIGKILL also reaches a process left stopped by a failed test.
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        # On macOS, a process that closes its controlling terminal while exiting
        # waits until the output it left behind has been read.
        while process.poll() is None:
            drain(master)
            time.sleep(0.01)
        os.close(master)


@pytest.mark.requires_suspend
def test_ctrl_z_suspends_running_steps(stepup_job_on_pty) -> None:
    """Ctrl-Z stops the steps too, which the terminal cannot do: they run in their own session."""
    _, master, pids = stepup_job_on_pty
    leaf_pid = pids[-1]
    os.write(master, SUSPEND_CHAR)
    wait_states(pids, STATES_STOPPED, master, TIMEOUT / 2)
    # Nothing may wake up on its own while the build is suspended.
    time.sleep(1.0)
    assert proc_state(leaf_pid) == "T"

    os.killpg(pids[0], signal.SIGCONT)  # what `fg` does
    wait_states(pids, STATES_RUNNING, master, TIMEOUT / 2)


@pytest.mark.requires_suspend
def test_ctrl_z_restores_the_terminal(stepup_job_on_pty) -> None:
    """The shell gets a canonical terminal back, and StepUp takes raw mode over again.

    The primary and secondary side of a pty share one line discipline,
    so the test can read the attributes StepUp set from its own end.
    """
    _, master, pids = stepup_job_on_pty
    assert is_raw(master)

    os.write(master, SUSPEND_CHAR)
    # The suspend handler hands the terminal back before it stops this process,
    # so a stopped terminal user interface has already got there.
    wait_states(pids, STATES_STOPPED, master, TIMEOUT / 2)
    suspended = termios.tcgetattr(master)[3]
    assert suspended & termios.ICANON
    assert suspended & termios.ECHO

    os.killpg(pids[0], signal.SIGCONT)
    wait_states(pids, STATES_RUNNING, master, TIMEOUT / 2)
    # The keyboard interface is dead without this, with every key echoed and then swallowed
    # by the line buffer of the terminal.
    # Raw mode is taken back only after the process is continued,
    # so a process that runs again may not have got there yet.
    wait_raw(master, TIMEOUT / 2)


@pytest.mark.requires_suspend
def test_ctrl_z_shows_the_cursor(stepup_job_on_pty) -> None:
    """The live display hides the cursor, so it must be stopped before the shell prompt returns."""
    _, master, pids = stepup_job_on_pty
    drain(master)
    os.write(master, SUSPEND_CHAR)
    output = wait_states(pids, STATES_STOPPED, master, TIMEOUT / 2)
    output += drain(master)
    assert b"\x1b[?25h" in output, "The cursor was left invisible while suspended."


@pytest.mark.requires_suspend
def test_ctrl_z_then_ctrl_c_still_aborts(stepup_job_on_pty) -> None:
    """A suspension is not an interruption: the build must survive it and still abort later."""
    process, master, pids = stepup_job_on_pty
    os.write(master, SUSPEND_CHAR)
    wait_states(pids, STATES_STOPPED, master, TIMEOUT / 2)
    os.killpg(pids[0], signal.SIGCONT)
    wait_states(pids, STATES_RUNNING, master, TIMEOUT / 2)

    os.write(master, INTERRUPT_CHAR)
    returncode = wait_exit(process, master, TIMEOUT)
    assert returncode & ReturnCode.INTERRUPTED.value
    assert wait_gone(pids[-1], TIMEOUT / 2), "The running step outlived the build."
