# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Utilities for developers of StepUp extension packages.

These functions are not intended for end users writing `plan.py` files.
They are meant for authors of new StepUp extensions
who need to interact with the director or filter step dependencies.
"""

import contextlib
import functools
import hashlib
import math
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, ParamSpec, TypeVar

from .api import get_amended_info, get_info, get_job_i, get_rpc_client, getenv
from .exceptions import (
    ConfigError,
    PathError,
    ProgramFailedError,
    ProgramNotFoundError,
    ReportedError,
    StepUpError,
)
from .path import (
    Path,
    StrPath,
    coerce_path,
    ensure_dir,
    get_here,
    get_root,
    get_stepup_root,
    parent_dir,
    translate,
)
from .platform.popen import popen_args
from .stepinfo import StepInfo, dump_step_info
from .utils import extract_env_overrides, is_debug, parse_path_filter, truncate_output

__all__ = (
    "check_in_step",
    "check_input_file",
    "check_non_negative_float",
    "check_non_negative_int",
    "check_positive_int",
    "child_env",
    "console_script",
    "convert_env_var",
    "filter_dependencies",
    "get_local_import_paths",
    "prepare_output_file",
    "record_subprocess",
    "report_write_error",
    "run_subprocess",
    "write_step_info",
)


#
# Console Scripts
#


_P = ParamSpec("_P")
_R = TypeVar("_R")


def console_script(prog: str) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Decorate the `main()` function of a console script to report its expected errors.

    A [`ReportedError`][stepup.core.exceptions.ReportedError] that leaves `main()`
    is printed as `<prog>: error: <message>` on standard error,
    after which the script exits with status `1`.
    This includes a `StepUpError` and a `ConfigError`, which are subclasses of `ReportedError`.
    When `STEPUP_DEBUG` is set, the exception is raised again instead, to show its traceback.
    Any other exception passes through with its traceback, because it points at a bug in the script.

    ```python
    from collections.abc import Sequence

    from stepup.core.extapi import console_script


    @console_script("my-prog")
    def main(argv: Sequence[str] | None = None) -> None:
        args = parse_args(argv)
        ...
    ```

    Parameters
    ----------
    prog
        The name of the console script, as in its entry point and in its argument parser.

    Returns
    -------
    decorator
        A decorator that returns a function with the same signature as `main()`,
        whose attribute `prog` is the name of the console script.
        [`ConventionTests`][stepup.core.pytest.ConventionTests] compares it
        with the name of the entry point.
    """

    def decorator(main: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(main)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            try:
                return main(*args, **kwargs)
            except ReportedError as exc:
                if is_debug():
                    raise
                print(f"{prog}: error: {exc}", file=sys.stderr)
                sys.exit(1)

        wrapper.prog = prog
        return wrapper

    return decorator


def check_in_step(option: str) -> None:
    """Check that the current process is a step of StepUp, for an option that needs one.

    Call this in `main()` of a console script before the work starts,
    so that a script run by hand with such an option fails before it spends time on the work.

    Parameters
    ----------
    option
        The command-line option that needs a step, e.g. `--info`.

    Raises
    ------
    StepUpError
        When the current process is not a step,
        with a message that starts with the option in backticks.
    """
    if get_job_i() < 0:
        raise StepUpError(f"`{option}` can only be used in a step of StepUp.")


def check_input_file(path: StrPath, name: str) -> None:
    """Check that an input file given on the command line of a console script is a file.

    Call this in `main()` of a console script before the work starts,
    for every file that the script reads and that is a static input of its step,
    so that a script run by hand reports a wrong path
    instead of a traceback or a misleading error of an external program.
    In a step, the check always passes, because StepUp only runs a step when its inputs exist.
    Do not call it for a file that the script amends as an input,
    because such a file may not exist yet when the step starts.

    Parameters
    ----------
    path
        The path to check.
    name
        The name of the argument or the option that holds `path`, used in the error message,
        e.g. `template` for a positional argument or `--config` for an option.

    Raises
    ------
    PathError
        When `path` does not exist, or when it is a directory or another kind of file
        that is not a regular file.
    """
    path = coerce_path(path)
    if not path.exists():
        raise PathError(f"`{name}` must be an existing file, got {path}.")
    if path.is_dir():
        raise PathError(f"`{name}` must be a file, got the directory {path}.")
    if not path.is_file():
        raise PathError(f"`{name}` must be a regular file, got {path}.")


def prepare_output_file(path_out: StrPath) -> None:
    """Create the directory of an output file of a console script, unless it exists.

    Call this in `main()` of a console script before the work starts,
    for every file that the script writes.
    StepUp creates the directories of the outputs of a step before the step runs,
    but not when the script is run by hand,
    nor for outputs that the step only declares when it runs.

    Parameters
    ----------
    path_out
        The output file.

    Raises
    ------
    ReportedError
        When the directory cannot be created,
        e.g. because the directory or one of its parents exists but is not a directory.
        The message names the output file and the path that is not a directory,
        as explained in [`report_write_error()`][stepup.core.extapi.report_write_error].
    """
    with report_write_error(path_out):
        ensure_dir(parent_dir(path_out))


@contextlib.contextmanager
def report_write_error(path_out: StrPath, *exc_types: type[Exception]) -> Iterator[None]:
    """Turn an error while writing an output file into a `ReportedError`.

    Wrap the code that writes an output file of a console script in this context manager,
    so that an error of the operating system, e.g. a full disk,
    is reported as a message instead of a traceback.

    The message has the form `Could not write <path_out>: <reason>`,
    where `<reason>` is the `strerror` of an `OSError`, or the string of any other exception.
    When the `filename` of an `OSError` is not `path_out`,
    it is appended as `: <filename>`, e.g. `Could not write sub/out.pdf: Not a directory: sub`,
    so that the message names the path that the operating system rejected.

    Parameters
    ----------
    path_out
        The output file, which is named in the error message.
    exc_types
        Exception types to report in addition to `OSError`,
        for libraries that raise their own exceptions for I/O errors.

    Raises
    ------
    ReportedError
        When the context raises an `OSError` or one of the `exc_types`.
        The original exception is its `__cause__`.
    """
    try:
        yield
    except (OSError, *exc_types) as exc:
        path_out = coerce_path(path_out)
        reason = str(exc)
        if isinstance(exc, OSError):
            if exc.strerror:
                reason = exc.strerror
            if isinstance(exc.filename, (str, os.PathLike)):
                filename = coerce_path(exc.filename)
                if _absnorm(filename) != _absnorm(path_out):
                    reason = f"{reason}: {filename}"
        raise ReportedError(f"Could not write {path_out}: {reason}") from exc


def _absnorm(path: Path) -> Path:
    """Spell a path so that two spellings of the same path compare equal, without the disk."""
    return path.absolute().normpath()


#
# Numerical Arguments
#


def check_positive_int(value: Any, name: str) -> None:
    """Check that an optional argument is a strictly positive integer.

    A `bool` is rejected, although it is a subclass of `int`,
    because it ends up in a command as `True` or `False`,
    which a parser with `type=int` does not accept.

    Parameters
    ----------
    value
        The value of the argument, or `None` for the default.
    name
        The name of the argument or the option, used in the error message.

    Raises
    ------
    StepUpError
        When `value` is not `None` and not a strictly positive integer,
        e.g. a float or a boolean.
    """
    if value is not None and (not _is_int(value) or value <= 0):
        raise StepUpError(f"`{name}` must be a strictly positive integer, got {value!r}.")


def check_non_negative_int(value: Any, name: str) -> None:
    """Check that an optional argument is an integer that is zero or positive.

    A `bool` is rejected, for the reason given in `check_positive_int()`.

    Parameters
    ----------
    value
        The value of the argument, or `None` for the default.
    name
        The name of the argument or the option, used in the error message.

    Raises
    ------
    StepUpError
        When `value` is not `None` and not a non-negative integer,
        e.g. a float or a boolean.
    """
    if value is not None and (not _is_int(value) or value < 0):
        raise StepUpError(f"`{name}` must be a non-negative integer, got {value!r}.")


def check_non_negative_float(value: Any, name: str) -> None:
    """Check that an optional argument is a finite number that is zero or positive.

    An `int` is accepted too, but a `bool` is rejected,
    for the reason given in `check_positive_int()`.
    These are the values accepted by
    [`non_negative_float()`][stepup.core.converters.non_negative_float],
    so that an argument and its environment variable can have the same range.

    Parameters
    ----------
    value
        The value of the argument, or `None` for the default.
    name
        The name of the argument or the option, used in the error message.

    Raises
    ------
    StepUpError
        When `value` is not `None` and not a finite non-negative `int` or `float`,
        e.g. a string, a boolean, `inf` or `nan`.
    """
    if value is not None and not (
        (_is_int(value) or isinstance(value, float)) and math.isfinite(value) and value >= 0
    ):
        raise StepUpError(f"`{name}` must be a finite non-negative number, got {value!r}.")


def _is_int(value: Any) -> bool:
    """Tell whether a value is an `int` and not a `bool`."""
    return isinstance(value, int) and not isinstance(value, bool)


#
# Environment Variables
#


_T = TypeVar("_T")


def convert_env_var(
    name: str, default: str, converter: Callable[[str], _T], *, do_amend: bool = True
) -> _T:
    """Read an environment variable and convert its value, naming the variable when it is invalid.

    Parameters
    ----------
    name
        The name of the environment variable.
    default
        The value used when the variable is not set.
        It is converted in the same way as a value that is set.
    converter
        A function that raises a `ValueError` when the value cannot be used,
        such as one of the converters in [`stepup.core.converters`](stepup.core.converters.md).
    do_amend
        When `True`, the variable is read with [`getenv()`][stepup.core.api.getenv],
        which makes it an environment dependency of the current step.
        When `False`, it is read with `os.getenv()`,
        for a variable that does not change the outputs of the step.

    Returns
    -------
    converted
        The value returned by `converter`.

    Raises
    ------
    ConfigError
        When `converter` raises a `ValueError`,
        with a message of the form `Invalid value of NAME: ...`.

    Examples
    --------
    ```python
    from stepup.core.converters import boolean
    from stepup.core.extapi import convert_env_var

    verbose = convert_env_var("STEPUP_FANCY_VERBOSE", "0", boolean)
    ```
    """
    value = getenv(name, default) if do_amend else os.getenv(name, default)
    try:
        return converter(value)
    except ValueError as exc:
        raise ConfigError(f"Invalid value of {name}: {exc}") from exc


#
# Subprocess Environment
#


def child_env(workdir: StrPath, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment for a child process with `HERE` and `ROOT` updated for its workdir.

    StepUp itself never reads `HERE` and `ROOT` from the environment,
    because it computes them with [`get_here()`][stepup.core.path.get_here]
    and [`get_root()`][stepup.core.path.get_root].
    Updating them is still useful when the child process runs user-written code,
    such as a notebook, which may combine them with its own relative paths.
    See [HERE and ROOT](../advanced_topics/here_and_root.md) for more details.

    Parameters
    ----------
    workdir
        The working directory of the child process, relative to the current working directory.
    env
        The environment to start from, `os.environ` by default.
        It is not modified.

    Returns
    -------
    env_child
        A copy of `env` in which `HERE` and `ROOT` are set for the child process,
        as computed by `get_here(workdir)` and `get_root(workdir)`.
    """
    env_child = dict(os.environ if env is None else env)
    env_child["HERE"] = str(get_here(workdir))
    env_child["ROOT"] = str(get_root(workdir))
    return env_child


#
# Subprocess Recording
#


def _stream_for_record(stream: str | bytes | None) -> str:
    """Return a text representation of `stream` suitable for the archival record.

    `None` becomes an empty string.

    A `str` is capped by `truncate_output`,
    which appends a note when it has to cut the text.

    `bytes` are summarized into a short, human-readable placeholder
    (byte length and a truncated SHA-256),
    because the archival columns (`stdin`, `stdout`, `stderr`) are `TEXT`
    and a raw binary blob is neither valid UTF-8
    nor meaningful to a human inspecting the database.
    """
    if stream is None:
        return ""
    if isinstance(stream, str):
        return truncate_output(stream)
    if isinstance(stream, bytes):
        digest = hashlib.sha256(stream).hexdigest()[:16]
        return f"<{len(stream)} bytes of binary data, sha256={digest}>"
    raise TypeError(f"`stream` must be str, bytes or None, got {type(stream).__name__}.")


def record_subprocess(
    cmd: str,
    returncode: int,
    *,
    workdir: StrPath = ".",
    env_overrides: dict[str, str] | None = None,
    shell: bool = False,
    stdin: str | bytes | None = None,
    stdout: str | bytes | None = None,
    stderr: str | bytes | None = None,
) -> None:
    """Record a subprocess invocation (already run by the caller) for archival purposes.

    This is the low-level escape hatch for wrappers that run the subprocess themselves
    (e.g. for streaming output, `Popen`-style pipe interaction, shell features,
    or conditional invocations).

    Most wrappers should use `run_subprocess` instead.

    The recorded metadata is meant to be informative for archival and debugging, not authoritative.
    Outside a running step (when `STEPUP_JOB_I` is unset and the RPC client is the dummy one),
    this function is a no-op.

    Parameters
    ----------
    cmd
        The command line, as a single shell-quoted string.
        The caller is responsible for quoting: build it from parts with `shlex.join(parts)`
        when arguments may contain spaces or special characters.
        The string is stored and displayed verbatim.
    returncode
        The exit code of the subprocess.
    workdir
        The working directory of the subprocess as a path or string,
        relative to the step's own working directory.
        It is translated to be relative to `STEPUP_ROOT` for storage.
    env_overrides
        The environment **overlay** that the caller applied on top of the inherited environment
        (only the variables it explicitly set), or `None`.
        Only this overlay is stored, not the full resolved environment.
    shell
        Whether `cmd` was executed via a shell (i.e. `subprocess.run(..., shell=True)`).
        This is stored and used when formatting the invocation for display.
    stdin, stdout, stderr
        The standard input/output/error of the subprocess, or `None` when not captured.
        A `str` is stored verbatim, subject to the `STEPUP_MAX_OUTPUT_SIZE` cap.
        `bytes` (e.g. a pickle blob) are not stored raw:
        they are recorded as a short summary (byte length and a truncated SHA-256),
        since the archival record is `TEXT` and informative rather than authoritative.
    """
    # The streams are prepared before the early return below,
    # so that a stream of an unsupported type is rejected whether or not a director is listening.
    stdin_text = _stream_for_record(stdin)
    stdout_text = _stream_for_record(stdout)
    stderr_text = _stream_for_record(stderr)
    job_i = get_job_i()
    if job_i < 0:
        return
    get_rpc_client().call.record_subprocess(
        job_i=job_i,
        cmd=cmd,
        returncode=returncode,
        workdir=translate(workdir),
        env_overrides=env_overrides,
        shell=shell,
        stdin=stdin_text,
        stdout=stdout_text,
        stderr=stderr_text,
    )


def _resolve_text_mode(stdin: str | bytes | None, text: bool | None) -> bool:
    """Determine whether a subprocess runs in text mode, given `stdin` and an explicit `text` flag.

    Parameters
    ----------
    stdin
        The standard input to be fed to the subprocess, or `None`.
    text
        The requested mode, or `None` to derive it from the type of `stdin`.

    Returns
    -------
    text_mode
        `True` for text mode, `False` for binary mode.

    Raises
    ------
    TypeError
        When `stdin` is not `str`, `bytes` or `None`,
        or when its type contradicts an explicitly requested mode.
    """
    if stdin is None:
        return True if text is None else text
    if isinstance(stdin, str):
        if text is False:
            raise TypeError("`stdin` must be bytes when `text` is False, got str.")
        return True
    if isinstance(stdin, bytes):
        if text is True:
            raise TypeError("`stdin` must be str when `text` is True, got bytes.")
        return False
    raise TypeError(f"`stdin` must be str, bytes or None, got {type(stdin).__name__}.")


def run_subprocess(
    cmd: str,
    *,
    workdir: StrPath = ".",
    stdin: str | bytes | None = None,
    shell: bool = False,
    check: bool = True,
    text: bool | None = None,
) -> subprocess.CompletedProcess:
    """Run a subprocess and record it for archival purposes.

    This is the convenience wrapper for the case where an extension step wraps an executable.
    The invocation, its return code, and its captured stdout/stderr
    are recorded via `record_subprocess` (subject to the `STEPUP_MAX_OUTPUT_SIZE` cap).

    Parameters
    ----------
    cmd
        The command line, as a single shell-quoted string.
        When `shell=False` (the default),
        `cmd` is split with `shlex.split` and executed directly (no shell),
        so shell features (pipes, redirections, ...) are not available.
        When `shell=True`, `cmd` is passed as-is to a POSIX shell, which enables shell features.
        As an exception, leading `VAR=value` assignments are extracted and applied
        to the subprocess environment, even when `shell=False`.
        In either case, the caller is responsible for proper quoting.
    workdir
        The working directory of the subprocess as a path or string,
        relative to the current working directory.
        It is passed to `subprocess.run` as `cwd`.
        The environment variables `HERE` and `ROOT` of the subprocess are updated accordingly,
        see `child_env()`.
    stdin
        Standard input fed to the subprocess, or `None`.
        A `str` is passed to `subprocess.run` as-is and implies `text=True`.
        `bytes` are passed as-is as well and imply `text=False`.
        Inconsistent combinations (e.g. `stdin` is `bytes` but `text=True`) raise a `TypeError`.
        The value is forwarded to `record_subprocess`, which stores `bytes` as a short summary
        (byte length and a truncated SHA-256) rather than raw binary.
    shell
        When `True`, execute `cmd` via a POSIX shell, on every platform:
        `/bin/sh`, a shell that StepUp looks for on Windows,
        or the one that the environment variable `STEPUP_SHELL` names.
        Enables shell features such as pipes, redirections, and glob expansion.
        The flag is also recorded for display purposes.
    check
        When `True`, a `ProgramFailedError` is raised on a non-zero exit code.
        The invocation is recorded **before** this check, so a failing subprocess is still archived.
        In case of such a failure, the subprocess's standard output and error are printed
        to the caller's standard output and error stream.
    text
        Whether to run in text or binary mode.
        By default, the mode follows the type of `stdin`: text for `str`, binary for `bytes`.
        When no `stdin` is provided, the default is text mode.
        Text is encoded and decoded as UTF-8 on every platform.
        In binary mode, the captured standard output and error are recorded
        as a short summary (byte length and a truncated SHA-256) rather than verbatim,
        just like binary `stdin`.

    Returns
    -------
    completed
        The `subprocess.CompletedProcess` returned by `subprocess.run`.

    Raises
    ------
    ProgramFailedError
        When `check` is `True` and the subprocess exits with a non-zero return code.
        It is a `subprocess.CalledProcessError` and a `ReportedError`.
    ProgramNotFoundError
        When the program, or the interpreter of a script, is not found.
        It is a `FileNotFoundError` and a `ReportedError`.
    ConfigError
        When `shell` is `True` and no POSIX shell is found.
    OSError
        When the subprocess cannot be started for another reason,
        e.g. because the program is not executable or the working directory does not exist.
    TypeError
        When `stdin` is not `str`, `bytes` or `None`,
        or when `stdin` is inconsistent with the `text` flag.
    """
    if shell:
        env_overrides = None
    else:
        env_overrides, cmd = extract_env_overrides(cmd)
    text = _resolve_text_mode(stdin, text)
    run_env = child_env(workdir)
    if env_overrides is not None:
        run_env.update(env_overrides)
    command = cmd if shell else shlex.split(cmd)
    try:
        args = popen_args(command, shell=shell, env=run_env, cwd=workdir)
    except FileNotFoundError as exc:
        # Such an error is about the program or its interpreter, see `popen_args()`.
        program = exc.filename if shell else command[0]
        raise ProgramNotFoundError(program, exc.errno, exc.strerror, exc.filename) from exc
    try:
        cp = subprocess.run(
            args,
            cwd=workdir,
            env=run_env,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            text=text,
            # Ignoring decoding errors is useful to deal with ill-behaved subprocesses like LaTeX.
            # A non-`None` `encoding` or `errors` switches `Popen` to text mode by itself,
            # so both must stay `None` in binary mode.
            encoding="utf-8" if text else None,
            errors="ignore" if text else None,
            check=False,  # handled below, so the subprocess can be recorded with its return code
        )
    except FileNotFoundError as exc:
        # A missing working directory raises the same error, with the directory as `filename`.
        # It is left alone, because the working directory is chosen by the caller.
        if not isinstance(args, list) or exc.filename != args[0]:
            raise
        raise ProgramNotFoundError(args[0], exc.errno, exc.strerror, exc.filename) from exc
    record_subprocess(
        cmd,
        cp.returncode,
        workdir=workdir,
        env_overrides=env_overrides,
        shell=shell,
        stdin=stdin,
        stdout=cp.stdout,
        stderr=cp.stderr,
    )
    if check and cp.returncode != 0:
        if cp.stdout:
            sys.stdout.write(cp.stdout if text else cp.stdout.decode())
        if cp.stderr:
            sys.stderr.write(cp.stderr if text else cp.stderr.decode())
        program = None if shell else command[0]
        raise ProgramFailedError(program, cp.returncode, cmd, cp.stdout, cp.stderr)
    return cp


#
# Step Info Files
#


def write_step_info(path_info: StrPath, *infos: StepInfo, exclude: Iterable[StrPath] = ()) -> None:
    """Write the dependencies of the current step to a step info file.

    The step info has the command and the working directory of the current step.
    It lists the dependencies declared when the step was defined,
    those amended so far by the current process, and those in `infos`,
    except for the step info file itself and the paths in `exclude`.
    Volatile outputs are never listed, because their contents are not reproducible.
    The directory of the step info file is created when it does not exist yet.
    In a console script, call [`check_in_step()`][stepup.core.extapi.check_in_step]
    before the work starts, so that a script run by hand fails early.

    Parameters
    ----------
    path_info
        The step info file, in the format of
        [`dump_step_info()`][stepup.core.stepinfo.dump_step_info].
        It must be an output of the step, declared when the step was defined.
    infos
        Further dependencies of the step,
        e.g. those amended by a child process and reported to the current process.
    exclude
        Dependencies to leave out, e.g. files that only serve the bookkeeping of the step.

    Raises
    ------
    StepUpError
        When the current process is not a step.
    ReportedError
        When the step info file cannot be written,
        with a message as explained in
        [`report_write_error()`][stepup.core.extapi.report_write_error].

    Notes
    -----
    Relative paths in `path_info` and `exclude` are relative to the current directory.
    """
    info = get_info().merge(get_amended_info(), *infos)
    excluded = set(StepInfo(out=[path_info, *exclude]).rebase(info.workdir).out)
    info.inp = [path for path in info.inp if path not in excluded]
    info.out = [path for path in info.out if path not in excluded]
    info.vol = []
    prepare_output_file(path_info)
    with report_write_error(path_info):
        dump_step_info(path_info, info)


#
# Dependency Filtering
#


DEFAULT_PATH_FILTER = os.pathsep.join(
    ["-.venv", "-venv", "-.tox", "-.nox", "-.direnv", "-.pixi", "-node_modules"]
)
"""The filter used when `${STEPUP_PATH_FILTER}` is not set.

Its items are separated by `os.pathsep`, like those of the variable itself.

It ignores the top-level directories in which tools install dependencies,
because these hold files that are not edited by hand
and that would only bloat the workflow graph.
Directories holding build outputs, such as `build` or `dist`, are not ignored,
because StepUp may be the tool creating them.
"""


def filter_dependencies(paths: Iterable[StrPath]) -> set[Path]:
    """Select the paths retained by `${STEPUP_PATH_FILTER}`.

    A filter item matches the path it names and every path inside it,
    compared as whole path components:
    the default item `-venv` ignores paths under `venv`, but not those under `venv2`.
    Because a relative item is anchored at `${STEPUP_ROOT}`,
    the default `DEFAULT_PATH_FILTER` only covers top-level directories.

    Parameters
    ----------
    paths
        An iterable of paths or strings to filter.
        Relative paths are assumed to be relative to the current working directory.

    Returns
    -------
    filtered_paths
        A collection of paths retained by the filter,
        relative to the current working directory.

    Raises
    ------
    StepUpError
        When `${STEPUP_PATH_FILTER}` contains an item that does not start with `+` or `-`.
    """
    # Parse the ${STEPUP_PATH_FILTER} environment variable.
    # The getenv function from StepUp amends the current step to depend on the variable,
    # so that every step using it is re-executed when the variable changes.
    filter_str = getenv("STEPUP_PATH_FILTER", DEFAULT_PATH_FILTER)
    # The appended item is the first catch-all rule: retain everything under `${STEPUP_ROOT}`.
    # The second one, ignore everything else, is what happens to a path that matches no rule.
    # It cannot be written as an item, because absolute paths have no common ancestor on Windows.
    filter_str += os.pathsep + "+."
    rules = []
    stepup_root = get_stepup_root()
    for keep, item in parse_path_filter(filter_str):
        # An absolute item replaces the root when joined.
        # Items are resolved like the paths below, so that symbolic links do not prevent a match.
        top = (stepup_root / item).realpath()
        # A file system root, such as `/` or `C:/`, already ends with a separator.
        inside = top if top.endswith("/") else top + "/"
        rules.append((top, inside, keep))

    # Filter paths according to the rules.
    result = set()
    realpwd = Path.cwd().realpath()
    for path in paths:
        abspath = Path(path).realpath()
        for top, inside, keep in rules:
            if abspath == top or abspath.startswith(inside):
                if keep:
                    result.add(abspath.relpath(realpwd))
                break
    return result


def _iter_loaded_module_paths() -> Iterator[Path]:
    """Iterate over the paths of the modules in `sys.modules` that have an existing file.

    A module without a `__file__` (a built-in or a namespace package)
    and one whose `__file__` is a placeholder like `<frozen importlib._bootstrap>` are skipped.
    Non-existent files are ignored:
    they can only be the result of a dynamically created module,
    as in issue <https://github.com/reproducible-reporting/stepup-core/issues/21>.
    There is no risk of missing files that still need to be created,
    as all imports have already been successfully resolved at this point.
    """
    # A snapshot of the modules is taken because the paths are consumed lazily:
    # an import in another thread would otherwise end the iteration with a `RuntimeError`.
    for module in list(sys.modules.values()):
        mod_path = getattr(module, "__file__", None)
        if not (mod_path is None or mod_path.startswith("<")):
            mod_path = Path(mod_path).normpath()
            if mod_path.exists():
                yield mod_path


def get_local_import_paths(script_path: StrPath | None = None) -> list[Path]:
    """Get all local files from `sys.modules`.

    Parameters
    ----------
    script_path
        The path of the script that is currently running, or `None` if unknown.
        It is excluded from the result,
        because it is an input of the step by construction.

    Returns
    -------
    local_paths
        A sorted list of paths to local files that are currently imported in `sys.modules`.

    Notes
    -----
    Files are only included if they match the `${STEPUP_PATH_FILTER}` environment variable.
    Modules without an existing file (built-in, frozen or dynamically created ones)
    are ignored.
    """
    mod_paths = filter_dependencies(_iter_loaded_module_paths())
    if script_path is not None:
        mod_paths.discard(Path(script_path).normpath())
    return sorted(mod_paths)
