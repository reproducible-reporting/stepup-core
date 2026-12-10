# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for stepup.core.extapi."""

import contextlib
import errno
import hashlib
import math
import os
import shlex
import subprocess
import sys

import attrs
import pytest

from stepup.core import api, extapi
from stepup.core.exceptions import (
    ConfigError,
    PathError,
    ProgramFailedError,
    ProgramNotFoundError,
    ReportedError,
    StepUpError,
    UsageError,
)
from stepup.core.extapi import (
    _stream_for_record,
    check_in_step,
    check_input_file,
    check_non_negative_float,
    check_non_negative_int,
    check_positive_int,
    child_env,
    console_script,
    convert_env_var,
    filter_dependencies,
    prepare_output_file,
    record_subprocess,
    report_write_error,
    run_subprocess,
    write_step_info,
)
from stepup.core.path import Path
from stepup.core.rpc.client import DummySyncRPCClient
from stepup.core.stepinfo import StepInfo, load_step_info


def _make_main(exc: BaseException | None):
    """Return a console script that raises `exc`, or returns its arguments when it is `None`."""

    @console_script("my-prog")
    def main(argv: list[str] | None = None) -> list[str] | None:
        """Run the `my-prog` console script."""
        if exc is not None:
            raise exc
        return argv

    return main


def test_console_script_passes_through_result():
    main = _make_main(None)
    assert main(["a", "b"]) == ["a", "b"]
    assert main.__name__ == "main"
    assert main.__doc__ == "Run the `my-prog` console script."


@pytest.mark.parametrize(
    "exc", [ReportedError("No spam."), PathError("No spam."), ConfigError("No spam.")]
)
def test_console_script_reports_error(exc: Exception, capsys: pytest.CaptureFixture):
    with pytest.raises(SystemExit) as exc_info:
        _make_main(exc)()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "my-prog: error: No spam.\n"


def test_console_script_debug(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    monkeypatch.setenv("STEPUP_DEBUG", "1")
    with pytest.raises(ReportedError, match="No spam"):
        _make_main(ReportedError("No spam."))()
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "exc", [UsageError("Bug."), ValueError("Bug."), FileNotFoundError("Bug."), KeyboardInterrupt()]
)
def test_console_script_keeps_other_errors(exc: BaseException, capsys: pytest.CaptureFixture):
    with pytest.raises(type(exc)):
        _make_main(exc)()
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("do_amend", [True, False])
def test_convert_env_var(monkeypatch: pytest.MonkeyPatch, do_amend: bool):
    amended = []
    monkeypatch.setattr("stepup.core.api.amend", lambda **kwargs: amended.append(kwargs))
    monkeypatch.setenv("STEPUP_FANCY_NUM", "3")
    assert convert_env_var("STEPUP_FANCY_NUM", "1", int, do_amend=do_amend) == 3
    assert amended == ([{"env": "STEPUP_FANCY_NUM"}] if do_amend else [])


def test_convert_env_var_default(monkeypatch: pytest.MonkeyPatch):
    """The default is converted like a value that is set."""
    monkeypatch.delenv("STEPUP_FANCY_NUM", raising=False)
    assert convert_env_var("STEPUP_FANCY_NUM", "1", int, do_amend=False) == 1


def test_convert_env_var_invalid(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("STEPUP_FANCY_NUM", "x")
    with pytest.raises(ConfigError, match=r"^Invalid value of STEPUP_FANCY_NUM: x is bad$"):
        convert_env_var("STEPUP_FANCY_NUM", "1", _reject, do_amend=False)


def test_convert_env_var_value_error(monkeypatch: pytest.MonkeyPatch):
    """A plain `ValueError`, as raised by `float()`, is converted too."""
    monkeypatch.setenv("STEPUP_FANCY_NUM", "x")
    with pytest.raises(ConfigError, match=r"^Invalid value of STEPUP_FANCY_NUM: could not convert"):
        convert_env_var("STEPUP_FANCY_NUM", "1", float, do_amend=False)


def _reject(value: str) -> str:
    raise StepUpError(f"{value} is bad")


def test_filter_dependencies(monkeypatch, path_tmp):
    (path_tmp / "project/sub").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    abs_paths = [path_tmp / "project/foo", path_tmp / "project/sub/down/bar", "/usr/bin/echo"]
    monkeypatch.chdir(path_tmp / "project/sub")
    assert filter_dependencies(abs_paths) == {"../foo", "down/bar"}


def test_filter_dependencies_external(monkeypatch, path_tmp):
    (path_tmp / "project").makedirs()
    (path_tmp / "pkgs").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    monkeypatch.setenv("STEPUP_PATH_FILTER", f"+{path_tmp}/pkgs")
    abs_paths = [path_tmp / "pkgs/helper.py", path_tmp / "other.py"]
    monkeypatch.chdir(path_tmp / "project")
    assert filter_dependencies(abs_paths) == {"../pkgs/helper.py"}


def test_filter_dependencies_external2(monkeypatch, path_tmp):
    (path_tmp / "project").makedirs()
    (path_tmp / "pkgs").makedirs()
    (path_tmp / "templates").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    path_filter = f"+{path_tmp}/pkgs/{os.pathsep}+{path_tmp}/templates"
    monkeypatch.setenv("STEPUP_PATH_FILTER", path_filter)
    abs_paths = [
        path_tmp / "pkgs/helper.py",
        path_tmp / "other.py",
        path_tmp / "templates/fancy.typ",
    ]
    monkeypatch.chdir(path_tmp / "project")
    assert filter_dependencies(abs_paths) == {"../pkgs/helper.py", "../templates/fancy.typ"}


def test_filter_dependencies_relative1(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    rel_paths = ["foo.txt", "venv/mod.py", "venv2/bar.py", "egg.py"]
    with contextlib.chdir(path_tmp):
        assert filter_dependencies(rel_paths) == {"foo.txt", "venv2/bar.py", "egg.py"}


def test_filter_dependencies_default_ignores(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.delenv("STEPUP_PATH_FILTER", raising=False)
    rel_paths = [
        ".venv/mod.py",
        ".tox/py313/mod.py",
        ".nox/test/mod.py",
        ".direnv/python-3.13/mod.py",
        ".pixi/envs/default/mod.py",
        "node_modules/pkg/index.js",
        # Names that start like an ignored item, but are not ignored.
        "tox.ini",
        "noxfile.py",
        ".envrc",
        "environment.yml",
        "venv311/mod.py",
        ".venv-old/mod.py",
        "node_modules.txt",
        "build/out.txt",
    ]
    with contextlib.chdir(path_tmp):
        assert filter_dependencies(rel_paths) == {
            "tox.ini",
            "noxfile.py",
            ".envrc",
            "environment.yml",
            "venv311/mod.py",
            ".venv-old/mod.py",
            "node_modules.txt",
            "build/out.txt",
        }


def test_filter_dependencies_relative2(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    monkeypatch.setenv("STEPUP_PATH_FILTER", "+../external")
    (path_tmp / "project/sub").makedirs()
    with contextlib.chdir(path_tmp / "project/sub"):
        rel_paths = ["foo", "../../external/bar", "../../egg", "../../other/spam"]
        assert filter_dependencies(rel_paths) == {"foo", "../../external/bar"}


def test_filter_dependencies_sibling_of_root(monkeypatch, path_tmp):
    """A directory whose name starts with that of the root is not inside the root."""
    (path_tmp / "proj").makedirs()
    (path_tmp / "proj-ext").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "proj")
    monkeypatch.delenv("STEPUP_PATH_FILTER", raising=False)
    abs_paths = [path_tmp / "proj/foo.py", path_tmp / "proj-ext/bar.py"]
    monkeypatch.chdir(path_tmp / "proj")
    assert filter_dependencies(abs_paths) == {"foo.py"}


@pytest.mark.parametrize("suffix", ["", "/"])
def test_filter_dependencies_sibling_of_item(monkeypatch, path_tmp, suffix):
    """An item does not match a sibling whose name starts with that of the item."""
    (path_tmp / "proj").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "proj")
    items = [f"+{path_tmp}/pkgs{suffix}", f"-data{suffix}", f"+../ext{suffix}"]
    monkeypatch.setenv("STEPUP_PATH_FILTER", os.pathsep.join(items))
    abs_paths = [
        path_tmp / "pkgs/helper.py",
        path_tmp / "pkgs-old/helper.py",
        path_tmp / "proj/data/raw.csv",
        path_tmp / "proj/database/db.sqlite",
        path_tmp / "ext/mod.py",
        path_tmp / "ext2/mod.py",
    ]
    monkeypatch.chdir(path_tmp / "proj")
    assert filter_dependencies(abs_paths) == {
        "../pkgs/helper.py",
        "database/db.sqlite",
        "../ext/mod.py",
    }


def test_filter_dependencies_file_item(monkeypatch, path_tmp):
    """An item naming a file matches that file only."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.setenv("STEPUP_PATH_FILTER", "-config.py")
    rel_paths = ["config.py", "config.py.bak", "config.pyc"]
    with contextlib.chdir(path_tmp):
        assert filter_dependencies(rel_paths) == {"config.py.bak", "config.pyc"}


@pytest.mark.requires_symlinks
def test_filter_dependencies_symlink_item(monkeypatch, path_tmp):
    """An absolute item through a symbolic link matches the paths it points to."""
    (path_tmp / "proj").makedirs()
    (path_tmp / "real/pkgs").makedirs()
    os.symlink(path_tmp / "real", path_tmp / "link", target_is_directory=True)
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "proj")
    monkeypatch.setenv("STEPUP_PATH_FILTER", f"+{path_tmp}/link/pkgs")
    abs_paths = [path_tmp / "real/pkgs/helper.py", path_tmp / "real/other.py"]
    monkeypatch.chdir(path_tmp / "proj")
    assert filter_dependencies(abs_paths) == {"../real/pkgs/helper.py"}


def test_filter_dependencies_root_is_filesystem_root(monkeypatch):
    """A root that already ends with a separator, like `/`, retains every path below it."""
    path = Path(__file__).realpath()
    root = path
    while root.parent != root:
        root = root.parent
    monkeypatch.setenv("STEPUP_ROOT", root)
    monkeypatch.setenv("STEPUP_PATH_FILTER", "")
    assert filter_dependencies([path]) == {path.relpath(Path.cwd().realpath())}


def test_run_subprocess_records_success(monkeypatch):
    """run_subprocess runs the command and records the invocation and return code."""
    recorded = []
    monkeypatch.setattr(
        extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append((cmd, rc, kw))
    )
    cmd = shlex.join([sys.executable, "-c", ""])
    cp = run_subprocess(cmd)
    assert cp.returncode == 0
    assert cp.stdout == ""
    assert cp.stderr == ""
    assert recorded == [
        (
            cmd,
            0,
            {
                "workdir": ".",
                "env_overrides": None,
                "shell": False,
                "stdin": None,
                "stdout": "",
                "stderr": "",
            },
        )
    ]


def test_run_subprocess_check_records_before_raise(monkeypatch):
    """A failing command is recorded before check raises ProgramFailedError."""
    recorded = []
    monkeypatch.setattr(extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append(rc))
    code = "import sys; print('out'); sys.exit(1)"
    cmd = shlex.join([sys.executable, "-c", code])
    with pytest.raises(ProgramFailedError) as exc_info:
        run_subprocess(cmd)
    # The non-zero return code was recorded even though the call raised.
    assert recorded == [1]
    exc = exc_info.value
    assert isinstance(exc, subprocess.CalledProcessError)
    assert isinstance(exc, ReportedError)
    assert exc.program == sys.executable
    assert exc.returncode == 1
    assert exc.cmd == cmd
    assert exc.stdout == "out\n"
    assert str(exc) == f"{sys.executable} failed with exit status 1."


def test_run_subprocess_check_shell(monkeypatch):
    """The message of a failing shell command shows the command instead of the program."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    with pytest.raises(ProgramFailedError) as exc_info:
        run_subprocess("exit 3", shell=True)
    assert exc_info.value.program is None
    assert str(exc_info.value) == "The shell command failed with exit status 3: exit 3"


@pytest.mark.parametrize("check", [True, False])
def test_run_subprocess_program_not_found(monkeypatch, check: bool):
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    with pytest.raises(ProgramNotFoundError) as exc_info:
        run_subprocess("stepup-no-such-program --spam", check=check)
    exc = exc_info.value
    assert isinstance(exc, FileNotFoundError)
    assert isinstance(exc, ReportedError)
    assert exc.program == "stepup-no-such-program"
    assert exc.filename == "stepup-no-such-program"
    assert str(exc).startswith("Cannot start stepup-no-such-program: ")


def test_run_subprocess_interpreter_not_found(monkeypatch):
    """An error of `popen_args()` names the program and the missing interpreter."""

    def popen_args(*args, **kwargs):
        raise FileNotFoundError(errno.ENOENT, "Interpreter of the script not found on PATH", "perl")

    monkeypatch.setattr(extapi, "popen_args", popen_args)
    with pytest.raises(ProgramNotFoundError) as exc_info:
        run_subprocess("./script.pl")
    assert str(exc_info.value) == (
        "Cannot start ./script.pl: Interpreter of the script not found on PATH: perl."
    )


def test_run_subprocess_workdir_not_found(monkeypatch, path_tmp):
    """A missing working directory is not reported as a missing program."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    with pytest.raises(OSError) as exc_info:
        run_subprocess(shlex.join([sys.executable, "-c", ""]), workdir="no-such-dir")
    assert not isinstance(exc_info.value, ReportedError)


def test_run_subprocess_program_not_found_in_console_script(capsys):
    @console_script("my-prog")
    def main():
        run_subprocess("stepup-no-such-program")

    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 1
    assert capsys.readouterr().err.startswith(
        "my-prog: error: Cannot start stepup-no-such-program: "
    )


def test_run_subprocess_no_check(monkeypatch):
    """With check=False, a non-zero return code does not raise."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    cp = run_subprocess(shlex.join([sys.executable, "-c", "import sys; sys.exit(2)"]), check=False)
    assert cp.returncode == 2


def test_run_subprocess_env_overlay(monkeypatch):
    """env_overrides is an overlay merged over os.environ; only the overlay is recorded."""
    recorded = []
    monkeypatch.setattr(
        extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append(kw["env_overrides"])
    )
    monkeypatch.setenv("PRE_EXISTING", "yes")
    cmd = shlex.join(
        [
            "OVERLAY=added",
            sys.executable,
            "-c",
            "import os; print(os.environ.get('OVERLAY'), os.environ.get('PRE_EXISTING'))",
        ]
    )
    cp = run_subprocess(cmd)
    out = cp.stdout
    # The overlay variable and a pre-existing variable are both visible to the subprocess.
    assert out.split() == ["added", "yes"]
    # Only the overlay (not the full resolved environment) is handed to record_subprocess.
    assert recorded == [{"OVERLAY": "added"}]


def test_child_env(monkeypatch, path_tmp):
    (path_tmp / "project/sub/deep").makedirs()
    (path_tmp / "outside").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    monkeypatch.chdir(path_tmp / "project/sub")
    # An out-of-date HERE and ROOT in the parent do not affect the result.
    env = {"HERE": "wrong", "ROOT": "wrong", "OTHER": "kept"}
    env_child = child_env("deep", env)
    assert env_child == {"HERE": "sub/deep", "ROOT": "../..", "OTHER": "kept"}
    assert env == {"HERE": "wrong", "ROOT": "wrong", "OTHER": "kept"}
    assert child_env(".", env)["HERE"] == "sub"
    assert child_env("..", env)["ROOT"] == "."
    env_child = child_env(path_tmp / "outside", env)
    assert env_child["HERE"] == "../outside"
    assert env_child["ROOT"] == "../project"


def test_child_env_symlink_in_root(monkeypatch, path_tmp):
    (path_tmp / "real/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "link")
    monkeypatch.chdir(path_tmp / "link")
    env_child = child_env("sub", {})
    assert env_child == {"HERE": "sub", "ROOT": ".."}


def test_run_subprocess_here_root(monkeypatch, path_tmp):
    """The subprocess gets HERE and ROOT for its own working directory."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    (path_tmp / "sub/deep").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp / "sub")
    monkeypatch.setenv("HERE", "sub")
    monkeypatch.setenv("ROOT", "..")
    code = "import os; print(os.environ['HERE'], os.environ['ROOT'])"
    cp = run_subprocess(shlex.join([sys.executable, "-c", code]), workdir="deep")
    assert cp.stdout.split() == ["sub/deep", "../.."]


def test_record_subprocess_no_director(monkeypatch):
    """Outside a running step (dummy client, job_i == -1), record_subprocess is a no-op."""
    calls = []

    class FakeCall:
        @staticmethod
        def record_subprocess(*args):
            calls.append(args)

    class FakeClient:
        call = FakeCall()

    monkeypatch.setattr(api, "get_job_i", lambda: -1)
    client = FakeClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    record_subprocess("echo hi", 0)
    assert calls == []


def test_record_subprocess_no_director_still_checks_streams(monkeypatch):
    """A stream of an unsupported type is rejected, even without a director to record to."""
    monkeypatch.setattr(api, "get_job_i", lambda: -1)
    with pytest.raises(TypeError, match="`stream` must be str, bytes or None"):
        record_subprocess("echo hi", 0, stdout=42)


def test_run_subprocess_no_director_still_runs(monkeypatch):
    """run_subprocess executes the subprocess even when there is no director to record to."""
    monkeypatch.setattr(api, "get_job_i", lambda: -1)
    cp = run_subprocess(shlex.join([sys.executable, "-c", ""]))
    assert cp.returncode == 0


def test_run_subprocess_shell_true(monkeypatch):
    """shell=True passes cmd to the system shell and records shell=True."""
    recorded = []
    monkeypatch.setattr(
        extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append((cmd, rc, kw))
    )
    cp = run_subprocess("echo hello", shell=True)
    assert cp.returncode == 0
    assert recorded == [
        (
            "echo hello",
            0,
            {
                "workdir": ".",
                "env_overrides": None,
                "shell": True,
                "stdin": None,
                "stdout": "hello\n",
                "stderr": "",
            },
        )
    ]


def test_run_subprocess_shell_false_splits(monkeypatch):
    """shell=False splits cmd with shlex so a quoted argument with spaces arrives intact."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    # The argument "hello world" contains a space; shlex.split must keep it as one argv element.
    cmd = shlex.join([sys.executable, "-c", "import sys; print(sys.argv[1])", "hello world"])
    cp = run_subprocess(cmd, shell=False)
    assert cp.returncode == 0
    assert cp.stdout.strip() == "hello world"


def test_run_subprocess_stdin(monkeypatch):
    """stdin is fed to the subprocess and forwarded to record_subprocess."""
    recorded = []
    monkeypatch.setattr(
        extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append(kw["stdin"])
    )
    cmd = shlex.join([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"])
    cp = run_subprocess(cmd, stdin="hello stdin")
    assert cp.stdout == "hello stdin"
    assert recorded == ["hello stdin"]


def test_run_subprocess_stdin_bytes(monkeypatch):
    """Binary stdin is passed verbatim to the subprocess and forwarded raw to record_subprocess."""
    recorded = []
    monkeypatch.setattr(
        extapi, "record_subprocess", lambda cmd, rc, **kw: recorded.append(kw["stdin"])
    )
    cmd = shlex.join(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
    )
    cp = run_subprocess(cmd, stdin=b"\x00\x01\x02hello")
    assert cp.stdout == b"\x00\x01\x02hello"
    assert recorded == [b"\x00\x01\x02hello"]


def test_run_subprocess_stdout_stderr_recorded(monkeypatch):
    """Captured stdout/stderr are forwarded to record_subprocess."""
    recorded = []
    monkeypatch.setattr(
        extapi,
        "record_subprocess",
        lambda cmd, rc, **kw: recorded.append((kw["stdout"], kw["stderr"])),
    )
    cmd = shlex.join(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"]
    )
    cp = run_subprocess(cmd)
    assert cp.stdout == "out\n"
    assert cp.stderr == "err\n"
    assert recorded == [("out\n", "err\n")]


def test_run_subprocess_stdout_stderr_recorded_binary(monkeypatch):
    """In binary mode, captured stdout/stderr bytes are forwarded raw to record_subprocess."""
    recorded = []
    monkeypatch.setattr(
        extapi,
        "record_subprocess",
        lambda cmd, rc, **kw: recorded.append((kw["stdout"], kw["stderr"])),
    )
    # The child writes bytes, because Python ends the lines of text with `\r\n` on Windows.
    code = "import sys; sys.stdout.buffer.write(b'out\\n'); sys.stderr.buffer.write(b'err\\n')"
    cmd = shlex.join([sys.executable, "-c", code])
    cp = run_subprocess(cmd, stdin=b"", text=False)
    assert cp.stdout == b"out\n"
    assert cp.stderr == b"err\n"
    assert recorded == [(b"out\n", b"err\n")]


def test_run_subprocess_check_prints_stdout_stderr(monkeypatch, capsys):
    """On failure, stdout and stderr from the subprocess are forwarded before raising."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    cmd = shlex.join(
        [
            sys.executable,
            "-c",
            "import sys; print('out line'); print('err line', file=sys.stderr); sys.exit(3)",
        ]
    )
    with pytest.raises(subprocess.CalledProcessError):
        run_subprocess(cmd)
    captured = capsys.readouterr()
    assert "out line" in captured.out
    assert "err line" in captured.err


def test_run_subprocess_check_prints_stdout_stderr_binary(monkeypatch, capsys):
    """In binary mode, stdout and stderr are decoded before being forwarded."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    cmd = shlex.join(
        [
            sys.executable,
            "-c",
            "import sys; print('out line'); print('err line', file=sys.stderr); sys.exit(3)",
        ]
    )
    with pytest.raises(subprocess.CalledProcessError):
        run_subprocess(cmd, stdin=b"", text=False)
    captured = capsys.readouterr()
    assert "out line" in captured.out
    assert "err line" in captured.err


def test_run_subprocess_check_no_output_no_print(monkeypatch, capsys):
    """When the failing subprocess produces no output, nothing is written to stdout/stderr."""
    monkeypatch.setattr(extapi, "record_subprocess", lambda *a, **k: None)
    cmd = shlex.join([sys.executable, "-c", "import sys; sys.exit(1)"])
    with pytest.raises(subprocess.CalledProcessError):
        run_subprocess(cmd)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_run_subprocess_stdin_bytes_text_true_raises():
    """Passing bytes stdin with text=True raises TypeError."""
    with pytest.raises(TypeError, match="when `text` is True"):
        run_subprocess(shlex.join([sys.executable, "-c", ""]), stdin=b"data", text=True)


def test_run_subprocess_stdin_str_text_false_raises():
    """Passing str stdin with text=False raises TypeError."""
    with pytest.raises(TypeError, match="when `text` is False"):
        run_subprocess(shlex.join([sys.executable, "-c", ""]), stdin="data", text=False)


def test_stream_for_record_none():
    """_stream_for_record passes through None."""
    assert _stream_for_record(None) == ""


def test_stream_for_record_str_unlimited():
    """_stream_for_record passes through str when STEPUP_MAX_OUTPUT_SIZE is unset."""
    s = "hello"
    assert _stream_for_record(s) == s


def test_stream_for_record_str_truncated(monkeypatch):
    """_stream_for_record truncates str when it exceeds STEPUP_MAX_OUTPUT_SIZE."""
    monkeypatch.setenv("STEPUP_MAX_OUTPUT_SIZE", "5")
    result = _stream_for_record("hello world")
    assert result == "hello\n[output truncated at 5 bytes]\n"


def test_stream_for_record_bytes():
    """_stream_for_record summarizes bytes into a short digest."""
    data = b"\x00\x01\x02hi"
    result = _stream_for_record(data)
    expected_digest = hashlib.sha256(data).hexdigest()[:16]
    assert result == f"<{len(data)} bytes of binary data, sha256={expected_digest}>"
    assert result.startswith(f"<{len(data)} bytes of binary data, sha256=")
    assert result.endswith(">")


def test_stream_for_record_wrong_type():
    """_stream_for_record rejects a stream that is neither str, bytes nor None."""
    with pytest.raises(TypeError, match="`stream` must be str, bytes or None"):
        _stream_for_record(42)


def test_check_in_step_outside(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("STEPUP_JOB_I", raising=False)
    monkeypatch.delenv("STEPUP_DIRECTOR_SOCKET", raising=False)
    with pytest.raises(StepUpError, match=r"^`--info` can only be used in a step of StepUp\.$"):
        check_in_step("--info")


def test_check_in_step_inside(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    check_in_step("--info")


def test_check_input_file(path_tmp: Path):
    path_file = path_tmp / "doc.tex"
    path_file.write_text("", encoding="utf-8")
    check_input_file(path_file, "tex")
    check_input_file(str(path_file), "tex")


def test_check_input_file_missing(path_tmp: Path):
    path_file = path_tmp / "doc.tex"
    with pytest.raises(PathError) as exc_info:
        check_input_file(path_file, "tex")
    assert str(exc_info.value) == f"`tex` must be an existing file, got {path_file}."


def test_check_input_file_directory(path_tmp: Path):
    with pytest.raises(PathError) as exc_info:
        check_input_file(path_tmp, "--config")
    assert str(exc_info.value) == f"`--config` must be a file, got the directory {path_tmp}."


@pytest.mark.requires_fifo
def test_check_input_file_fifo(path_tmp: Path):
    path_fifo = path_tmp / "doc.tex"
    os.mkfifo(path_fifo)
    with pytest.raises(PathError) as exc_info:
        check_input_file(path_fifo, "tex")
    assert str(exc_info.value) == f"`tex` must be a regular file, got {path_fifo}."


def test_prepare_output_file_nested(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    prepare_output_file("a/b/out.txt")
    assert Path("a/b").is_dir()
    prepare_output_file("a/b/out.txt")
    prepare_output_file(path_tmp / "a/c/out.txt")
    assert Path("a/c").is_dir()


def test_prepare_output_file_current_dir(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    prepare_output_file("out.txt")
    assert os.listdir(".") == []


@pytest.mark.parametrize(
    ("path_out", "blocker"),
    [
        ("sub/out.txt", "sub"),
        ("sub/deeper/out.txt", "sub"),
        ("ok/sub/deeper/out.txt", "ok/sub"),
    ],
)
def test_prepare_output_file_in_the_way(
    monkeypatch: pytest.MonkeyPatch, path_tmp: Path, path_out: str, blocker: str
):
    monkeypatch.chdir(path_tmp)
    Path("ok").makedirs()
    Path(blocker).write_text("", encoding="utf-8")
    with pytest.raises(ReportedError) as exc_info:
        prepare_output_file(path_out)
    assert type(exc_info.value) is ReportedError
    assert str(exc_info.value) == f"Could not write {path_out}: Not a directory: {blocker}"
    assert isinstance(exc_info.value.__cause__, NotADirectoryError)


def test_report_write_error_passes():
    with report_write_error("out.txt"):
        pass


def test_report_write_error_os_error():
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt"):
        raise OSError(errno.ENOSPC, "No space left on device")
    assert str(exc_info.value) == "Could not write out.txt: No space left on device"
    assert isinstance(exc_info.value.__cause__, OSError)


def test_report_write_error_os_error_without_strerror():
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt"):
        raise OSError("broken")
    assert str(exc_info.value) == "Could not write out.txt: broken"


@pytest.mark.parametrize("filename", ["out.txt", "./out.txt", "sub/../out.txt"])
def test_report_write_error_same_filename(filename: str):
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt"):
        raise PermissionError(errno.EACCES, "Permission denied", filename)
    assert str(exc_info.value) == "Could not write out.txt: Permission denied"


def test_report_write_error_same_filename_absolute(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt"):
        raise PermissionError(errno.EACCES, "Permission denied", path_tmp / "out.txt")
    assert str(exc_info.value) == "Could not write out.txt: Permission denied"


def test_report_write_error_other_filename():
    with pytest.raises(ReportedError) as exc_info, report_write_error("sub/out.txt"):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", "sub/tmp.txt")
    assert str(exc_info.value) == (
        "Could not write sub/out.txt: No such file or directory: sub/tmp.txt"
    )


@pytest.mark.parametrize("filename", [b"sub/tmp.txt", 3])
def test_report_write_error_ignored_filename(filename: bytes | int):
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt"):
        raise OSError(errno.EBADF, "Bad file descriptor", filename)
    assert str(exc_info.value) == "Could not write out.txt: Bad file descriptor"


def test_report_write_error_other_types():
    with pytest.raises(ReportedError) as exc_info, report_write_error("out.txt", ValueError):
        raise ValueError("broken")
    assert str(exc_info.value) == "Could not write out.txt: broken"
    assert isinstance(exc_info.value.__cause__, ValueError)
    with pytest.raises(TypeError), report_write_error("out.txt", ValueError):
        raise TypeError("not reported")
    with pytest.raises(ValueError), report_write_error("out.txt"):
        raise ValueError("not reported")


@pytest.mark.parametrize("value", [None, 1, 150])
def test_check_positive_int_valid(value):
    check_positive_int(value, "resolution")


@pytest.mark.parametrize("value", [0, -1, 150.0, True, "150"])
def test_check_positive_int_invalid(value):
    with pytest.raises(StepUpError) as exc_info:
        check_positive_int(value, "resolution")
    assert str(exc_info.value) == (
        f"`resolution` must be a strictly positive integer, got {value!r}."
    )


@pytest.mark.parametrize("value", [None, 0, 30])
def test_check_non_negative_int_valid(value):
    check_non_negative_int(value, "timeout")


@pytest.mark.parametrize("value", [-1, 30.0, False, "30"])
def test_check_non_negative_int_invalid(value):
    with pytest.raises(StepUpError) as exc_info:
        check_non_negative_int(value, "--timeout")
    assert str(exc_info.value) == f"`--timeout` must be a non-negative integer, got {value!r}."


@pytest.mark.parametrize("value", [None, 0, 5, 0.0, 2.5])
def test_check_non_negative_float_valid(value):
    check_non_negative_float(value, "margin")


@pytest.mark.parametrize("value", [-1, -0.5, math.inf, math.nan, True, "5"])
def test_check_non_negative_float_invalid(value):
    with pytest.raises(StepUpError) as exc_info:
        check_non_negative_float(value, "margin")
    assert str(exc_info.value) == f"`margin` must be a finite non-negative number, got {value!r}."


@attrs.define
class _StepInfoClient(DummySyncRPCClient):
    """A dummy RPC client whose `get_step_info` returns a fixed declaration of a step."""

    declaration: tuple = attrs.field(kw_only=True)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "get_step_info":
            return self.declaration
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


@pytest.fixture
def step_in_sub(monkeypatch: pytest.MonkeyPatch, path_tmp):
    """Run in a dummy step with the working directory `sub`, which has declared dependencies."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    (path_tmp / "sub").makedirs()
    for name in "a.txt", "b.txt":
        (path_tmp / "sub" / name).write_text("", encoding="utf-8")
    declaration = (
        "./script.py",
        ["sub/a.txt", "sub/script.py"],
        ["FOO"],
        ["sub/info.json", "sub/out.txt", "sub/fls.txt"],
        ["sub/vol.txt"],
        "sub",
    )
    client = _StepInfoClient(declaration=declaration)
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    monkeypatch.setattr(api, "_AMEND_HISTORY", api.AmendTracker())


@pytest.mark.usefixtures("step_in_sub")
@pytest.mark.parametrize("cwd", ["sub", "."])
def test_write_step_info(monkeypatch: pytest.MonkeyPatch, path_tmp, cwd: str):
    """All dependencies are listed, except for volatile files and the excluded ones."""
    monkeypatch.chdir(path_tmp / cwd)
    prefix = "" if cwd == "sub" else "sub/"
    api.amend(inp=f"{prefix}b.txt", env="BAR", out=f"{prefix}extra.txt", vol=f"{prefix}tmp.txt")
    child_info = StepInfo(inp=["c.txt"], abs_workdir=path_tmp)
    write_step_info(f"{prefix}info.json", child_info, exclude=[f"{prefix}fls.txt"])
    info = load_step_info(f"{prefix}info.json")
    assert info == StepInfo(
        "./script.py",
        inp=["../c.txt", "a.txt", "b.txt", "script.py"],
        env=["BAR", "FOO"],
        out=["extra.txt", "out.txt"],
        abs_workdir=path_tmp / "sub",
    )


@pytest.mark.usefixtures("step_in_sub")
def test_write_step_info_new_dir(monkeypatch: pytest.MonkeyPatch, path_tmp):
    monkeypatch.chdir(path_tmp / "sub")
    write_step_info("new/info.json")
    info = load_step_info("new/info.json")
    assert info.abs_workdir == path_tmp / "sub"


@pytest.mark.usefixtures("step_in_sub")
def test_write_step_info_in_the_way(monkeypatch: pytest.MonkeyPatch, path_tmp):
    monkeypatch.chdir(path_tmp / "sub")
    Path("blocker").write_text("", encoding="utf-8")
    with pytest.raises(ReportedError) as exc_info:
        write_step_info("blocker/info.json")
    assert str(exc_info.value) == "Could not write blocker/info.json: Not a directory: blocker"


def test_write_step_info_outside_step(monkeypatch: pytest.MonkeyPatch, path_tmp):
    monkeypatch.chdir(path_tmp)
    monkeypatch.delenv("STEPUP_JOB_I", raising=False)
    monkeypatch.delenv("STEPUP_DIRECTOR_SOCKET", raising=False)
    with pytest.raises(StepUpError, match="in a step of StepUp"):
        write_step_info("info.json")
    assert not (path_tmp / "info.json").exists()
