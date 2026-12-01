# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Exceptions used in StepUp."""

import signal
import subprocess

__all__ = (
    "AmendWhileHoldingError",
    "CgroupError",
    "ConfigError",
    "ConsistencyError",
    "CyclicError",
    "EnvVarError",
    "GraphError",
    "HashCancelledError",
    "HashError",
    "HashFailedError",
    "InputNotFoundError",
    "NotARegularFileError",
    "PathError",
    "ProgramFailedError",
    "ProgramNotFoundError",
    "RPCClientUnusableError",
    "RPCError",
    "ReportedError",
    "RunError",
    "StepUpError",
    "ToolError",
    "UsageError",
    "WorkAbandonedError",
)


#
# Reported Errors
#


class ReportedError(Exception):
    """Base class for errors that a console script reports as a message without a traceback.

    Raise it, or a subclass, for a failure that the user can fix
    without changing the code of the console script,
    such as an invalid argument or environment variable,
    an input file with unsuitable contents, or an external program that fails.
    A console script decorated with [`console_script()`][stepup.core.extapi.console_script]
    then prints `<prog>: error: <message>` on standard error and exits with status `1`,
    unless `STEPUP_DEBUG` is set, in which case the traceback is shown instead.

    An exception class of shared code that console scripts call
    takes this class as an extra base, as `StepUpError` and `ConfigError` do.
    The `stepup` command reports it in the same way, e.g. for a `ToolError`.
    It is not a base of `UsageError` itself,
    which is meant for errors in `plan.py` and other local scripts of a workflow.
    """


class ProgramFailedError(subprocess.CalledProcessError, ReportedError):
    """An external program ended with a nonzero exit status.

    The message names the program and its exit status, e.g. `typst failed with exit status 1.`,
    or the signal that terminated it.
    `subprocess.CalledProcessError` is kept in the bases,
    so that code catching it keeps catching this too.

    Parameters
    ----------
    program
        The program as written in the command, or `None` for a command that a shell runs.
    returncode, cmd, output, stderr
        The arguments of `subprocess.CalledProcessError`.
    """

    def __init__(
        self,
        program: str | None,
        returncode: int,
        cmd: str,
        output: str | bytes | None = None,
        stderr: str | bytes | None = None,
    ):
        super().__init__(returncode, cmd, output, stderr)
        self.program = program
        """The program as written in the command, or `None` for a command that a shell runs."""

    def __str__(self) -> str:
        if self.returncode < 0:
            try:
                name = signal.Signals(-self.returncode).name
            except ValueError:
                name = str(-self.returncode)
            what = f"was terminated by signal {name}"
        else:
            what = f"failed with exit status {self.returncode}"
        if self.program is None:
            return f"The shell command {what}: {self.cmd}"
        return f"{self.program} {what}."


class ProgramNotFoundError(FileNotFoundError, ReportedError):
    """An external program cannot be started, because it or its interpreter is missing.

    The message names the program, and also the missing file when that is another one,
    e.g. the interpreter of the program.
    `FileNotFoundError` is kept in the bases,
    so that code catching it keeps catching this too.

    Parameters
    ----------
    program
        The program as written in the command.
    errno, strerror, filename
        The arguments of `FileNotFoundError`,
        where `filename` is the file that is missing.
    """

    def __init__(self, program: str, errno: int, strerror: str, filename: str):
        super().__init__(errno, strerror, filename)
        self.program = program
        """The program as written in the command."""

    def __reduce__(self):
        # `OSError` pickles only `errno` and `strerror`, which do not match `__init__`.
        return (type(self), (self.program, self.errno, self.strerror, self.filename))

    def __str__(self) -> str:
        if self.filename == self.program:
            return f"Cannot start {self.program}: {self.strerror}."
        return f"Cannot start {self.program}: {self.strerror}: {self.filename}."


#
# Usage Errors
#


class UsageError(Exception):
    """Base class for errors that the user can fix by changing their workflow or its configuration.

    These are reported as a short message without a traceback, unless `STEPUP_DEBUG` is set:
    a step or a `stepup` subcommand that raises one ends with return code `1`,
    and the director sends one to the client without a director-side traceback.
    Any other exception keeps the full traceback,
    because it indicates a bug in StepUp rather than in the user's plan.
    """


class ConfigError(UsageError, ReportedError, ValueError):
    """A configuration file or environment variable holds something StepUp cannot use.

    `ValueError` is kept in the bases because most of the underlying problems
    (bad TOML syntax, a value of the wrong type, a value outside the allowed choices)
    surface as a `ValueError` before being wrapped in this class.
    `ReportedError` is in the bases because console scripts read environment variables too.

    The raise site says nothing a user could act on:
    the message names the config file or environment variable to fix.
    """


class ToolError(ReportedError):
    """An error raised by a `stepup` subcommand, i.e. by a tool.

    This is what a tool raises for a situation that the user is expected to run into,
    such as a command that needs a workflow database in a directory that has none.
    It is not a `UsageError`, because it is not caused by the code of the workflow
    and it does not cross an RPC call.
    """


#
# Graph Errors (special case of Usage Error)
#


class GraphError(UsageError):
    """A change to the graph could not be made as it would introduce an inconsistency."""


class AmendWhileHoldingError(GraphError):
    """`amend(inp=...)` was called while the calling step has an open `hold()` block."""


class CyclicError(GraphError):
    """Adding a new relation would introduce a cyclic dependency."""


#
# StepUp API usage errors
#


class StepUpError(UsageError, ReportedError, ValueError):
    """Invalid argument passed to a StepUp user- or extension-facing API function.

    `ValueError` is kept in the bases so that existing `except ValueError` code
    keeps catching these errors.
    `ReportedError` is in the bases because console scripts call shared code
    that raises these errors too, such as `stepup.core.nglob`.
    """


class PathError(StepUpError):
    """A path argument is invalid.

    Raised when a path does not exist, has the wrong type
    (e.g. a directory where a file is required),
    or violates the leading `./` / trailing `/` affix contract.
    """


class EnvVarError(StepUpError):
    """An environment variable referenced in a path or string could not be resolved."""


#
# Internal Errors
#


class ConsistencyError(RuntimeError):
    """An invariant of the workflow graph is violated.

    Deliberately not a `UsageError`:
    no plan can put the graph in such a state through the public API,
    so this always points at a bug in StepUp
    (or at a database corrupted by something outside it),
    and the full traceback is what a bug report needs.
    """


class RPCError(Exception):
    """A remote procedure call could not be interpreted correctly."""


class RPCClientUnusableError(ConnectionResetError):
    """An RPC client was used after it stopped being able to talk to the server.

    The client was closed, or an interrupted exchange left it out of step with the server.
    Neither is a reset by the peer, which is what makes this worth telling apart,
    but `ConnectionResetError` is kept in the bases
    so that code catching a lost connection keeps catching this too.
    """


class InputNotFoundError(Exception):
    """Raised when dynamic inputs are not available yet."""


class CgroupError(RuntimeError):
    """Cgroup v2 accounting is unavailable or unusable for this process."""


class RunError(RuntimeError):
    """An error raised by the `run` module while executing a command."""


class WorkAbandonedError(Exception):
    """The director stopped waiting for a `ThreadWorker`, whose thread did not stop when asked.

    A thread cannot be killed, so it may still be running after this is raised.
    """


class NotARegularFileError(OSError):
    """A file whose content must be read or written is not a regular file.

    A FIFO or a device is a stream rather than content, so it cannot be hashed or copied.
    A directory has no content to read or write either.
    `OSError` is the base, because the file cannot be used, just like one that cannot be opened.
    """


class HashError(Exception):
    """Base class for errors raised while computing a file hash."""


class HashCancelledError(HashError):
    """Raised when a hash computation was aborted because its `cancel_event` was set."""


class HashFailedError(HashError):
    """Raised when a file cannot be hashed."""
