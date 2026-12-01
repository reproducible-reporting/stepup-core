# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Utilities for testing with pytest."""

import argparse
import ast
import asyncio
import difflib
import fnmatch
import functools
import importlib.metadata
import importlib.resources
import importlib.util
import inspect
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import types
import typing
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any, TextIO

import attrs
import pytest

from .api import CommandArg
from .cli.director_log import scan_director_log
from .cli.env_vars_loader import core_env_vars
from .constants import DIRECTOR_LOG, STEPUP_DIR
from .converters import boolean
from .env_vars import EnvVarRegistry
from .path import Path
from .platform.oscompat import (
    af_unix_available,
    fifo_available,
    file_modes_available,
    forkserver_available,
    raw_terminal_available,
    suspend_available,
    symlinks_available,
    usr_bin_env_available,
    windows_console_available,
)
from .platform.popen import popen_args
from .platform.stdio import write_utf8_unless_terminal
from .watch.select import select_watcher_backend

if sys.platform == "win32":
    from .platform.winapi import JobObject

__all__ = (
    "CAPABILITY_MARKERS",
    "EXAMPLE_RC",
    "EXAMPLE_TIMEOUT",
    "EXAMPLE_TIMEOUT_MARK",
    "GRAPH_OUTPUT",
    "HEAVY_MARKER",
    "OUTPUT_RULES",
    "REPORTER_OUTPUT",
    "ConventionTests",
    "EnvVarTests",
    "OutputRule",
    "RunCall",
    "mask_reporter_output",
    "normalize_reporter_output",
    "overwrite_expected_requested",
    "parse_command",
    "record_run",
    "remove_digests",
    "remove_hashes",
    "run_example",
    "run_plan",
    "run_stepup_config",
)


def _forkserver_enabled() -> bool:
    """Whether the forkserver is available and not switched off for this test run."""
    return forkserver_available() and os.environ.get("STEPUP_BUILD_FORKSERVER") != "0"


CAPABILITY_MARKERS: dict[str, tuple[Callable[[], bool], str]] = {
    "requires_af_unix": (af_unix_available, "requires Unix domain sockets (socket.AF_UNIX)"),
    "requires_fifo": (fifo_available, "requires FIFOs in the file system (os.mkfifo)"),
    "requires_file_modes": (file_modes_available, "requires permission bits of files (chmod)"),
    "requires_forkserver": (
        _forkserver_enabled,
        "requires the forkserver (available on this platform and STEPUP_BUILD_FORKSERVER != 0)",
    ),
    "requires_termios": (raw_terminal_available, "requires POSIX terminal control (termios)"),
    "requires_suspend": (suspend_available, "requires the job-control signals of Ctrl-Z"),
    "requires_symlinks": (symlinks_available, "requires the right to create symbolic links"),
    "requires_usr_bin_env": (usr_bin_env_available, "requires the file /usr/bin/env"),
    "requires_windows_console": (windows_console_available, "requires a Windows console"),
}
"""Markers that skip a test when a capability is missing.

Each marker is mapped to the predicate that tests for the capability
and to the reason given for a skipped test.
"""

HEAVY_MARKER = "requires CPU or memory resources not available in GitHub Actions"
"""The description of the `heavy` marker.

The marker does not deselect a test by itself.
A test suite that has heavy tests adds `-m 'not heavy'` to the `addopts` of pytest.
"""


EXAMPLE_RC = Path(importlib.resources.files("stepup.core") / "example.rc")
"""The shell boilerplate that every `main.sh` of an integration example sources.

`run_example()` puts a copy of it at `../example.rc` relative to `main.sh`.
It defines the shell constants `RETURN_CODE_*`, one for each flag of `ReturnCode`,
and installs a trap on `EXIT` that stops what `main.sh` leaves running in the background.
An example that needs a teardown of its own redefines the shell function `cleanup`,
which the trap calls last.
"""

EXAMPLE_RC_COPY = "tests/examples/example.rc"
"""The copy of `EXAMPLE_RC` that the plugin writes, relative to the rootdir of pytest."""


def install_example_rc(rootdir: Path):
    """Write a copy of `EXAMPLE_RC` into a source tree that has integration examples.

    The copy lets a developer run `bash main.sh` by hand in an example directory.
    Nothing is written when `rootdir` has no `tests/examples/` directory,
    or when the copy is already up to date.

    Parameters
    ----------
    rootdir
        The root directory of the source tree.
    """
    path_copy = rootdir / EXAMPLE_RC_COPY
    if not path_copy.parent.is_dir():
        return
    text = (
        "# Written by the pytest plugin `stepup.core.pytest`, from the file `EXAMPLE_RC`.\n"
        "# Do not edit or commit this copy, because the next run of pytest overwrites it.\n"
        + EXAMPLE_RC.read_text(encoding="utf-8")
    )
    if path_copy.is_file() and path_copy.read_text(encoding="utf-8") == text:
        return
    # A temporary file and `os.replace` keep a concurrent reader from seeing half a file.
    path_tmp = path_copy.parent / f".{path_copy.name}.{os.getpid()}.tmp"
    with open(path_tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(path_tmp, path_copy)


def pytest_configure(config: pytest.Config):
    """Configure pytest for the tests of a StepUp package.

    This hook only runs when `conftest.py` loads this module as a plugin,
    see `ConventionTests`.
    It registers the markers of this plugin, makes pytest write its report in UTF-8,
    and calls `install_example_rc()` for the rootdir of pytest.
    The latter happens only in the controller process of `pytest-xdist`, not in its workers.

    The report is written in UTF-8 when it does not go to a terminal.
    `run_example` prints the output of StepUp, with characters such as `│`,
    which the locale encoding cannot represent on Windows with Python 3.14 and older.
    pytest writes a section of its report that it cannot encode with `unicode_escape`,
    which puts the whole section on a single line.
    The `stepup` command avoids the locale encoding in the same way.
    """
    for name, (_, reason) in CAPABILITY_MARKERS.items():
        config.addinivalue_line("markers", f"{name}: the test {reason} and is skipped without it")
    config.addinivalue_line("markers", f"heavy: {HEAVY_MARKER}")
    write_utf8_unless_terminal()
    if not hasattr(config, "workerinput"):
        install_example_rc(Path(config.rootpath))


def pytest_collection_modifyitems(items: list[pytest.Item]):
    """Skip the tests that carry the marker of a capability that is missing."""
    for name, (available, reason) in CAPABILITY_MARKERS.items():
        if available():
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if item.get_closest_marker(name):
                item.add_marker(skip)


@pytest.fixture
def path_tmp(tmp_path: pathlib.Path) -> Path:
    """The temporary directory of the test, as a `Path` of StepUp Core.

    It is the same directory as the one of the fixture `tmp_path`,
    written with `/` as the only separator, also on Windows.
    """
    return Path(tmp_path)


def remove_hashes(graph: dict) -> dict:
    """Remove hashes from a JSON representation of the workflow."""
    for node in graph["nodes"]:
        node.pop("h", None)
    return graph


STDERR_BEGIN = "──────────────────────────────── Standard error ────────────────────────────────"
STDERR_END = "────────────────────────────────────────────────────────────────────────────────"

MAIN_LOG = "main.log"
"""The file in which the trace of `main.sh` is kept, printed with every failing example.

Examples run under `bash -x`, so this log names the command each example died on,
next to whatever that command wrote to stderr.
Without it, a failure that stops `main.sh` early is reported as a missing `current_*` file,
which says nothing about what went wrong.
"""

EXAMPLE_TIMEOUT = 30.0
"""Seconds to wait for an example to finish before failing the test."""

EXAMPLE_STOP_GRACE = 10.0
"""Seconds that the processes left behind by an example get to exit after a signal.

It exceeds the `INTERRUPT_GRACE` of the director,
because the director must stop its steps before it is killed itself:
they run in sessions of their own, out of reach of the signals sent to the example.
"""

EXAMPLE_TIMEOUT_MARK = pytest.mark.timeout(2 * EXAMPLE_TIMEOUT)
"""The timeout of pytest-timeout for a test that calls `run_example()`.

Assign it to `pytestmark` in a module of such tests.
The budget is twice `EXAMPLE_TIMEOUT`,
which covers the deadline of the example itself,
twice `EXAMPLE_STOP_GRACE` to stop what the example left running,
and the setup and teardown of the test.
It must stay above the deadline of the example,
so that a stalled example is reported with its own output instead of a bare timeout.
`run_example()` cannot set this timeout itself,
because pytest-timeout reads the marker before the test starts.
"""

EXAMPLE_POLL = 0.05
"""Seconds between two looks at a process that `asyncio` cannot wait for."""

CHANGE_LINE = re.compile(r"^ ?(?:UPDATED|DELETED) │ (.*)$")
"""A line of the reporter output about a file change observed in watch mode."""


TRACEBACK_FILE = re.compile(r'^( *File ")([^"\n]*)(?=")', re.MULTILINE)
"""The file name on a line of a Python traceback."""

TRACEBACK_SOURCE = re.compile(
    r'^((?P<indent>[ |]*)File "[^"\n]*", line [^\n]*\n(?P=indent)  [^\n]*\n)'
    r"(?:(?P=indent)  [^\n]*\n)+",
    re.MULTILINE,
)
"""A frame of a Python traceback that shows more than the first line of its source.

The first group holds the line with the file name and the first line of the source.
The lines that follow it are carets under the source,
or further lines of a statement that spans several lines.
"""

TRACEBACK_LINE_NUMBER = re.compile(r", line \d+, in ")
"""The line number on a line of a Python traceback that names a function."""

DIRECTOR_SOCKET_LINE = re.compile(r"^ *DIRECTOR │ Listening on .*\n", re.MULTILINE)
"""The line of the reporter output that names the socket of the director."""

DIRECTOR_USAGE_LINE = re.compile(r"^ *DIRECTOR │ Wall .*\n", re.MULTILINE)
"""The line of the reporter output with the resources used by the director and the steps."""

STDERR_PAGE = re.compile(re.escape(STDERR_BEGIN) + r".*?" + re.escape(STDERR_END), re.DOTALL)
"""The page of the reporter output with the standard error of a step."""

GRAPH_DIGEST_LINE = re.compile(r"^ *(?:inp_|out_)?digest = [ 0-9a-f]{71}\n", re.MULTILINE)
"""A line with the digest of a file or a step in the text format of the workflow graph."""

FILE_MODE = re.compile(r"(?<=[ (]mode )([-?a-z]{10}) ➜ ([-?a-z]{10})")
"""The change of a file mode in the reporter output, e.g. `mode ?--------- ➜ -rw-r--r--`."""

UNKNOWN_FILE_MODE = "?---------"
"""The mode in the reporter output of a file that does not exist."""

STEP_DIGEST = re.compile(r"(?<=\b(?:inp|out)_digest )([0-9a-f]{8})(?: ➜ ([0-9a-f]{8}))?")
"""A digest of a step hash in the reporter output, possibly with the one that replaces it."""


def mask_file_modes(text: str) -> str:
    """Hide the parts of the reporter output that follow from the permission bits of files.

    These are the file modes themselves and the digests of step hashes,
    which cover the modes of the inputs and outputs of a step.
    What remains is whether a mode or a digest is given, and whether it is a known one,
    which is the same on a platform without permission bits.
    """

    def mask_mode(mode: str) -> str:
        return mode if mode == UNKNOWN_FILE_MODE else mode[0] + "*" * 9

    def mask_modes(match: re.Match) -> str:
        return f"{mask_mode(match.group(1))} ➜ {mask_mode(match.group(2))}"

    def mask_digests(match: re.Match) -> str:
        return "*" * 8 if match.group(2) is None else f"{'*' * 8} ➜ {'*' * 8}"

    return STEP_DIGEST.sub(mask_digests, FILE_MODE.sub(mask_modes, text))


def slash_traceback_files(text: str) -> str:
    """Write the file names in Python tracebacks with `/` as the only separator.

    Python prints them with the separators of the platform.
    """
    return TRACEBACK_FILE.sub(
        lambda match: match.group(1) + match.group(2).replace("\\", "/"), text
    )


def sort_change_runs(text: str) -> str:
    """Sort each run of consecutive `UPDATED` and `DELETED` lines by path.

    The lines about the same path keep their order.
    """
    result = []
    run = []
    for line in [*text.split("\n"), None]:
        match = None if line is None else CHANGE_LINE.match(line)
        if match is not None:
            run.append((match.group(1), line))
            continue
        run.sort(key=lambda item: item[0])
        result.extend(run_line for _, run_line in run)
        run = []
        if line is not None:
            result.append(line)
    return "\n".join(result)


def normalize_reporter_output(text: str) -> str:
    """Rewrite the output of `stepup build` into a form that is the same in every run.

    This removes or replaces the parts that depend on the platform, the Python version,
    the run itself, or the exact source code of StepUp:

    - the separators in the file names of tracebacks, see `slash_traceback_files`,
    - all but the first line of the source of each frame in a traceback,
      because Python versions differ in the carets and the lines they add to it,
    - the line numbers in tracebacks,
    - the socket of the director, which is in a new temporary directory in every run,
    - the body of the standard error page, which depends on the OS and the Python version,
    - the resources used by the director and the steps.
    """
    text = slash_traceback_files(text)
    text = TRACEBACK_SOURCE.sub(r"\1", text)
    text = TRACEBACK_LINE_NUMBER.sub(", line ---, in ", text)
    text = DIRECTOR_SOCKET_LINE.sub("", text)
    text = STDERR_PAGE.sub(STDERR_BEGIN + "\n(stripped)\n" + STDERR_END, text)
    return DIRECTOR_USAGE_LINE.sub("", text)


def mask_reporter_output(text: str) -> str:
    """Hide the parts of the output of `stepup build` that may differ in this environment.

    When the file watcher is `watchfiles`,
    the order of consecutive `UPDATED` and `DELETED` lines is hidden,
    because the changes observed together are reported in sorted order,
    see `stepup.core.watch.watchfiles.WatchfilesBackend` and `sort_change_runs`.
    On a platform without permission bits of files,
    the file modes and the digests of step hashes are hidden, see `mask_file_modes`.
    """
    if select_watcher_backend() == "watchfiles":
        text = sort_change_runs(text)
    if not file_modes_available():
        text = mask_file_modes(text)
    return text


def remove_digests(text: str) -> str:
    """Remove the digests of files and steps from the text format of the workflow graph.

    They change with every change to the contents of a file,
    so an example tests the contents of its results explicitly instead.
    """
    return GRAPH_DIGEST_LINE.sub("", text)


def finalize_output(text: str, workdir: Path) -> str:
    """Bring a normalized output into the form of an expected file, whatever its contents.

    The directory of the example and the current directory are replaced by `${CASE}`
    and `${PWD}`, which keeps the paths of the machine out of the expected files.
    The directory of the example comes first, because it may be inside the current directory.
    Trailing whitespace is removed from every line and from the end of the text,
    so that the pre-commit hooks `trailing-whitespace` and `end-of-file-fixer`
    leave the expected files unchanged.

    Parameters
    ----------
    text
        The output, after the normalization of its `OutputRule`.
    workdir
        The directory in which the example ran.

    Returns
    -------
    finalized
        The output as it is stored in an expected file.
    """
    text = text.replace(workdir, "${CASE}").replace(Path.cwd(), "${PWD}")
    return re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE).rstrip()


def _unchanged(text: str) -> str:
    """Return the text as it is."""
    return text


@attrs.define(frozen=True)
class OutputRule:
    """How `run_example` treats the outputs of an example whose names match a pattern.

    A rule has two stages, which differ in what happens to the parts they hide.
    The `normalize` stage loses them,
    because its result is what `overwrite_expected` writes to the expected file.
    It is meant for what differs between runs, machines, platforms or Python versions,
    and for what would make the expected file change for no good reason.
    The `mask` stage only hides them while comparing,
    so that the expected file keeps them.
    It is meant for what may only differ in some environments,
    and is still worth comparing in the others.
    """

    pattern: str = attrs.field(validator=attrs.validators.instance_of(str))
    """The pattern for the part of the file name after `expected` or `current`.

    It is matched with `fnmatch.fnmatchcase`,
    e.g. `_stdout*.txt` matches `expected_stdout.txt` and `expected_stdout2.txt`.
    """

    normalize: Callable[[str], str] = attrs.field(
        default=_unchanged, kw_only=True, validator=attrs.validators.is_callable()
    )
    """Rewrite the current output into the form that is stored in the expected file.

    It receives the output as the example wrote it,
    and its result is finalized by `finalize_output`.
    """

    mask: Callable[[str], str] = attrs.field(
        default=_unchanged, kw_only=True, validator=attrs.validators.is_callable()
    )
    """Hide the parts that may legitimately differ in the present environment.

    It is applied to the finalized current output and to the expected output,
    only for their comparison.
    """


REPORTER_OUTPUT = OutputRule(
    "_stdout*.txt", normalize=normalize_reporter_output, mask=mask_reporter_output
)
"""The rule for the output of `stepup build`."""

GRAPH_OUTPUT = OutputRule("_graph*.txt", normalize=remove_digests)
"""The rule for the text format of the workflow graph, as written by `stepup graph`."""

OUTPUT_RULES = (REPORTER_OUTPUT, GRAPH_OUTPUT)
"""The rules that `run_example` applies by default."""


def overwrite_expected_requested() -> bool:
    """Tell whether the expected outputs of the tests are to be updated instead of checked.

    This is requested by setting `STEPUP_OVERWRITE_EXPECTED` to a true value, e.g. `1`.
    A test that compares an output to an expected file
    writes the output to that file instead when this returns `True`.

    Returns
    -------
    requested
        Whether `STEPUP_OVERWRITE_EXPECTED` is true.

    Raises
    ------
    ValueError
        When the value of `STEPUP_OVERWRITE_EXPECTED` is not a boolean.
    """
    return boolean(os.getenv("STEPUP_OVERWRITE_EXPECTED", "0"))


def select_output_rule(rules: Sequence[OutputRule], suffix: str) -> OutputRule:
    """Select the first rule whose pattern matches a suffix of an output file name.

    Parameters
    ----------
    rules
        The rules to select from, in order of precedence.
    suffix
        The part of the file name after `expected` or `current`.

    Returns
    -------
    rule
        The selected rule, or a rule that leaves the output unchanged when none matches.
    """
    for rule in rules:
        if fnmatch.fnmatchcase(suffix, rule.pattern):
            return rule
    return OutputRule("*")


async def run_example(
    srcdir: Path,
    tmpdir: Path,
    overwrite_expected: bool | None = None,
    *,
    rules: Sequence[OutputRule] = OUTPUT_RULES,
):
    """Run an example use case in a temporary directory and check the outputs.

    The script `main.sh` in the example is the entry point for the test case.
    It must have one or more lines of the form
    `stepup ... & # > current_stdout{something}.txt &`,
    where `sb`, the shortcut for `stepup build`, may be used instead of `stepup`.
    The ` & #` in such a line is removed before the example runs,
    so that the reporter output is captured for comparison with the expected output.
    `main.sh` sources the shell boilerplate of `EXAMPLE_RC` with `source ../example.rc`.

    The example runs with `STEPUP_BUILD_DURATION=0`, whatever the environment of the caller,
    because measured durations make the order of the steps depend on the machine.
    An example that needs them passes `--duration` to `stepup build`.

    `main.sh` runs apart from the test runner, without a terminal,
    and whatever it leaves running when it exits or runs out of time is stopped.
    On POSIX, it leads the process group of a session of its own,
    whose remaining members get `SIGTERM`,
    and `SIGKILL` if they are still there `EXAMPLE_STOP_GRACE` seconds later.
    On Windows, it runs with the bash of `stepup.core.platform.popen.find_shell`,
    in a hidden console and a Job Object of its own, which is terminated.

    All files in the srcdir starting with `expected` will be compared to corresponding files
    starting with `current` in the temporary directory after completion of the example.
    Each pair is treated by the first of the `rules` that matches the rest of the file name.
    Its `normalize` stage and `finalize_output` turn the current output
    into the form of an expected file,
    after which both are passed through its `mask` stage and compared.
    The default rules, `OUTPUT_RULES`, cover the output of `stepup build`
    and the text format of the workflow graph.

    Parameters
    ----------
    srcdir
        The source directory of the example.
    tmpdir
        The temporary directory where the example is executed.
    overwrite_expected
        Update the expected outputs in the source with the outputs from the tmpdir.
        Only the expected files that exist are updated.
        When `None`, they are updated when `STEPUP_OVERWRITE_EXPECTED` is set to a true value,
        see `overwrite_expected_requested()`.
    rules
        The rules for the outputs of the example, in order of precedence.
        An output that matches none of them is only finalized.
    """
    if overwrite_expected is None:
        overwrite_expected = overwrite_expected_requested()
    workdir = tmpdir / "example"
    shutil.copytree(srcdir, workdir)
    shutil.copy(EXAMPLE_RC, workdir.parent / "example.rc")

    # Rewrite the script to activate the commented-out redirection of the stepup output.
    # This is done in Python, because the `sed` of macOS does not support GNU extensions.
    path_main = workdir / "main.sh"
    text = path_main.read_text(encoding="utf-8")
    text = re.sub(r"^((?:stepup|sb).*?) & #", r"\1", text, flags=re.MULTILINE)
    path_main.write_text(text, encoding="utf-8")
    env = os.environ | {
        "PYTHONUNBUFFERED": "yes",
        "COLUMNS": "80",
        "STEPUP_DEBUG": "1",
        "STEPUP_BUILD_DURATION": "0",
    }
    # `None` means the example was still running when it ran out of time.
    returncode = None
    try:
        returncode = await _run_main(workdir, env)

        pairs = []

        for path_exp in sorted(srcdir.glob("expected*.*")):
            suffix = path_exp.basename()[len("expected") :]
            path_cur = workdir / f"current{suffix}"
            if not path_cur.is_file():
                raise AssertionError(
                    f"{path_cur.basename()} was not created and main.sh exited with "
                    f"{returncode}. See the {MAIN_LOG} below for the command "
                    f"it died on."
                )
            with open(path_cur, encoding="utf-8") as fh:
                cur = fh.read()

            # Print the current output for debugging purposes,
            # because the normalization below loses information.
            print()
            print(f"########## {path_exp.basename()} ##########")
            print()
            print(cur.rstrip())

            rule = select_output_rule(rules, suffix)
            cur = finalize_output(rule.normalize(cur), workdir)
            if overwrite_expected:
                with open(path_exp, "w", encoding="utf-8", newline="\n") as fh:
                    # An empty output stays empty, as `end-of-file-fixer` would make it.
                    if cur != "":
                        print(cur, file=fh)
            else:
                with open(path_exp, encoding="utf-8") as fh:
                    exp = fh.read().rstrip()
                pairs.append((path_exp, rule, cur, exp))
    finally:
        for path_log in [workdir / MAIN_LOG, *sorted(workdir.glob(STEPUP_DIR / "*.log"))]:
            print()
            print(f"########## {path_log} ##########")
            print()
            with open(path_log, encoding="utf-8") as fh:
                print(fh.read().rstrip())
        print()
        print(f"########## main.sh return code: {returncode} ##########")

    # Check late for errors, to maximize the printed output.
    different = []
    for path_exp, rule, cur_finalized, exp_finalized in pairs:
        cur = rule.mask(cur_finalized)
        exp = rule.mask(exp_finalized)
        if cur != exp:
            different.append(path_exp)
            print()
            print(f"########## difference with {path_exp.basename()} ##########")
            print()
            diff = difflib.unified_diff(
                exp.split("\n"), cur.split("\n"), "expected", "current", lineterm=""
            )
            print("\n".join(diff))
    assert not different, f"Unexpected output, see the differences below: {different}"

    assert returncode == 0

    # `stepup build` scans its own log when it exits and fails the build over any finding,
    # because `STEPUP_DEBUG` is set above. This second scan is the safety net for the runs
    # that never got that far, e.g. because the example killed StepUp.
    # It only covers the last `stepup build` of the example: each one truncates the log.
    findings = scan_director_log(workdir / DIRECTOR_LOG)
    assert not findings, "Problems in director.log:\n" + "\n".join(findings)


async def _run_main(workdir: Path, env: dict[str, str]) -> int:
    """Run the `main.sh` of an example and stop everything it leaves running.

    The trace of `main.sh` goes to `MAIN_LOG` instead of the inherited streams,
    so that it survives a timeout and is printed as one block, whatever happens.
    What `main.sh` left running is stopped before this returns or raises,
    also when the caller is cancelled,
    which keeps it from writing to the files of the example afterwards,
    and from outliving the test.

    Parameters
    ----------
    workdir
        The directory of the example, in which `main.sh` runs.
    env
        The environment of `main.sh`.

    Returns
    -------
    returncode
        The return code of `main.sh`.

    Raises
    ------
    TimeoutError
        When `main.sh` is still running after `EXAMPLE_TIMEOUT` seconds.
    """
    with open(workdir / MAIN_LOG, "w", encoding="utf-8", newline="\n") as main_log:
        if sys.platform == "win32":
            return await _run_main_windows(workdir, env, main_log)
        return await _run_main_posix(workdir, env, main_log)


async def _run_main_posix(workdir: Path, env: dict[str, str], main_log: TextIO) -> int:
    """Implement `_run_main` with a session and a process group."""
    # No shell is put in between,
    # because a shell that forks instead of replacing itself would lead the process group,
    # and the cleanup trap of `example.rc` would then find nothing to stop.
    proc = await asyncio.create_subprocess_exec(
        "./main.sh",
        stdin=subprocess.DEVNULL,
        stdout=main_log,
        stderr=subprocess.STDOUT,
        cwd=workdir,
        env=env,
        start_new_session=True,
    )
    main_log.close()
    try:
        async with asyncio.timeout(EXAMPLE_TIMEOUT):
            return await proc.wait()
    finally:
        await _stop_process_group(proc.pid)
        await proc.wait()


async def _stop_process_group(pgid: int):
    """Stop the processes that are left in a process group, if any.

    They get `SIGTERM` first and `SIGKILL` when they are still there `EXAMPLE_STOP_GRACE`
    seconds later.
    This returns as soon as the group is empty,
    or when it still is not empty `EXAMPLE_STOP_GRACE` seconds after `SIGKILL`.
    That only happens when zombies in the group are not reaped by their parents,
    which no signal can change.
    On macOS, this returns as soon as only zombies are left in the group.

    Parameters
    ----------
    pgid
        The id of the process group, which outlives its leader as long as it has members.
    """
    loop = asyncio.get_running_loop()
    for sig in signal.SIGTERM, signal.SIGKILL:
        deadline = loop.time() + EXAMPLE_STOP_GRACE
        try:
            os.killpg(pgid, sig)
            # Signal 0 is not delivered: it only checks whether the group still has members.
            while loop.time() < deadline:
                await asyncio.sleep(0.1)
                os.killpg(pgid, 0)
        # macOS raises `PermissionError` for a group of zombies,
        # see `_signal_process_group` in `stepup.core.launch.worker`.
        except (ProcessLookupError, PermissionError):
            return


async def _run_main_windows(workdir: Path, env: dict[str, str], main_log: TextIO) -> int:
    """Implement `_run_main` with a console and a Job Object.

    Windows has no process groups that hold what a process starts,
    and no signal that asks a process to stop.
    The Job Object holds `main.sh` with everything below it,
    and terminating it ends them all at once, without notice.
    The console is one that only the example uses,
    so that the console control events of StepUp stay within the example,
    and so that the director has a console to send them through,
    also when the test runner has none.
    """
    env = env | {"PATH": f"{_write_python3_shim(workdir.parent / 'bin')};{env.get('PATH', '')}"}
    # Windows cannot run a script, and `asyncio` cannot start a command line,
    # which is what the bash of Git for Windows needs, see `stepup.core.platform.popen`.
    args = popen_args(["./main.sh"], shell=False, env=env, cwd=workdir)
    job = JobObject.create()
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=main_log,
            stderr=subprocess.STDOUT,
            cwd=workdir,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        main_log.close()
        try:
            job.assign(proc.pid)
            async with asyncio.timeout(EXAMPLE_TIMEOUT):
                while proc.poll() is None:
                    await asyncio.sleep(EXAMPLE_POLL)
            return proc.returncode
        finally:
            await _stop_job(job)
            # This only matters when `main.sh` could not be put in the job.
            proc.kill()
            proc.wait()
    finally:
        job.close()


def _write_python3_shim(bindir: Path) -> Path:
    """Write a shell script `python3` that runs the Python of the test runner.

    Windows has no `python3`: a virtual environment only has `python.exe`,
    and the `python3.exe` that Windows itself puts on `PATH` opens the Microsoft Store.
    StepUp runs a script with `python3` on its shebang line with its own Python,
    but a shell that is given such a script, by `main.sh` or by a step with `shell=True`,
    looks for `python3` on `PATH`.
    StepUp does not provide that program, because what a shell command needs is up to the user.
    This script is the wrapper that a user installs to run such workflows on Windows,
    so the examples are tested as that user would run them.

    Parameters
    ----------
    bindir
        The directory in which the script is written, which is created.

    Returns
    -------
    bindir
        The directory to put on `PATH`.
    """
    bindir.makedirs_p()
    with open(bindir / "python3", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f'#!/bin/sh\nexec {shlex.quote(Path(sys.executable))} "$@"\n')
    return bindir


async def _stop_job(job: "JobObject"):
    """Terminate the processes that are left in a Job Object, if any.

    This returns as soon as the job is empty,
    or when it still is not empty `EXAMPLE_STOP_GRACE` seconds later.
    Windows ends the processes of a terminated job in its own time,
    and they keep their files open until then.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + EXAMPLE_STOP_GRACE
    while job.query_usage().active > 0 and loop.time() < deadline:
        job.terminate(1)
        await asyncio.sleep(EXAMPLE_POLL)


async def run_plan(srcdir: Path, tmpdir: Path):
    """Copy a `plan.py` script to a temporary directory and run it as an ordinary Python script.

    Parameters
    ----------
    srcdir
        The source directory of the example, with a `plan.py` script.
    tmpdir
        The temporary directory to use.

    Notes
    -----
    This is not the intended way of using `plan.py` scripts.
    They are normally processed by StepUp instead of being run directly.
    Nevertheless, running them directly should not raise exceptions,
    which is useful for debugging.
    """
    workdir = tmpdir / "example"
    shutil.copytree(srcdir, workdir)
    plan_proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "plan.py",
        stdin=subprocess.DEVNULL,
        cwd=workdir,
        env=os.environ | {"PYTHONUNBUFFERED": "yes"},
    )
    await plan_proc.wait()
    assert plan_proc.returncode == 0


@attrs.define(frozen=True)
class RunCall:
    """A call of `run()`, as recorded by `record_run()`."""

    command: CommandArg = attrs.field()
    """The command, which is the only positional argument of `run()`."""

    kwargs: dict[str, Any] = attrs.field(factory=dict)
    """The keyword arguments, as they were passed."""


def record_run(monkeypatch: pytest.MonkeyPatch, module: str | types.ModuleType) -> list[RunCall]:
    """Replace `run()` in a module by a function that only records its calls.

    This tests what the API functions of an extension pass to `run()`,
    without connecting to a director.
    The replacement returns the `RunCall` it records, in place of a `StepInfo`,
    so that a test can check that an API function returns the result of `run()`:

    ```python
    import pytest

    from stepup.core.pytest import RunCall, record_run
    from stepup.spam.api import spam


    @pytest.fixture
    def run_calls(monkeypatch) -> list[RunCall]:
        return record_run(monkeypatch, "stepup.spam.api")


    def test_spam(run_calls: list[RunCall]):
        result = spam("eggs.txt")
        assert run_calls == [RunCall("sp-spam eggs.txt", {"inp": ["eggs.txt"]})]
        assert result is run_calls[0]
    ```

    Parameters
    ----------
    monkeypatch
        The fixture of pytest that undoes the replacement after the test.
    module
        The module, or its dotted name, whose global name `run` is replaced.
        It must already have one, usually imported from `stepup.core.api`.

    Returns
    -------
    calls
        The calls in the order in which they are made, extended by every new call.
    """
    if isinstance(module, str):
        module = importlib.import_module(module)
    calls = []

    def fake_run(command: CommandArg, **kwargs) -> RunCall:
        call = RunCall(command, kwargs)
        calls.append(call)
        return call

    monkeypatch.setattr(module, "run", fake_run)
    return calls


def parse_command(command: str | RunCall) -> argparse.Namespace:
    """Parse the command of a step with the `parse_args()` of its console script.

    This tests that the console script accepts the command that an API function writes,
    and that it derives the same arguments from it as the API function,
    without running the console script:

    ```python
    def test_spam_round_trip(run_calls: list[RunCall]):
        spam("eggs.txt", "out/")
        assert parse_command(run_calls[0]).path_out == "out/eggs.txt"
    ```

    The first word of the command must be the name of a console script,
    whose module must have a function `parse_args(argv)`, as described in
    [The Entry Point Function](../extending/console_scripts.md#the-entry-point-function).
    The command is split into words as a POSIX shell would do it,
    which undoes the quoting of `shq()`.
    Shell syntax other than quotes, such as variables or redirections, is not supported.

    Parameters
    ----------
    command
        The command, or a `RunCall` recorded by `record_run()`, whose command is used.

    Returns
    -------
    args
        The result of `parse_args()`.

    Raises
    ------
    TypeError
        When the command is not a string.
    ValueError
        When the first word of the command is not the name of an installed console script.
    AssertionError
        When `parse_args()` rejects the command.
        Its error message is in the captured standard error.
    """
    if isinstance(command, RunCall):
        command = command.command
    if not isinstance(command, str):
        raise TypeError(f"The command must be a string, got {command!r}.")
    words = shlex.split(command)
    if len(words) == 0:
        raise ValueError("The command is empty.")
    name = words[0]
    entry_points = importlib.metadata.entry_points(group="console_scripts", name=name)
    if len(entry_points) == 0:
        raise ValueError(f"{name} is not the name of an installed console script: {command}")
    (entry_point,) = entry_points
    parse_args = importlib.import_module(entry_point.module).parse_args
    try:
        return parse_args(words[1:])
    except SystemExit as exc:
        raise AssertionError(
            f"The parser of {name} rejects the command (exit code {exc.code}): {command}"
        ) from exc


@functools.cache
def _parse(path: Path) -> ast.Module:
    """The abstract syntax tree of a Python source file."""
    return ast.parse(path.read_text(encoding="utf-8"), filename=path)


@functools.cache
def _find_package_dir(package: str) -> Path:
    """The directory of a package.

    Raises
    ------
    ModuleNotFoundError
        When the package cannot be imported.
    """
    spec = importlib.util.find_spec(package)
    if spec is None or not spec.submodule_search_locations:
        raise ModuleNotFoundError(f"Not an importable package: {package}")
    return Path(spec.submodule_search_locations[0])


@functools.cache
def _find_module_paths(package: str) -> tuple[Path, ...]:
    """The source files of the modules of a package and its subpackages, sorted by path.

    Raises
    ------
    ModuleNotFoundError
        When the package cannot be imported.
    """
    return tuple(sorted(_find_package_dir(package).walkfiles("*.py")))


def _resolve_import(package: str, module_path: Path, node: ast.ImportFrom) -> str | None:
    """The dotted name of the module that an `ImportFrom` node imports from.

    Parameters
    ----------
    package
        The package that contains `module_path`.
    module_path
        The source file in which the import appears.
    node
        The import statement.

    Returns
    -------
    module
        The absolute dotted name,
        or `None` for an absolute import from outside the `stepup` namespace.
    """
    if node.level == 0:
        return node.module if node.module.startswith("stepup.") else None
    parts = [package, *module_path.relpath(_find_package_dir(package)).parent.splitall()[1:]]
    parts = parts[: len(parts) - node.level + 1]
    if node.module is not None:
        parts.append(node.module)
    return ".".join(parts)


@functools.cache
def _find_module_path(module: str) -> Path | None:
    """The source file of a module, or `None` when it is not a Python module.

    A package is also rejected, because `from package import name` may import a submodule,
    which is not part of the `__all__` contract of the package's `__init__.py`.
    """
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ValueError):
        return None
    if spec is None or spec.submodule_search_locations is not None:
        return None
    if spec.origin is None or not spec.origin.endswith(".py"):
        return None
    return Path(spec.origin)


@functools.cache
def _get_dunder_all(path: Path) -> tuple[str, ...] | None:
    """The `__all__` tuple of a module, or `None` when it is not declared."""
    for node in _parse(path).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
        ):
            if not isinstance(node.value, ast.Tuple):
                raise TypeError("__all__ must be a tuple")
            return tuple(element.value for element in node.value.elts)
    return None


_API_KEYWORD_ONLY = frozenset(
    [
        "inp",
        "env",
        "out",
        "vol",
        "workdir",
        "optional",
        "resources",
        "duration",
        "path_info",
    ]
)
"""The options of an API function that must be keyword-only wherever they appear."""

_API_SHORT_NAMES = ("dest", "inp", "out", "vol", "workdir")
"""The names of path arguments that keep the short form of `step()` and `run()`."""

_API_ORDER = (
    ("inp",),
    ("env",),
    ("recheck",),
    ("out",),
    ("vol",),
    ("workdir",),
    None,
    ("path_info", "step_info"),
    ("optional", "need", "planning"),
    ("resources",),
    ("duration",),
)
"""The order of the keyword-only arguments of an API function.

Each item is a slot that holds the names given, in any order among themselves.
`None` is the slot of every other name, i.e. the options of the function itself.
"""

_API_RANKS = {name: rank for rank, names in enumerate(_API_ORDER) if names for name in names}
"""The position of each name of `_API_ORDER` in the order of the keyword-only arguments."""

_API_OWN_RANK = _API_ORDER.index(None)
"""The position of the options of the function itself in the order of the keyword-only arguments."""


def _is_path_annotation(annotation) -> bool:
    """Whether an annotation accepts a path, alone, optional or in a collection.

    A mapping, e.g. `dict[str, StrPath]`, is not a collection of paths,
    and neither is `str`, although it is iterable.
    """
    origin = typing.get_origin(annotation)
    if origin is typing.Union or origin is types.UnionType:
        return any(_is_path_annotation(arg) for arg in typing.get_args(annotation))
    cls = annotation if origin is None else origin
    if not isinstance(cls, type) or issubclass(cls, str | Mapping):
        return False
    if issubclass(cls, os.PathLike):
        return True
    return (
        origin is not None
        and issubclass(cls, Iterable)
        and any(_is_path_annotation(arg) for arg in typing.get_args(annotation))
    )


def _api_violations(
    function: Callable, long_path_names: bool, exempt: Collection[str] = ()
) -> dict[str, list[str]]:
    """Check the signature of an API function against the conventions of StepUp.

    Parameters
    ----------
    function
        The API function to check.
    long_path_names
        Whether every path argument without a short name must be named in the long form.
    exempt
        The names of the arguments that are exempt from all conventions.
        They are also left out when the order of the other arguments is checked.

    Returns
    -------
    violations
        For each argument that breaks a convention, the descriptions of the broken conventions.
        Two keyword-only arguments in the wrong order are both reported.
    """
    parameters = [
        parameter
        for parameter in inspect.signature(function, eval_str=True).parameters.values()
        if parameter.name not in exempt
    ]
    violations = {}
    for parameter in parameters:
        name = parameter.name
        found = []
        if name in _API_KEYWORD_ONLY and parameter.kind != inspect.Parameter.KEYWORD_ONLY:
            found.append("must be keyword-only")
        prefix, _, short = name.partition("_")
        if prefix in ("path", "paths") and short in _API_SHORT_NAMES:
            found.append(f"must be named {short}, as in step()")
        if (
            long_path_names
            and name not in _API_SHORT_NAMES
            and not (name == "paths" or name.startswith(("path_", "paths_")))
            and _is_path_annotation(parameter.annotation)
        ):
            found.append("is a path, so its name must be paths or start with path_ or paths_")
        if found:
            violations[name] = found
    for name, found in _api_order_violations(parameters).items():
        violations.setdefault(name, []).extend(found)
    return violations


def _api_order_violations(parameters: list[inspect.Parameter]) -> dict[str, list[str]]:
    """Check the order of the keyword-only arguments of an API function.

    Parameters
    ----------
    parameters
        The parameters of the function, in the order of its signature.

    Returns
    -------
    violations
        For each keyword-only argument in the wrong place,
        a description of the arguments that it must come before or after.
    """
    ranked = [
        (parameter.name, _API_RANKS.get(parameter.name, _API_OWN_RANK))
        for parameter in parameters
        if parameter.kind == inspect.Parameter.KEYWORD_ONLY
    ]
    before = {name: [] for name, _ in ranked}
    after = {name: [] for name, _ in ranked}
    for i, (name0, rank0) in enumerate(ranked):
        for name1, rank1 in ranked[i + 1 :]:
            if rank0 > rank1:
                after[name0].append(name1)
                before[name1].append(name0)
    violations = {}
    for name, _ in ranked:
        found = []
        if before[name]:
            found.append(f"must come before {', '.join(before[name])}")
        if after[name]:
            found.append(f"must come after {', '.join(after[name])}")
        if found:
            violations[name] = found
    return violations


class ConventionTests:
    """Tests for coding conventions that ruff cannot express, shared by all StepUp packages.

    Subclass this in a test module, under a name that pytest collects,
    and point `package` at the package to be tested:

    ```python
    from stepup.core.pytest import ConventionTests


    class TestConventions(ConventionTests):
        package = "stepup.spam"
    ```

    The test suite's `conftest.py` must load this module as a plugin,
    so that the assertions explain themselves when they fail,
    and so that pytest reports the output of failed examples legibly on Windows
    (see `pytest_configure`):

    ```python
    pytest_plugins = ("stepup.core.pytest",)
    ```
    """

    package: str | None = None
    """The dotted name of the package whose modules, including those of subpackages, are tested."""

    native_path_modules: tuple[str, ...] | None = ()
    """The modules that may handle paths in the spelling of the operating system.

    Each module is given by its file path relative to the package directory, e.g. `path.py`.

    All other modules must write paths with `/` as the only separator, on every platform:
    they take `Path` from `stepup.core.path` instead of the `path` library,
    write `"/"` instead of `os.sep`,
    and use the methods of `Path` or the helpers of `stepup.core.path` instead of `os.path`.
    Set this to `None` to skip the test of this convention,
    e.g. in a package that has not been adapted to Windows.
    """

    api_module: str | None = "api"
    """The name of the module with the API functions, relative to `package`.

    The signatures of the functions in its `__all__` must follow the conventions
    described in [Signatures of API Functions](../extending/api.md#signatures-of-api-functions).
    Set this to `None` to skip the test of these conventions,
    e.g. in a package that has no such module.
    """

    api_exceptions: tuple[str, ...] = ()
    """The arguments of API functions that need not follow the conventions of their signatures.

    Each argument is given as `function.argument`, e.g. `sbatch.workdir`,
    and it is exempt from all conventions.
    An exception must be needed:
    one for an argument that follows the conventions makes the tests fail.
    """

    api_long_path_names: bool = True
    """Whether every path argument without a short name must be named in the long form.

    Set this to `False` to test only the other conventions of the signatures of API functions.
    """

    console_script_exceptions: tuple[str, ...] = ()
    """The console scripts of `package` that need not follow the conventions of console scripts.

    Each script is given by the name of its entry point, e.g. `stepup`,
    and it is exempt from all conventions.
    An exception must be needed:
    one for a script whose `main()` is decorated with `console_script()` makes the tests fail.
    """

    def pytest_generate_tests(self, metafunc):
        """Parametrize the tests over the modules, API functions or console scripts of `package`."""
        if "module_path" in metafunc.fixturenames:
            paths = _find_module_paths(self._require_package())
            metafunc.parametrize("module_path", paths, ids=[self._rel(path) for path in paths])
        if "api_name" in metafunc.fixturenames:
            if self.api_module is None:
                names = [pytest.param(None, marks=pytest.mark.skip(reason="api_module is None"))]
            else:
                names = list(self._api_functions())
            metafunc.parametrize("api_name", names)
        if "console_script_name" in metafunc.fixturenames:
            names = sorted(self._console_scripts())
            if len(names) == 0:
                names = [pytest.param(None, marks=pytest.mark.skip(reason="no console scripts"))]
            metafunc.parametrize("console_script_name", names)

    def _require_package(self) -> str:
        """Return `package`, which a subclass must define."""
        if self.package is None:
            raise ValueError(f"{type(self).__name__} does not define the package to test.")
        return self.package

    def _api_functions(self) -> dict[str, Callable]:
        """The functions in `__all__` of the API module, by their exported names.

        Other exported names, e.g. classes, are left out.
        """
        module = importlib.import_module(f"{self._require_package()}.{self.api_module}")
        return {
            name: getattr(module, name)
            for name in module.__all__
            if inspect.isfunction(getattr(module, name))
        }

    def _api_exempt(self, api_name: str) -> set[str]:
        """The arguments of an API function that are listed in `api_exceptions`."""
        prefix = f"{api_name}."
        return {
            exception.removeprefix(prefix)
            for exception in self.api_exceptions
            if exception.startswith(prefix)
        }

    def _console_scripts(self) -> dict[str, importlib.metadata.EntryPoint]:
        """The `console_scripts` entry points whose function is in `package`, by their names."""
        package = self._require_package()
        return {
            ep.name: ep
            for ep in importlib.metadata.entry_points(group="console_scripts")
            if ep.module == package or ep.module.startswith(f"{package}.")
        }

    def _rel(self, module_path: Path) -> str:
        """The path of a module relative to the package directory, e.g. `sub/mod.py`."""
        return str(module_path.relpath(_find_package_dir(self.package)))

    def test_dunder_all_declared(self, module_path: Path):
        """Every module declares `__all__`, even when it exports nothing."""
        assert _get_dunder_all(module_path) is not None, (
            f"{self._rel(module_path)} does not declare __all__"
        )

    def test_dunder_all_defined_here(self, module_path: Path):
        """Names in `__all__` are defined in the module itself, not re-exported from another one."""
        imported = set()
        defined = set()
        for node in ast.walk(_parse(module_path)):
            if isinstance(node, ast.ImportFrom | ast.Import):
                imported.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                defined.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                defined.add(node.id)
        for name in _get_dunder_all(module_path) or ():
            assert name in defined or name not in imported, (
                f"{self._rel(module_path)} re-exports {name}: "
                f"import it from the module that defines it instead"
            )

    def test_imports_are_exported(self, module_path: Path):
        """A name imported from another StepUp module must appear in that module's `__all__`.

        There is no exemption for underscore-prefixed names:
        reaching into another module's internals is exactly what this check is meant to prevent.
        Move the name to a module both parties may depend on,
        or promote it to part of the defining module's contract.
        """
        for node in ast.walk(_parse(module_path)):
            if not isinstance(node, ast.ImportFrom) or node.module is None:
                continue
            module = _resolve_import(self.package, module_path, node)
            if module is None:
                continue
            path = _find_module_path(module)
            if path is None:
                continue
            exported = _get_dunder_all(path)
            assert exported is not None, (
                f"{self._rel(module_path)} imports from {module}, which has no __all__"
            )
            for alias in node.names:
                assert alias.name in exported, (
                    f"{self._rel(module_path)} imports {alias.name} from {module}, "
                    f"which does not list it in __all__"
                )

    def test_slash_paths(self, module_path: Path):
        """A module does not use the path tools that follow the separator of the platform.

        StepUp writes paths with `/` on every platform (see `stepup.core.path.Path`).
        The `path` library, `os.sep` and `os.path` produce backslashes on Windows,
        which end up as different nodes in the workflow graph.
        """
        if self.native_path_modules is None:
            pytest.skip("The path conventions are not tested for this package.")
        if self._rel(module_path) in self.native_path_modules:
            return
        native_modules = {"path", "os.path", "ntpath", "posixpath"}
        native_attrs = {"sep", "altsep", "path"}
        found = set()
        for node in ast.walk(_parse(module_path)):
            if isinstance(node, ast.Import):
                found.update(
                    f"import {alias.name}" for alias in node.names if alias.name in native_modules
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                if node.module in native_modules:
                    found.add(f"from {node.module} import ...")
                elif node.module == "os":
                    found.update(
                        f"from os import {alias.name}"
                        for alias in node.names
                        if alias.name in native_attrs
                    )
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in native_attrs
            ):
                found.add(f"os.{node.attr}")
        assert not found, (
            f"{self._rel(module_path)} uses {sorted(found)}: "
            "import Path from stepup.core.path, write '/' as the separator "
            "and use the methods of Path instead of os.path"
        )

    def test_api_signature(self, api_name: str):
        """The signature of an API function follows the conventions of StepUp.

        The conventions are described in
        [Signatures of API Functions](../extending/api.md#signatures-of-api-functions).
        """
        function = self._api_functions()[api_name]
        violations = _api_violations(function, self.api_long_path_names, self._api_exempt(api_name))
        assert not violations, (
            f"The signature of {self.api_module}.{api_name}() breaks the conventions "
            "of API functions: "
            + "; ".join(
                f"{argument} {', '.join(found)}" for argument, found in sorted(violations.items())
            )
            + ". List an argument in api_exceptions when it cannot follow them."
        )

    def test_api_exceptions_needed(self):
        """Every argument in `api_exceptions` breaks a convention of the signatures."""
        if self.api_module is None:
            pytest.skip("api_module is None")
        functions = self._api_functions()
        needless = []
        for exception in self.api_exceptions:
            api_name, _, argument = exception.partition(".")
            function = functions.get(api_name)
            if function is None or argument not in _api_violations(
                function, self.api_long_path_names, self._api_exempt(api_name) - {argument}
            ):
                needless.append(exception)
        assert not needless, (
            f"Not an argument of a function in {self.api_module}.__all__ "
            f"that breaks a convention: {needless}"
        )

    def test_console_script_decorated(self, console_script_name: str):
        """The `main()` of a console script is decorated with `console_script()`.

        The decorator gets the name of the entry point,
        as described in [Errors](../extending/console_scripts.md#errors).
        """
        if console_script_name in self.console_script_exceptions:
            return
        entry_point = self._console_scripts()[console_script_name]
        prog = getattr(entry_point.load(), "prog", None)
        assert prog is not None, (
            f"The function {entry_point.value} of the console script {console_script_name} "
            "is not decorated with console_script() from stepup.core.extapi. "
            "List the script in console_script_exceptions when it cannot be."
        )
        assert prog == console_script_name, (
            f"The function {entry_point.value} of the console script {console_script_name} "
            f"is decorated with console_script({prog!r}) "
            f"instead of console_script({console_script_name!r})."
        )

    def test_console_script_parser(self, console_script_name: str, capsys):
        """The module of a console script has a `parse_args()` whose parser has the right `prog`.

        The conventions are described in
        [The Entry Point Function](../extending/console_scripts.md#the-entry-point-function).
        The `prog` of the parser is the name of the entry point,
        which `--help` shows on its first line.
        """
        if console_script_name in self.console_script_exceptions:
            return
        entry_point = self._console_scripts()[console_script_name]
        parse_args = getattr(importlib.import_module(entry_point.module), "parse_args", None)
        assert parse_args is not None, (
            f"The module {entry_point.module} of the console script {console_script_name} "
            "has no function parse_args()."
        )
        with pytest.raises(SystemExit):
            parse_args(["--help"])
        usage = capsys.readouterr().out.split(maxsplit=2)[:2]
        assert usage == ["usage:", console_script_name], (
            f"The parser of the console script {console_script_name} "
            f"in {entry_point.module} does not have prog={console_script_name!r}: "
            f"--help starts with {' '.join(usage)!r}."
        )

    def test_console_script_exceptions_needed(self):
        """Every script in `console_script_exceptions` is a console script without the decorator."""
        scripts = self._console_scripts()
        needless = [
            name
            for name in self.console_script_exceptions
            if name not in scripts or getattr(scripts[name].load(), "prog", None) is not None
        ]
        assert not needless, (
            f"Not a console script of {self.package} whose main() lacks console_script(): "
            f"{needless}"
        )


_HOME_ENV_VARS = ("HOME", "USERPROFILE")
"""The variables that locate the home directory, and with it `~/.config/stepup.toml`.

`USERPROFILE` is the one that counts on Windows, where `os.path.expanduser` ignores `HOME`.
"""


def run_stepup_config(
    workdir: Path, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run `stepup config` in an environment with no other StepUp variables than those given.

    All `STEPUP_*` variables of the test process are left out,
    and both the home directory and `STEPUP_ROOT` are set to `workdir`,
    so that neither the variables nor the config files of the developer reach the output.
    The system-wide `/etc/stepup.toml` is the one config file that cannot be hidden this way.

    Parameters
    ----------
    workdir
        The directory in which `stepup config` runs, usually a temporary directory.
    env
        The variables to set, e.g. those of the package under test.

    Returns
    -------
    completed
        The finished process, whose output is captured as text.
        A non-zero return code, with which `stepup config` reports a problem, does not raise.
    """
    full_env = {name: value for name, value in os.environ.items() if not name.startswith("STEPUP_")}
    full_env.update(dict.fromkeys(_HOME_ENV_VARS, str(workdir)))
    full_env["STEPUP_ROOT"] = str(workdir)
    if env is not None:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "stepup.core", "config"],
        cwd=workdir,
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


_ENV_VARS_GROUP = "stepup.env_vars"
"""The entry point group in which a package registers its environment variables."""

_ENV_VAR_NAME = re.compile(r"STEPUP_[A-Z0-9_]*[A-Z0-9]")
"""The form of a string literal that is the name of a StepUp variable.

The name cannot end with an underscore,
so that the constant part of an f-string, as in `f"STEPUP_SPAM_{kind}_ARGS"`,
is not taken for a name.
"""


class EnvVarTests:
    """Tests for the environment variables that a StepUp extension package registers.

    Subclass this in a test module, under a name that pytest collects,
    and name the package and the title of its registry:

    ```python
    from stepup.core.pytest import EnvVarTests


    class TestEnvVars(EnvVarTests):
        package = "stepup.spam"
        title = "StepUp Spam"
    ```

    The registry is loaded through the `stepup.env_vars` entry point of the package,
    as `stepup config` does,
    so a missing or misspelled entry point in `pyproject.toml` fails the tests.
    The name of the entry point is the last part of `package`,
    e.g. `spam` for `stepup.spam`, which claims all variables starting with `STEPUP_SPAM_`.

    The variables that the package uses are found in its source code,
    as the string literals in the form of a StepUp variable name.
    The module that the entry point names is left out,
    because it is where the registry itself is defined.
    The `conftest.py` of the test suite loads this module as a plugin,
    as explained in `ConventionTests`.
    """

    package: str | None = None
    """The dotted name of the package, whose modules and subpackages are scanned."""

    title: str | None = None
    """The expected package name in the registry, e.g. `StepUp Spam`."""

    secret_names: frozenset[str] = frozenset()
    """The variables that must be registered as secret, while all others must not."""

    dynamic_names: frozenset[str] = frozenset()
    """The registered variables whose names the package builds at run time.

    The scan of the source code cannot find these, e.g. `f"STEPUP_SPAM_{kind}_ARGS"`.
    """

    def _require(self, attr: str) -> str:
        """Return the value of a class attribute that a subclass must define."""
        value = getattr(self, attr)
        if value is None:
            raise ValueError(f"{type(self).__name__} does not define {attr}.")
        return value

    @property
    def entry_point_name(self) -> str:
        """The name of the entry point of the package, which is the last part of `package`."""
        return self._require("package").rpartition(".")[2]

    @property
    def prefix(self) -> str:
        """The prefix of the names of all variables of the package, e.g. `STEPUP_SPAM_`."""
        return f"STEPUP_{self.entry_point_name.upper()}_"

    @property
    def entry_point(self) -> importlib.metadata.EntryPoint:
        """The entry point in the `stepup.env_vars` group that belongs to the package."""
        package = self._require("package")
        name = self.entry_point_name
        found = [
            ep for ep in importlib.metadata.entry_points(group=_ENV_VARS_GROUP) if ep.name == name
        ]
        assert len(found) == 1, (
            f"Expected one entry point {name!r} in the group {_ENV_VARS_GROUP!r}, "
            f"found {len(found)}. "
            f'Is it listed under [project.entry-points."{_ENV_VARS_GROUP}"] in pyproject.toml, '
            "and is the package installed?"
        )
        (ep,) = found
        assert ep.module == package or ep.module.startswith(f"{package}."), (
            f"The entry point {name!r} points to {ep.value}, which is outside {package}"
        )
        return ep

    @property
    def registry(self) -> EnvVarRegistry:
        """The registry that the entry point of the package returns."""
        ep = self.entry_point
        registry = ep.load()()
        assert isinstance(registry, EnvVarRegistry), (
            f"The entry point {ep.name!r} returned {type(registry).__name__}, not EnvVarRegistry"
        )
        return registry

    def _find_names(self) -> dict[str, list[str]]:
        """Find the variable names in the source code of the package.

        Returns
        -------
        found
            For each name, the modules in which it appears,
            as file paths relative to the package directory.
        """
        package = self._require("package")
        package_dir = _find_package_dir(package)
        skip = Path(importlib.util.find_spec(self.entry_point.module).origin)
        found = {}
        for path in _find_module_paths(package):
            if path.samefile(skip):
                continue
            for node in ast.walk(_parse(path)):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and _ENV_VAR_NAME.fullmatch(node.value)
                ):
                    found.setdefault(node.value, []).append(str(path.relpath(package_dir)))
        return found

    def test_env_vars_are_registered(self):
        """Every variable that the package uses is registered, and vice versa.

        A variable that is used but not registered by the package or by StepUp Core
        would be listed by `stepup config` as being without effect.
        """
        found = self._find_names()
        for name in self.dynamic_names:
            found.setdefault(name, []).append("dynamic_names")
        registered = set(self.registry.env_vars)
        known = registered | set(core_env_vars().env_vars)
        unregistered = {name: paths for name, paths in found.items() if name not in known}
        assert not unregistered, (
            f"Used but not registered by the entry point {self.entry_point_name!r}: "
            + "; ".join(
                f"{name} in {', '.join(sorted(set(paths)))}"
                for name, paths in sorted(unregistered.items())
            )
        )
        unused = registered - set(found)
        assert not unused, (
            f"Registered but not found in the source code of {self.package}: {sorted(unused)}. "
            "List the names that are built at run time in dynamic_names."
        )

    def test_registry(self):
        """The registry has the expected title, prefix and secrets, and no overridden variable."""
        registry = self.registry
        assert registry.package == self._require("title")
        misnamed = sorted(name for name in registry.env_vars if not name.startswith(self.prefix))
        assert not misnamed, f"Not prefixed with {self.prefix}: {misnamed}"
        overridden = sorted(name for name, info in registry.env_vars.items() if info.overridden)
        assert not overridden, f"Registered as overridden by StepUp: {overridden}"
        secret = {name for name, info in registry.env_vars.items() if info.secret}
        assert secret == self.secret_names, (
            "The secret variables differ from secret_names: "
            f"{sorted(secret - self.secret_names)} are secret but not listed, "
            f"{sorted(self.secret_names - secret)} are listed but not secret"
        )
