# SPDX-FileCopyrightText: 2026 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for stepup.core.exceptions."""

import errno
import pickle
import signal

import pytest

from stepup.core.exceptions import ProgramFailedError, ProgramNotFoundError


@pytest.mark.parametrize(
    ("program", "returncode", "message"),
    [
        ("typst", 1, "typst failed with exit status 1."),
        ("typst", -signal.SIGTERM, "typst was terminated by signal SIGTERM."),
        ("typst", -1000, "typst was terminated by signal 1000."),
        (None, 2, "The shell command failed with exit status 2: typst a.typ"),
    ],
)
def test_program_failed_error_message(program: str | None, returncode: int, message: str):
    assert str(ProgramFailedError(program, returncode, "typst a.typ")) == message


def test_program_failed_error_pickle():
    exc = pickle.loads(pickle.dumps(ProgramFailedError("typst", 1, "typst a.typ", "out", "err")))
    assert exc.program == "typst"
    assert exc.returncode == 1
    assert exc.cmd == "typst a.typ"
    assert exc.stdout == "out"
    assert exc.stderr == "err"


@pytest.mark.parametrize(
    ("filename", "message"),
    [
        ("typst", "Cannot start typst: No such file or directory."),
        ("perl", "Cannot start typst: No such file or directory: perl."),
    ],
)
def test_program_not_found_error_message(filename: str, message: str):
    exc = ProgramNotFoundError("typst", errno.ENOENT, "No such file or directory", filename)
    assert str(exc) == message


def test_program_not_found_error_pickle():
    exc = ProgramNotFoundError("./script.pl", errno.ENOENT, "Not found", "perl")
    exc = pickle.loads(pickle.dumps(exc))
    assert exc.program == "./script.pl"
    assert exc.errno == errno.ENOENT
    assert exc.strerror == "Not found"
    assert exc.filename == "perl"
