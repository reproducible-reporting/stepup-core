# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for stepup.core.api."""

import contextlib
import logging
import os
import pathlib
import re
import subprocess
import sys

import attrs
import pytest

from stepup.core import api
from stepup.core.api import (
    _prepare_run_command,
    amend,
    call,
    copy,
    dumpns,
    get_amended_info,
    get_info,
    get_rpc_client,
    getenv,
    glob,
    hold,
    is_offline,
    loadns,
    plan,
    render_jinja,
    run,
    script,
    shq,
    static,
    step,
    subs_env_vars,
    track_amend,
)
from stepup.core.constants import DIRECTOR_SOCKET_SENTINEL
from stepup.core.exceptions import (
    AmendWhileHoldingError,
    InputNotFoundError,
    PathError,
    StepUpError,
)
from stepup.core.nglob import NamedGlob
from stepup.core.path import Path, make_path_out
from stepup.core.pytest import parse_command
from stepup.core.rpc.client import DummySyncRPCClient
from stepup.core.stepinfo import StepInfo


def noop_amend(*_args, **_kwargs):
    pass


def _chdir_work(monkeypatch, path_tmp):
    """Run in the subdirectory `work/` of a temporary StepUp root."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    (path_tmp / "work").makedirs()
    monkeypatch.chdir(path_tmp / "work")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("0", False), ("", False), ("true", False), ("1", True)],
)
def test_is_offline(monkeypatch, value, expected):
    def fail(*args, **kwargs):
        raise AssertionError("is_offline() must not amend")

    monkeypatch.setattr("stepup.core.api.amend", fail)
    if value is None:
        monkeypatch.delenv("STEPUP_BUILD_OFFLINE", raising=False)
    else:
        monkeypatch.setenv("STEPUP_BUILD_OFFLINE", value)
    assert is_offline() is expected


@pytest.mark.parametrize("value", [None, "0", "1"])
def test_is_offline_do_amend(monkeypatch, value):
    amended = []
    monkeypatch.setattr("stepup.core.api.amend", lambda **kwargs: amended.append(kwargs))
    if value is None:
        monkeypatch.delenv("STEPUP_BUILD_OFFLINE", raising=False)
    else:
        monkeypatch.setenv("STEPUP_BUILD_OFFLINE", value)
    assert is_offline(do_amend=True) is (value == "1")
    assert amended == [{"env": "STEPUP_BUILD_OFFLINE"}]


def test_getenv_nonexisting(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.delenv("SFDDFHT", raising=False)
    assert getenv("SFDDFHT") is None
    for back in True, False:
        for path in True, False:
            assert len(getenv("SFDDFHT", back=back, path=path, multi=True)) == 0
    with pytest.raises(ValueError):
        getenv("SFDDFHT", back=True)
    with pytest.raises(ValueError):
        getenv("SFDDFHT", path=True)
    with pytest.raises(ValueError):
        getenv("SFDDFHT", path=True, back=True)


@pytest.mark.parametrize("use_default", [True, False])
def test_getenv_single(monkeypatch, path_tmp, use_default):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    _chdir_work(monkeypatch, path_tmp)
    if use_default:
        monkeypatch.delenv("SFDDFHT", raising=False)
        default = "sub/asdf"
    else:
        monkeypatch.setenv("SFDDFHT", "sub/asdf")
        default = None
    assert getenv("SFDDFHT", default=default) == "sub/asdf"
    p = getenv("SFDDFHT", default=default, back=True)
    assert isinstance(p, Path)
    assert p == Path("../sub/asdf")
    p = getenv("SFDDFHT", default=default, path=True)
    assert isinstance(p, Path)
    assert p == Path("sub/asdf")
    p = getenv("SFDDFHT", default=default, path=True, back=True)
    assert isinstance(p, Path)
    assert p == Path("../sub/asdf")


@pytest.mark.parametrize("use_default", [True, False])
def test_getenv_default_multi1(monkeypatch, path_tmp, use_default):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    _chdir_work(monkeypatch, path_tmp)
    monkeypatch.delenv("SFDDFHT", raising=False)
    if use_default:
        monkeypatch.delenv("SFDDFHT", raising=False)
        default = "sub/asdf"
    else:
        monkeypatch.setenv("SFDDFHT", "sub/asdf")
        default = None
    for path in True, False:
        ps = getenv("SFDDFHT", default=default, path=path, multi=True)
        assert len(ps) == 1
        assert isinstance(ps[0], Path)
        assert ps[0] == Path("sub/asdf")
        ps = getenv("SFDDFHT", default=default, path=path, multi=True, back=True)
        assert len(ps) == 1
        assert isinstance(ps[0], Path)
        assert ps[0] == Path("../sub/asdf")


@pytest.mark.parametrize("use_default", [True, False])
def test_getenv_default_multi3(monkeypatch, path_tmp, use_default):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    _chdir_work(monkeypatch, path_tmp)
    if use_default:
        monkeypatch.delenv("SFDDFHT", raising=False)
        default = f"sub/asdf{os.pathsep}foo{os.pathsep}"
    else:
        monkeypatch.setenv("SFDDFHT", f"sub/asdf{os.pathsep}foo{os.pathsep}")
        default = None
    for path in True, False:
        ps = getenv("SFDDFHT", default=default, path=path, multi=True)
        assert len(ps) == 2
        assert isinstance(ps[0], Path)
        assert ps[0] == Path("sub/asdf")
        assert isinstance(ps[1], Path)
        assert ps[1] == Path("foo")
        ps = getenv("SFDDFHT", default=default, path=path, multi=True, back=True)
        assert len(ps) == 2
        assert isinstance(ps[0], Path)
        assert ps[0] == Path("../sub/asdf")
        assert isinstance(ps[1], Path)
        assert ps[1] == Path("../foo")


def test_loadns_py1(path_tmp):
    path_foo = path_tmp / "foo.py"
    with open(path_foo, "w", encoding="utf-8", newline="\n") as fh:
        print("a = 10", file=fh)
    ns = loadns(path_foo)
    assert ns.a == 10


def test_loadns_py2(path_tmp):
    path_foo = path_tmp / "foo.py"
    with open(path_foo, "w", encoding="utf-8", newline="\n") as fh:
        print("a = 10", file=fh)
    path_bar = path_tmp / "bar.py"
    with open(path_bar, "w", encoding="utf-8", newline="\n") as fh:
        print("from foo import a", file=fh)
    ns = loadns(path_bar)
    assert ns.a == 10


def test_loadns_py_path(monkeypatch, path_tmp):
    """A relative `Path` is relative to the directory of the variables file."""
    (path_tmp / "sub").makedirs()
    (path_tmp / "out").makedirs()
    with open(path_tmp / "sub/foo.py", "w", encoding="utf-8", newline="\n") as fh:
        print("from path import Path", file=fh)
        print("a = Path('data.txt')", file=fh)
    monkeypatch.chdir(path_tmp)
    assert loadns("sub/foo.py").a == "sub/data.txt"
    assert loadns("sub/foo.py", dir_out="out").a == "../sub/data.txt"


def test_loadns_py_getenv_back(monkeypatch, path_tmp):
    """A path from `getenv(back=True)` in a variables file refers to the right location."""
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    (path_tmp / "sub").makedirs()
    with open(path_tmp / "vars.py", "w", encoding="utf-8", newline="\n") as fh:
        print("from stepup.core.api import getenv", file=fh)
        print("a = getenv('STEPUP_LOADNS_PUBLIC', back=True)", file=fh)
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.setenv("STEPUP_LOADNS_PUBLIC", "public/")
    monkeypatch.chdir(path_tmp / "sub")
    assert loadns("../vars.py").a == "../public"


def test_loadns_json(path_tmp, monkeypatch):
    path_foo = path_tmp / "foo.json"
    with open(path_foo, "w", encoding="utf-8", newline="\n") as fh:
        print('{"a": 10}', file=fh)
    monkeypatch.setenv("STEPUP_LOADNS_JSON_FOO", "foo")
    ns = loadns(path_tmp / "${STEPUP_LOADNS_JSON_FOO}.json")
    assert ns.a == 10


@pytest.mark.parametrize("module", ["stepup.core.api", "stepup.core.call"])
def test_import_without_yaml(module):
    """Plans and steps import PyYAML only when they read or write a YAML file."""
    code = f"import sys, {module}; sys.exit('yaml' in sys.modules)"
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.fixture
def no_cached_rpc_client(monkeypatch):
    """Discard the RPC client that other tests may have cached, and the one created here."""
    monkeypatch.delenv("STEPUP_DIRECTOR_SOCKET", raising=False)
    api._get_cached_rpc_client.cache_clear()
    yield
    api._get_cached_rpc_client.cache_clear()


def test_get_rpc_client_no_socket(no_cached_rpc_client):
    client = get_rpc_client()
    assert isinstance(client, DummySyncRPCClient)


def test_get_rpc_client_explicit_none(no_cached_rpc_client):
    client = get_rpc_client(path=None)
    assert isinstance(client, DummySyncRPCClient)


def test_get_rpc_client_invalid_socket(no_cached_rpc_client):
    with pytest.raises(RuntimeError, match="director process"):
        get_rpc_client(path=DIRECTOR_SOCKET_SENTINEL)


def test_get_rpc_client_is_created_once(no_cached_rpc_client):
    """The client is created upon first use, so that importing `api` does not connect."""
    assert api._get_cached_rpc_client.cache_info().currsize == 0
    assert get_rpc_client() is get_rpc_client()
    assert api._get_cached_rpc_client.cache_info().currsize == 1


def test_getenv_pathlib_default(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.delenv("SFDDFHT", raising=False)
    value = getenv("SFDDFHT", default=pathlib.PurePath("sub/asdf"), path=True)
    assert isinstance(value, Path)
    assert value == Path("sub/asdf")


def test_loadns_pathlib(path_tmp):
    path_foo = path_tmp / "foo.json"
    with open(path_foo, "w", encoding="utf-8", newline="\n") as fh:
        print('{"a": 10}', file=fh)
    ns = loadns(pathlib.Path(path_foo))
    assert ns.a == 10


def test_loadns_amend_before_read(monkeypatch, amend_sub):
    """A file that is not built yet defers the step instead of failing to open."""
    monkeypatch.setattr(api, "_get_cached_rpc_client", _NotFoundAmendClient)
    with pytest.raises(InputNotFoundError):
        loadns("missing.json")


def test_loadns_dumpns_suffix_any_case(path_tmp):
    """The format of a variables file is recognized by its extension in any case."""
    dumpns(path_tmp / "a.JSON", {"a": 10})
    dumpns(path_tmp / "b.Yml", {"b": 20})
    (path_tmp / "c.TOML").write_text("c = 30\n", encoding="utf-8")
    (path_tmp / "d.PY").write_text("d = 40\n", encoding="utf-8")
    paths = [path_tmp / name for name in ("a.JSON", "b.Yml", "c.TOML", "d.PY")]
    assert vars(loadns(*paths)) == {"a": 10, "b": 20, "c": 30, "d": 40}


def test_loadns_unsupported_not_amended(amend_sub):
    """All extensions are checked before any file is amended or read."""
    with pytest.raises(PathError, match=r"`paths_variables` must have the extension"):
        loadns("missing.json", "a.txt")
    assert amend_sub.calls == []


def test_dumpns_unsupported_not_amended(amend_sub):
    with pytest.raises(PathError, match=r"`path` must have the extension .* got a\.txt"):
        dumpns("a.txt", {"a": 10})
    assert amend_sub.calls == []


def test_copy_to_itself():
    message = r"^`dst` must give an output path other than .* got \./a\.txt\.$"
    with pytest.raises(PathError, match=message):
        copy("a.txt", "./a.txt")


@pytest.mark.parametrize(
    ("command", "exe"),
    [
        # A slash in the assignment value must not be mistaken for a relative executable.
        ("MATPLOTLIBRC=../matplotlibrc python3 -W ignore script.py", None),
        # The real relative executable after the assignment is still detected.
        ("MATPLOTLIBRC=../matplotlibrc ./script.py", "./script.py"),
    ],
)
def test_prepare_run_command_shell_env_assignment_with_slash_value(command, exe):
    # Regression test: with shell=True, a leading `VAR=value` assignment must not be
    # mistaken for a relative executable, even when `value` contains a `/`.
    out_command, out_exe, env_overrides = _prepare_run_command(
        command, shell=True, need_relative_exe=False
    )
    assert out_command == command
    assert out_exe == exe
    assert env_overrides is None


@pytest.mark.parametrize("shell", [True, False])
def test_prepare_run_command_unbalanced_quotes(shell):
    # Regression test: unparsable shell-quoting must raise a clear ValueError,
    # not propagate a bare shlex exception or silently fall back to whitespace-splitting.
    with pytest.raises(ValueError, match="`command` must be valid POSIX shell syntax"):
        _prepare_run_command(
            './script.py --title="Unbalanced', shell=shell, need_relative_exe=False
        )


def test_step_env_overrides_overlap_with_env():
    with pytest.raises(ValueError, match="`env` and `env_overrides` must not share a variable"):
        step("./script.py", env=["FOO"], env_overrides={"FOO": "bar"})


def test_step_env_overrides_reserved_name():
    with pytest.raises(ValueError, match="must not override a variable set by StepUp"):
        step("./script.py", env_overrides={"STEPUP_JOB_I": "1"})


def test_step_negative_duration():
    with pytest.raises(ValueError, match="`duration` must be"):
        step("./script.py", duration=-1.0)


def test_step_nan_duration():
    with pytest.raises(ValueError, match="`duration` must be"):
        step("./script.py", duration=float("nan"))


def test_step_inf_duration():
    with pytest.raises(ValueError, match="`duration` must be"):
        step("./script.py", duration=float("inf"))


def test_step_bool_duration():
    with pytest.raises(ValueError, match="`duration` must be"):
        step("./script.py", duration=True)


def test_step_bool_resource_quantity():
    with pytest.raises(ValueError, match=r"`resources\['gpu'\]` must be"):
        step("./script.py", resources={"gpu": True})


def test_step_resources_wrong_type():
    with pytest.raises(StepUpError, match="`resources` must be"):
        step("./script.py", resources=["gpu"])


@pytest.fixture
def captured_step_kwargs(monkeypatch):
    """Mock `stepup.core.api.step` and return the kwargs of its last call."""
    calls = []

    def mock_step(command, **kwargs):
        calls.append({"command": command, **kwargs})

    monkeypatch.setattr("stepup.core.api.step", mock_step)
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    return calls


def test_run_forwards_duration(captured_step_kwargs):
    run("echo hello", duration=3.5)
    assert captured_step_kwargs[-1]["duration"] == 3.5


def test_plan_forwards_duration(captured_step_kwargs):
    plan("./plan.py", duration=3.5)
    assert captured_step_kwargs[-1]["duration"] == 3.5


def test_copy_forwards_duration(captured_step_kwargs):
    copy("a.txt", "b.txt", duration=3.5)
    assert captured_step_kwargs[-1]["duration"] == 3.5


def test_script_forwards_duration(captured_step_kwargs):
    script("./script.py", duration=3.5)
    assert captured_step_kwargs[-1]["duration"] == 3.5


def test_script_step_info_extension(captured_step_kwargs):
    with pytest.raises(PathError, match=r"`step_info` must have the extension `\.json`"):
        script("./script.py", step_info="info.txt")
    assert captured_step_kwargs == []


def test_render_jinja_forwards_duration(captured_step_kwargs):
    render_jinja("template.txt", {"x": 1}, "out.txt", duration=3.5)
    assert captured_step_kwargs[-1]["duration"] == 3.5


@pytest.mark.parametrize(
    ("args", "match"),
    [
        ((1, {"a": 1}, "out.txt"), "`template` must be a path"),
        (("doc.tex", {"a": 1}, 1), "`dest` must be a path"),
        (("doc.tex", 1, "out.txt"), "`variables` must be paths or dictionaries"),
    ],
)
def test_render_jinja_wrong_type(args, match):
    with pytest.raises(StepUpError, match=match):
        render_jinja(*args)


@pytest.mark.parametrize(
    ("variables", "match"),
    [
        ({1: 2}, "keys of `variables` must be strings, got 1"),
        ({"x": object()}, "values of `variables` must be serializable to JSON, got <object"),
    ],
)
def test_render_jinja_invalid_variables(captured_step_kwargs, variables, match):
    with pytest.raises(StepUpError, match=match):
        render_jinja("t.txt", variables, "o.txt")
    assert captured_step_kwargs == []


def test_render_jinja_too_few_args():
    with pytest.raises(TypeError, match="At least two positional arguments"):
        render_jinja("doc.tex")


@pytest.mark.parametrize("args", [("t.txt", "o.txt"), ("t.txt", {}, "o.txt")])
def test_render_jinja_without_variables(captured_step_kwargs, args):
    render_jinja(*args)
    assert captured_step_kwargs[-1]["command"] == "sc-render-jinja t.txt o.txt"
    assert captured_step_kwargs[-1]["inp"] == ["t.txt"]
    parsed = parse_command(captured_step_kwargs[-1]["command"])
    assert parsed.variables == []
    assert parsed.json is None
    assert parsed.path_out == captured_step_kwargs[-1]["out"]


def test_render_jinja_variables_unsupported_extension(captured_step_kwargs):
    message = (
        r"`variables` must have the extension `\.json`, `\.toml`, `\.yaml`, `\.yml` or `\.py`, "
        r"got v\.csv\."
    )
    with pytest.raises(PathError, match=message):
        render_jinja("t.txt", "a.json", "v.csv", "o.txt")
    assert captured_step_kwargs == []


def test_render_jinja_variables_extension_after_substitution(monkeypatch, captured_step_kwargs):
    monkeypatch.setenv("VARS", "v.csv")
    with pytest.raises(PathError, match=r"`variables` .* got v\.csv\."):
        render_jinja("t.txt", "${VARS}", "o.txt")
    assert captured_step_kwargs == []


def test_render_jinja_variables_extension_any_case(captured_step_kwargs):
    render_jinja("t.txt", "a.JSON", "b.Yml", "c.TOML", "d.PY", "o.txt")
    assert captured_step_kwargs[-1]["inp"] == ["t.txt", "a.JSON", "b.Yml", "c.TOML", "d.PY"]
    parsed = parse_command(captured_step_kwargs[-1]["command"])
    assert parsed.variables == ["a.JSON", "b.Yml", "c.TOML", "d.PY"]


@pytest.mark.parametrize(
    "args",
    [
        ("t.txt", "v.json", "v.json"),
        ("t.txt", "V.json", "./v.JSON"),
        ("v.json", "sub/v.json", "sub/"),
    ],
)
def test_render_jinja_dest_is_variables(captured_step_kwargs, args):
    with pytest.raises(PathError, match=r"^`dest` must give an output path other than the input"):
        render_jinja(*args)
    assert captured_step_kwargs == []


@pytest.mark.parametrize("mode", ["auto", "plain", "latex"])
def test_render_jinja_round_trip(captured_step_kwargs, mode):
    variables = {"title": "Spam & 'eggs'", "n": 2}
    render_jinja("my template.txt", "v 1.json", variables, "out dir/", mode=mode)
    kwargs = captured_step_kwargs[-1]
    parsed = parse_command(kwargs["command"])
    assert [parsed.template, *parsed.variables] == kwargs["inp"]
    assert parsed.path_out == kwargs["out"] == "out dir/my template.txt"
    assert parsed.mode == mode
    assert parsed.json == variables


@pytest.mark.parametrize(
    ("args", "path_out", "env"),
    [
        (("${SRC}", {"a": 1}, "out/"), "out/doc.tex", {"SRC"}),
        (("doc.tex", {"a": 1}, "${OUT}"), "out/doc.tex", {"OUT"}),
        (("${SRC}", "${VARS}", {"a": 1}, "${OUT}"), "out/doc.tex", {"SRC", "VARS", "OUT"}),
        (("${SRC}", "${VARS}", "${DST}"), "out/report.tex", {"SRC", "VARS", "DST"}),
    ],
)
def test_render_jinja_env_vars(monkeypatch, args, path_out, env):
    """The variables are substituted before the output path is derived."""
    step_calls = []
    amend_calls = []
    monkeypatch.setattr(
        "stepup.core.api.step", lambda command, **kwargs: step_calls.append((command, kwargs))
    )
    monkeypatch.setattr("stepup.core.api.amend", lambda **kwargs: amend_calls.append(kwargs))
    monkeypatch.setenv("SRC", "doc.tex")
    monkeypatch.setenv("VARS", "vars.py")
    monkeypatch.setenv("OUT", "out/")
    monkeypatch.setenv("DST", "out/report.tex")
    render_jinja(*args)
    assert len(step_calls) == 1
    command, kwargs = step_calls[0]
    paths_inp = ["doc.tex", "vars.py"] if "VARS" in env else ["doc.tex"]
    words = ["sc-render-jinja", *paths_inp, path_out]
    if any(isinstance(arg, dict) for arg in args):
        words.append("""--json='{"a": 1}'""")
    assert command == " ".join(words)
    assert kwargs["inp"] == paths_inp
    assert kwargs["out"] == path_out
    assert amend_calls == [{"env": env}]
    parsed = parse_command(command)
    assert [parsed.template, *parsed.variables] == paths_inp
    assert parsed.path_out == path_out


def test_shq_single(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    assert shq("a.txt") == "a.txt"
    assert shq("a b.txt") == "'a b.txt'"


def test_shq_multi(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    assert shq(["a.txt", "b.txt"]) == "a.txt b.txt"
    assert shq([]) == ""


def test_shq_env_var(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setenv("MYVAR", "sub")
    assert shq("${MYVAR}/a.txt") == "sub/a.txt"


BACKSLASH_COMMAND = r'printf "a\nb\n" | grep "\." > out.txt'


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("as_callable", [False, True])
def test_run_keeps_backslashes_in_command(captured_step_kwargs, monkeypatch, platform, as_callable):
    """A backslash in a command is part of the command, not a path separator, also on Windows."""
    monkeypatch.setattr(sys, "platform", platform)
    run((lambda: BACKSLASH_COMMAND) if as_callable else BACKSLASH_COMMAND, shell=True)
    assert captured_step_kwargs[-1]["command"] == BACKSLASH_COMMAND


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_plan_keeps_backslashes_in_command(captured_step_kwargs, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    plan(r"./plan.py --sep '\t'")
    assert captured_step_kwargs[-1]["command"] == r"./plan.py --sep '\t'"
    assert captured_step_kwargs[-1]["inp"] == ["./plan.py"]


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("as_callable", [False, True])
def test_step_keeps_backslashes_in_command(monkeypatch, platform, as_callable):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setattr(sys, "platform", platform)
    info = step((lambda: BACKSLASH_COMMAND) if as_callable else BACKSLASH_COMMAND, shell=True)
    assert info.command == BACKSLASH_COMMAND


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_call_keeps_backslashes_in_arguments(monkeypatch, platform):
    """The JSON of the arguments escapes a line break as a backslash and an `n`."""
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setattr(sys, "platform", platform)
    info = call("./f.py", "main", text="a\nb")
    assert r'"text": "a\nb"' in info.command


def test_run_converts_path_object_command(captured_step_kwargs, monkeypatch):
    """A path object as command is a path, whose backslashes are separators on Windows."""
    monkeypatch.setattr(sys, "platform", "win32")
    run(pathlib.PureWindowsPath(r"sub\script.py"))
    assert captured_step_kwargs[-1]["command"] == "sub/script.py"
    assert captured_step_kwargs[-1]["inp"] == ["sub/script.py"]


def test_command_callable_step_out(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    info = step(lambda out: f"./gen.py {shq(out)}", out=["a.txt", "b.txt"])
    assert info.command == "./gen.py a.txt b.txt"
    assert info.out == ["a.txt", "b.txt"]


def test_command_callable_step_all_params(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    info = step(
        lambda inp, out, vol: f"./gen.py {shq(inp)} {shq(out)} --log {shq(vol)}",
        inp=["in put.txt"],
        out=["a.txt"],
        vol=["gen.log"],
    )
    assert info.command == "./gen.py 'in put.txt' a.txt --log gen.log"
    assert info.inp == ["in put.txt"]
    assert info.out == ["a.txt"]
    assert info.vol == ["gen.log"]


def test_command_callable_step_no_params(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    info = step(lambda: "echo hello")
    assert info.command == "echo hello"


def test_command_callable_step_env_var(monkeypatch):
    """One substitution feeds both the command text and the declared paths."""
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setenv("MYVAR", "sub")
    info = step(lambda out: f"./gen.py {shq(out)}", out=["${MYVAR}/a.txt"])
    assert info.command == "./gen.py sub/a.txt"
    assert info.out == ["sub/a.txt"]


def test_command_callable_run_excludes_exe(captured_step_kwargs):
    """The callable's `inp` never holds the executable that `run()` detects in the command.

    The executable is derived from the command text, which does not exist yet when the
    callable is called. It is also what one wants: the executable already appears as the
    first word of the command the callable writes.
    """
    seen = []

    def make_command(inp):
        seen.append(list(inp))
        return f"./script.py {shq(inp)}"

    run(make_command, inp="data.csv")
    assert seen == [[Path("data.csv")]]
    assert captured_step_kwargs[-1]["command"] == "./script.py data.csv"
    assert captured_step_kwargs[-1]["inp"] == ["./script.py", "data.csv"]


def test_command_callable_plan_exe(captured_step_kwargs):
    seen = []

    def make_command(inp):
        seen.append(list(inp))
        return f"./plan.py {shq(inp)}"

    plan(make_command, inp="config.toml")
    assert seen == [[Path("config.toml")]]
    assert captured_step_kwargs[-1]["command"] == "./plan.py config.toml"
    assert captured_step_kwargs[-1]["inp"] == ["./plan.py", "config.toml"]


def test_command_callable_plan_without_exe_raises(captured_step_kwargs):
    """The error message shows the resolved command, not a `<lambda>` repr."""
    with pytest.raises(PathError, match=re.escape("echo a.txt")):
        plan(lambda out: f"echo {shq(out)}", out="a.txt")
    assert len(captured_step_kwargs) == 0


def test_command_callable_run_env_overrides(captured_step_kwargs):
    run(lambda out: f"OMP_NUM_THREADS=4 ./gen.py {shq(out)}", out="a.txt")
    assert captured_step_kwargs[-1]["command"] == "./gen.py a.txt"
    assert captured_step_kwargs[-1]["env_overrides"] == {"OMP_NUM_THREADS": "4"}
    assert captured_step_kwargs[-1]["inp"] == ["./gen.py"]


def _positional_only_command(inp, /):
    return f"./gen.py {shq(inp)}"


@pytest.mark.parametrize(
    "command",
    [
        lambda foo: "x",
        lambda *args: "x",
        lambda **kwargs: "x",
        _positional_only_command,
    ],
)
def test_command_callable_invalid_signature(monkeypatch, command):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    with pytest.raises(StepUpError):
        step(command, inp="a.txt")


def test_command_callable_generator_inp(captured_step_kwargs):
    """A single-use iterable must not be exhausted by the callable resolution pass."""
    run(lambda inp: f"./gen.py {shq(inp)}", inp=(p for p in ["a.txt", "b.txt"]))
    assert captured_step_kwargs[-1]["command"] == "./gen.py a.txt b.txt"
    assert captured_step_kwargs[-1]["inp"] == ["./gen.py", "a.txt", "b.txt"]


def test_command_callable_empty(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    with pytest.raises(StepUpError, match="must not be empty"):
        step(lambda: "   ")


def test_amend_raises_while_holding(monkeypatch):
    """The hold() guard is blanket: it fires for any non-trivial `amend()` call made while
    holding, even one that would have resolved instantly and harmlessly. It does not need
    the director/DB, since it is purely a same-process fact tracked by `_HOLD_STATE.holding`.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    with pytest.raises(AmendWhileHoldingError):
        amend(inp="some/already_resolved.txt")


def test_amend_noop_does_not_raise_while_holding(monkeypatch):
    """An `amend()` call with nothing to amend must not trip the hold() guard.

    `launch/`/`render_jinja.py` call `amend(inp=get_local_import_paths())` unconditionally
    after a Python step runs, and that list can be empty. If such a no-op call tripped the
    guard, an unrelated held step could fail through no fault of its own code.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    amend()


def test_amend_inp_with_out_and_vol_still_raises_while_holding(monkeypatch):
    """A non-empty `inp` still trips the guard even when combined with `out`/`vol`: `inp` is
    the only argument whose producer could plausibly be a step held back by the same
    `hold()` block.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    with pytest.raises(AmendWhileHoldingError):
        amend(
            inp="some/already_resolved.txt",
            out="some/new_output.txt",
            vol="some/new_volatile.txt",
        )


def test_amend_env_only_does_not_raise_while_holding(monkeypatch):
    """An `env`-only amend can never depend on a held-back step's output, so it must remain
    allowed inside a `hold()` block. This is what makes `getenv()` inside `hold()` safe.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    amend(env="SOME_HOLD_TEST_VAR")


def test_amend_out_only_does_not_raise_while_holding(monkeypatch):
    """An `out`-only amend declares a file the calling step itself produces, so it can never
    depend on a held-back step. This is what makes `dumpns()` inside `hold()` safe.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    amend(out="some/new_output.txt")


def test_amend_vol_only_does_not_raise_while_holding(monkeypatch):
    """A `vol`-only amend, like `out`, declares a file the calling step itself produces."""
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    amend(vol="some/new_volatile.txt")


def test_getenv_does_not_raise_while_holding(monkeypatch):
    """`getenv()` calls `amend(env=...)` internally.

    It must keep working inside a `hold()` block, since it is exactly the kind of call the
    `hold()` docstring's "batch of `run()`/`step()` calls" use case expects to work.
    """
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    monkeypatch.setenv("SOME_HOLD_TEST_VAR", "1")
    assert getenv("SOME_HOLD_TEST_VAR") == "1"


def test_dumpns_does_not_raise_while_holding(path_tmp, monkeypatch):
    """`dumpns()` calls `amend(out=...)` internally and must keep working while holding."""
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    path_out = path_tmp / "held.json"
    dumpns(path_out, {"a": 1})
    assert path_out.exists()


class _ReleaseFailsClient(DummySyncRPCClient):
    """A dummy RPC client whose `release_dispatch` call raises, to simulate an RPC failure."""

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "release_dispatch":
            raise RuntimeError("simulated release() RPC failure")
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


def test_hold_release_success_decrements_holding(monkeypatch):
    """The happy path: `release()` succeeds, so `_HOLD_STATE.holding` returns to its
    pre-block value once the `with hold():` block exits.
    """
    monkeypatch.setattr(api._HOLD_STATE, "holding", 0)
    with hold():
        assert api._HOLD_STATE.holding == 1
    assert api._HOLD_STATE.holding == 0


def test_hold_release_failure_alone_propagates_and_stays_held(monkeypatch):
    """A `release()` RPC failure with no other exception in flight must still raise:
    a release failure on its own is a real error and must not be silently swallowed.

    `_HOLD_STATE.holding` must not be decremented, since the release was never confirmed:
    `amend()`'s guard must stay fail-closed to avoid reintroducing the deadlock risk it
    exists to prevent.
    """
    monkeypatch.setattr(api._HOLD_STATE, "holding", 0)
    client = _ReleaseFailsClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    with pytest.raises(RuntimeError, match="simulated release"), hold():
        pass
    assert api._HOLD_STATE.holding == 1


def test_hold_genuine_exception_not_masked_by_release_failure(monkeypatch, caplog):
    """If code inside `with hold():` raises and `release()` then also fails while unwinding,
    the caller must see the original exception, not the release failure. The release failure
    is logged instead of silently dropped.
    """
    monkeypatch.setattr(api._HOLD_STATE, "holding", 0)
    client = _ReleaseFailsClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    with (
        caplog.at_level(logging.WARNING, logger="stepup.core.api"),
        pytest.raises(ValueError, match="boom"),
        hold(),
    ):
        raise ValueError("boom")
    assert api._HOLD_STATE.holding == 1
    assert any("release" in record.message for record in caplog.records)


def test_check_inp_paths_splits_files_and_dirs(path_tmp):
    path_foo = path_tmp / "foo.txt"
    path_foo.write_text("content", encoding="utf-8")
    path_sub = path_tmp / "sub"
    path_sub.mkdir()
    file_paths, dir_paths = api._check_inp_paths([path_foo, path_sub], "inp")
    assert file_paths == [path_foo]
    assert dir_paths == [path_sub]


def test_check_inp_paths_missing(path_tmp):
    path_missing = path_tmp / "missing.txt"
    with pytest.raises(PathError, match=r"^`inp` must refer to existing paths, got "):
        api._check_inp_paths([path_missing], "inp")


def test_check_no_directories_rejects_dir(path_tmp):
    """Directories are rejected by `_check_no_directories()`, not by `_check_inp_paths()`."""
    with pytest.raises(PathError, match=r"^`inp` must not contain a directory, got "):
        api._check_no_directories([path_tmp], "inp")
    with pytest.raises(PathError, match=r"^`out` must not contain a directory, got sub/\.$"):
        api._check_no_directories([Path("sub/")], "out")


@attrs.define
class _CaptureNglobClient(DummySyncRPCClient):
    """A dummy RPC client that records the arguments of the `register_glob` call."""

    calls: list = attrs.field(factory=list)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "register_glob":
            self.calls.append(args)
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


def test_glob_dir_pattern_keeps_trailing_slash(path_tmp, monkeypatch):
    """A directory pattern's trailing separator must survive `subs_env_vars()` + `normpath()`.

    `Path("src/*/").normpath()` strips the trailing slash. If that normalization happens
    before the affixes are captured, `glob()` sends the director a file pattern (`src/*`)
    instead of a directory pattern (`src/*/`), so it silently matches files too.
    """
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src" / "sub").makedirs()
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureNglobClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    glob("src/*/")
    assert len(client.calls) == 1
    tr_pattern = client.calls[0][1]
    assert tr_pattern == "src/*/"


def test_glob_sends_no_dir_paths(path_tmp, monkeypatch):
    """`glob()`'s RPC payload is a pure query: job_i, pattern, subs, matches -- no dir_paths."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src").makedirs()
    (path_tmp / "src" / "a.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureNglobClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    glob("src/*.txt")
    assert len(client.calls) == 1
    # job_i, pattern, subs, matches -- 3 arguments after job_i, no dir_paths.
    assert len(client.calls[0]) == 4


@attrs.define
class _CaptureCallOrderClient(DummySyncRPCClient):
    """A dummy RPC client that records the arguments of each RPC call."""

    calls: list = attrs.field(factory=list)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        self.calls.append((name, args))
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


@pytest.mark.parametrize("order", [("src/", "src/foo.txt"), ("src/foo.txt", "src/")])
def test_static_tree_before_file_regardless_of_argument_order(path_tmp, monkeypatch, order):
    """Within one `static()` call, the tree must reach the director before any file it contains.

    Otherwise the director would see `src/foo.txt` declared before the tree `src/` exists,
    which it rejects, even though the tree was named in the same `static()` call.
    The client only groups and sorts the paths into `tree_paths` and `file_paths`;
    the director is what enforces the ordering, inside a single transaction.
    """
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src").mkdir()
    (path_tmp / "src" / "foo.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureCallOrderClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static(*order)
    assert len(client.calls) == 1
    name, args = client.calls[0]
    assert name == "declare_static"
    _job_i, tree_paths, file_paths, patterns = args
    assert tree_paths == ["src"]
    assert file_paths == ["src/foo.txt"]
    assert patterns == []


@attrs.define
class _CaptureStaticClient(DummySyncRPCClient):
    """A dummy RPC client that records the arguments of the `declare_static` call."""

    calls: list = attrs.field(factory=list)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "declare_static":
            self.calls.append(args)
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


def test_static_pattern_splits_files_and_dirs(path_tmp, monkeypatch):
    """A directory match in a `static()` pattern goes to `tree_paths`.

    A file match goes to `file_paths`.
    """
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src" / "sub").makedirs()
    (path_tmp / "src" / "foo.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("src/*")
    assert len(client.calls) == 1
    _job_i, tree_paths, file_paths, _patterns = client.calls[0]
    assert tree_paths == ["src/sub"]
    assert file_paths == ["src/foo.txt"]


def test_static_pattern_registers_pattern_with_matches(path_tmp, monkeypatch):
    """`static()` registers a pattern together with its matches, not just the matches."""
    monkeypatch.chdir(path_tmp)
    path_tmp.joinpath("src").mkdir()
    (path_tmp / "src" / "a.txt").write_text("content", encoding="utf-8")
    (path_tmp / "src" / "b.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("src/*.txt")
    assert len(client.calls) == 1
    _job_i, _tree_paths, file_paths, patterns = client.calls[0]
    assert file_paths == ["src/a.txt", "src/b.txt"]
    assert patterns == [("src/*.txt", ["src/a.txt", "src/b.txt"])]
    assert "src/*.txt" not in file_paths


def test_static_dir_pattern_keeps_trailing_slash(path_tmp, monkeypatch):
    """A directory pattern's trailing separator must survive substitution and normalization.

    Mirrors `test_glob_dir_pattern_keeps_trailing_slash` for `static()`:
    both the registered pattern and its matches keep the trailing separator.
    """
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src" / "sub").makedirs()
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("src/*/")
    assert len(client.calls) == 1
    _job_i, tree_paths, _file_paths, patterns = client.calls[0]
    assert tree_paths == ["src/sub"]
    assert patterns == [("src/*/", ["src/sub/"])]


def test_static_empty_pattern_still_registered(path_tmp, monkeypatch):
    """A pattern with zero matches is still registered, so a later run can react to a new match."""
    monkeypatch.chdir(path_tmp)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("nothing*.txt")
    assert len(client.calls) == 1
    _job_i, tree_paths, file_paths, patterns = client.calls[0]
    assert tree_paths == []
    assert file_paths == []
    assert patterns == [("nothing*.txt", [])]


def test_static_no_arguments_makes_no_call(path_tmp, monkeypatch):
    """`static()` with nothing to declare makes no RPC call at all."""
    monkeypatch.chdir(path_tmp)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static()
    static([])
    assert len(client.calls) == 0


def test_static_named_wildcard_pattern(path_tmp, monkeypatch):
    """A named wildcard in a `static()` pattern is registered verbatim, with no `subs`."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "f1.txt").write_text("content", encoding="utf-8")
    (path_tmp / "f2.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("f${*i}.txt")
    assert len(client.calls) == 1
    _job_i, _tree_paths, file_paths, patterns = client.calls[0]
    assert file_paths == ["f1.txt", "f2.txt"]
    assert patterns == [("f${*i}.txt", ["f1.txt", "f2.txt"])]


def test_static_named_wildcard_consistency(path_tmp, monkeypatch):
    """A named wildcard still constrains its occurrences to match the same substring."""
    monkeypatch.chdir(path_tmp)
    path_tmp.joinpath("a").mkdir()
    path_tmp.joinpath("b").mkdir()
    (path_tmp / "a" / "a.txt").write_text("content", encoding="utf-8")
    (path_tmp / "b" / "c.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("${*n}/${*n}.txt")
    assert len(client.calls) == 1
    _job_i, _tree_paths, file_paths, _patterns = client.calls[0]
    assert file_paths == ["a/a.txt"]


@pytest.mark.parametrize("pattern", ["src/**", "**", "${*name}/**"])
def test_static_recursive_wildcard_rejected(path_tmp, monkeypatch, pattern):
    """A trailing recursive `**` wildcard is rejected before any globbing,

    even over a nonexistent path.
    """
    monkeypatch.chdir(path_tmp)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    with pytest.raises(PathError, match="recursive"):
        static(pattern)
    assert len(client.calls) == 0


def test_static_accepts_middle_recursive_wildcard(path_tmp, monkeypatch):
    """A `**` that is not the final path component is accepted and expanded eagerly."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src" / "sub").makedirs()
    (path_tmp / "src" / "a.c").write_text("content", encoding="utf-8")
    (path_tmp / "src" / "sub" / "b.c").write_text("content", encoding="utf-8")
    (path_tmp / "src" / "sub" / "c.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    result = static("src/**/*.c")
    assert result == ["src/a.c", "src/sub/b.c"]
    assert len(client.calls) == 1
    _job_i, tree_paths, file_paths, patterns = client.calls[0]
    assert tree_paths == []
    assert file_paths == ["src/a.c", "src/sub/b.c"]
    assert patterns == [("src/**/*.c", ["src/a.c", "src/sub/b.c"])]


def test_static_accepts_recursive_named_glob(path_tmp, monkeypatch):
    """A `NamedGlob` whose pattern is recursive is accepted: the scan already happened.

    The `**` rejection only applies to patterns `static()` expands itself.
    """
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src" / "sub").makedirs()
    (path_tmp / "src" / "sub" / "a.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    ng = NamedGlob("src/**")
    ng.glob()
    static(ng)
    assert len(client.calls) == 1


def test_static_returns_covered_paths(path_tmp, monkeypatch):
    """The return value lists every path this call covers, trees with a trailing slash."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "a.txt").write_text("content", encoding="utf-8")
    (path_tmp / "src").mkdir()
    (path_tmp / "data" / "sub").makedirs()
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    result = static("a.txt", "src/", "data/*")
    assert result == sorted(result)
    assert Path("src/") in result
    assert Path("data/sub/") in result
    assert Path("a.txt") in result


def test_static_accepts_named_glob(path_tmp, monkeypatch):
    """A `NamedGlob` argument contributes its matches without re-registering its pattern."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src").mkdir()
    (path_tmp / "src" / "a.txt").write_text("content", encoding="utf-8")
    (path_tmp / "src" / "b.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("STEPUP_JOB_I", "0")

    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    ng = NamedGlob("src/*.txt")
    ng.glob()
    static(ng)
    assert len(client.calls) == 1
    _job_i, _tree_paths, file_paths, patterns = client.calls[0]
    assert file_paths == ["src/a.txt", "src/b.txt"]
    assert patterns == []

    # Named-wildcard variant: `coerce_paths2` cannot flatten a `NamedGlob`'s iteration,
    # which is exactly the case `_iter_static_args` has to special-case.
    (path_tmp / "f1.txt").write_text("content", encoding="utf-8")
    client2 = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client2)
    ng_named = NamedGlob("f${*i}.txt")
    ng_named.glob()
    static(ng_named)
    assert len(client2.calls) == 1
    _job_i, _tree_paths, file_paths2, patterns2 = client2.calls[0]
    assert file_paths2 == ["f1.txt"]
    assert patterns2 == []

    # Nested form: a `NamedGlob` inside an iterable argument.
    client3 = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client3)
    static([ng])
    assert len(client3.calls) == 1
    _job_i, _tree_paths, file_paths3, patterns3 = client3.calls[0]
    assert file_paths3 == ["src/a.txt", "src/b.txt"]
    assert patterns3 == []


def test_static_env_var_in_pattern(path_tmp, monkeypatch):
    """An environment variable in a `static()` pattern is substituted before registration."""
    monkeypatch.chdir(path_tmp)
    (path_tmp / "src").mkdir()
    (path_tmp / "src" / "a.txt").write_text("content", encoding="utf-8")
    monkeypatch.setenv("DATA", "src")
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    client = _CaptureStaticClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    static("${DATA}/*.txt")
    assert len(client.calls) == 1
    _job_i, _tree_paths, file_paths, patterns = client.calls[0]
    assert file_paths == ["src/a.txt"]
    assert patterns == [("src/*.txt", ["src/a.txt"])]


def test_subs_env_vars_keeps_dest_trailing_slash(monkeypatch):
    """A destination directory's trailing slash must survive `subs_env_vars()`.

    Extension API functions substitute environment variables in a `dest` argument
    before handing it to `make_path_out()`,
    which needs the trailing slash to tell a destination directory from a destination file.
    """
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setenv("PUBLIC", "../../public-2025")
    with subs_env_vars() as subs_env:
        dest = subs_env("${PUBLIC}/hoorcolleges/")
    assert dest == "../../public-2025/hoorcolleges/"
    path_out = make_path_out("general/hoorcolleges/voorblad.typ", dest, ".pdf")
    assert path_out == "../../public-2025/hoorcolleges/voorblad.pdf"


def test_subs_env_vars_keeps_affixes_of_env_var(monkeypatch):
    """A trailing slash introduced by the environment variable itself is preserved too."""
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setenv("DEST", "./public/sub/")
    with subs_env_vars() as subs_env:
        assert subs_env("${DEST}") == "./public/sub/"


def test_subs_env_vars_here_root(monkeypatch, path_tmp):
    """`${HERE}` and `${ROOT}` are computed and are not environment dependencies."""
    amended = []
    monkeypatch.setattr("stepup.core.api.amend", lambda **kwargs: amended.append(kwargs))
    _chdir_work(monkeypatch, path_tmp)
    monkeypatch.setenv("HERE", "wrong")
    monkeypatch.setenv("ROOT", "wrong")
    monkeypatch.setenv("PUBLIC", "public/")
    with subs_env_vars() as subs_env:
        assert subs_env("${ROOT}/${PUBLIC}/${HERE}/") == "../public/work/"
    assert amended == [{"env": {"PUBLIC"}}]
    with subs_env_vars() as subs_env:
        assert subs_env("${ROOT}/data/") == "../data/"
    assert len(amended) == 1


def test_subs_env_vars_here_root_unset(monkeypatch, path_tmp):
    """`${HERE}` and `${ROOT}` can also be substituted outside a step."""
    _chdir_work(monkeypatch, path_tmp)
    monkeypatch.delenv("HERE", raising=False)
    monkeypatch.delenv("ROOT", raising=False)
    with subs_env_vars() as subs_env:
        assert subs_env("${ROOT}/${HERE}/file.txt") == "../work/file.txt"


def test_getenv_here_root(monkeypatch, path_tmp):
    """`getenv()` computes `HERE` and `ROOT` instead of reading them from the environment."""
    amended = []
    monkeypatch.setattr("stepup.core.api.amend", lambda **kwargs: amended.append(kwargs))
    _chdir_work(monkeypatch, path_tmp)
    monkeypatch.setenv("HERE", "wrong")
    monkeypatch.setenv("ROOT", "wrong")
    assert getenv("HERE") == "work"
    assert getenv("ROOT") == ".."
    assert getenv("ROOT", path=True) == Path("..")
    monkeypatch.setenv("DST", "../public/${HERE}")
    assert getenv("DST", path=True) == Path("../public/work")
    assert amended == [{"env": "DST"}]


@attrs.define
class _CaptureDefineStepClient(DummySyncRPCClient):
    """A dummy RPC client that records the arguments of the `define_step` call."""

    calls: list = attrs.field(factory=list)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "define_step":
            self.calls.append(args)
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


def test_step_here_root_for_workdir(monkeypatch, path_tmp):
    """`${HERE}` and `${ROOT}` in `inp`, `out` and `vol` refer to the step's `workdir`."""
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    client = _CaptureDefineStepClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    step_info = step(
        "python ${ROOT}/script.py",
        inp="${ROOT}/script.py",
        out="${ROOT}/${HERE}/out.txt",
        vol="${ROOT}/vol.txt",
        workdir="${HERE}/sub/",
        shell=True,
    )
    assert step_info.inp == ["../script.py"]
    assert step_info.out == ["out.txt"]
    assert step_info.vol == ["../vol.txt"]
    _job_i, _command, tr_inp, _env, tr_out, tr_vol, tr_workdir, *_ = client.calls[0]
    assert tr_inp == ["script.py"]
    assert tr_out == ["sub/out.txt"]
    assert tr_vol == ["vol.txt"]
    assert tr_workdir == "sub"


def test_step_removes_duplicate_spellings(monkeypatch, path_tmp):
    """Spellings of the same path collapse to one, both in the RPC and in the result."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    client = _CaptureDefineStepClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    step_info = step(
        "cat a.txt",
        inp=["a.txt", "./a.txt", "../sub/a.txt", "b.txt"],
        env=["FOO", "FOO"],
        out=["out.txt", "./out.txt"],
        vol=["vol.txt", "vol.txt"],
        workdir="sub",
    )
    assert step_info.inp == ["a.txt", "b.txt"]
    assert step_info.env == ["FOO"]
    assert step_info.out == ["out.txt"]
    assert step_info.vol == ["vol.txt"]
    _job_i, _command, tr_inp, tr_env, tr_out, tr_vol, tr_workdir, *_ = client.calls[0]
    assert tr_inp == ["sub/a.txt", "sub/b.txt"]
    assert tr_env == ["FOO"]
    assert tr_out == ["sub/out.txt"]
    assert tr_vol == ["sub/vol.txt"]
    assert tr_workdir == "sub"


def test_step_absolute_workdir(monkeypatch, path_tmp):
    """Relative paths of a step with an absolute `workdir` are sent relative to the root."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    client = _CaptureDefineStepClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    workdir = path_tmp / "sub"
    path_abs = workdir / "abs.txt"
    step_info = step(
        "cat b.txt", inp=["b.txt", path_abs], out="c.txt", vol="v.txt", workdir=workdir
    )
    assert step_info.inp == [path_abs, "b.txt"]
    assert step_info.out == ["c.txt"]
    assert step_info.vol == ["v.txt"]
    assert step_info.workdir == workdir
    _job_i, _command, tr_inp, _env, tr_out, tr_vol, tr_workdir, *_ = client.calls[0]
    assert tr_inp == [path_abs, "sub/b.txt"]
    assert tr_out == ["sub/c.txt"]
    assert tr_vol == ["sub/v.txt"]
    assert tr_workdir == workdir


@attrs.define
class _StepInfoClient(DummySyncRPCClient):
    """A dummy RPC client whose `get_step_info` returns a fixed declaration of a step."""

    declaration: tuple = attrs.field(kw_only=True)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "get_step_info":
            return self.declaration
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


@pytest.mark.parametrize(("cwd", "workdir"), [("sub", "."), ("sub/deep", ".."), (".", "sub")])
def test_get_info_relative_to_workdir(monkeypatch, path_tmp, cwd, workdir):
    """The paths are relative to the step's `workdir`, whatever the current directory."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    (path_tmp / "sub/deep").makedirs()
    monkeypatch.chdir(path_tmp / cwd)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    declaration = (
        "./script.py",
        ["a.txt", "sub/script.py"],
        ["FOO"],
        ["sub/out.txt"],
        ["sub/deep/vol.txt"],
        "sub",
    )
    client = _StepInfoClient(declaration=declaration)
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    info = get_info()
    assert info == StepInfo(
        "./script.py",
        inp=["../a.txt", "script.py"],
        env=["FOO"],
        out=["out.txt"],
        vol=["deep/vol.txt"],
        abs_workdir=path_tmp / "sub",
    )
    assert info.workdir == workdir


def test_get_info_outside_step(monkeypatch):
    monkeypatch.delenv("STEPUP_JOB_I", raising=False)
    monkeypatch.delenv("STEPUP_DIRECTOR_SOCKET", raising=False)
    with pytest.raises(StepUpError, match=r"get_info\(\) can only be called in a step"):
        get_info()


def test_get_info_absolute_workdir(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.setenv("STEPUP_JOB_I", "0")
    (path_tmp / "sub").makedirs()
    monkeypatch.chdir(path_tmp)
    declaration = ("./script.py", ["sub/script.py"], [], [], [], path_tmp / "sub")
    client = _StepInfoClient(declaration=declaration)
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    info = get_info()
    assert info.inp == ["script.py"]
    assert info.workdir == path_tmp / "sub"
    assert info.is_abs is True


@pytest.mark.requires_symlinks
def test_step_absolute_workdir_through_symlink(monkeypatch, path_tmp):
    """An absolute `workdir` spelled through the symbolic link of `STEPUP_ROOT` is recognized."""
    (path_tmp / "real/proj/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    root = path_tmp / "link/proj"
    monkeypatch.setenv("STEPUP_ROOT", root)
    monkeypatch.chdir(root)
    client = _CaptureDefineStepClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    step_info = step("cat a.txt", inp="a.txt", workdir=root / "sub")
    assert step_info.inp == ["a.txt"]
    assert step_info.workdir == root / "sub"
    _job_i, _command, tr_inp, _env, _out, _vol, tr_workdir, *_ = client.calls[0]
    assert tr_inp == ["sub/a.txt"]
    assert tr_workdir == root / "sub"


def test_run_callable_here_root_for_workdir(monkeypatch, path_tmp, captured_step_kwargs):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    run(lambda inp: f"cat {shq(inp)}", inp="${ROOT}/a.txt", workdir="sub")
    assert captured_step_kwargs[-1]["command"] == "cat ../a.txt"


def test_call_here_root_for_workdir(monkeypatch, path_tmp, captured_step_kwargs):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    monkeypatch.chdir(path_tmp)
    call("./f.py", "main", inp="${ROOT}/a.txt", workdir="sub")
    assert captured_step_kwargs[-1]["inp"] == ["./f.py", "../a.txt"]
    assert '"inp": ["../a.txt"]' in captured_step_kwargs[-1]["command"]


def test_subs_env_vars_normalizes_interior():
    """The interior of a path is still normalized, only the affixes are kept."""
    with subs_env_vars() as subs_env:
        assert subs_env("./sub/./nested/../file.txt") == "./sub/file.txt"
        assert subs_env(None) is None


def test_step_rejects_dir_inp_spelled_with_trailing_slash():
    """A directory input is rejected on its spelling, also when it does not exist yet."""
    with pytest.raises(PathError, match=r"^`inp` must not contain a directory, got missing/\.$"):
        step("cat missing/", inp="missing/")


@attrs.define
class _CaptureAmendClient(DummySyncRPCClient):
    """A dummy RPC client that records the arguments of the `amend_step` call."""

    calls: list = attrs.field(factory=list)

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        if name == "amend_step":
            self.calls.append(args)
            return True
        return super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)


@pytest.fixture
def define_step_client(monkeypatch):
    monkeypatch.setattr("stepup.core.api.amend", noop_amend)
    client = _CaptureDefineStepClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    return client


@pytest.fixture
def amend_step_client(monkeypatch):
    monkeypatch.setattr(api, "_AMEND_HISTORY", api.AmendTracker())
    monkeypatch.setattr(api, "_AMEND_TRACKERS", [])
    monkeypatch.setattr(api, "get_job_i", lambda: 1)
    client = _CaptureAmendClient()
    monkeypatch.setattr(api, "_get_cached_rpc_client", lambda: client)
    return client


def test_step_recheck(define_step_client):
    info = step("./script.py", env="FOO", recheck=True)
    assert info.env == ["FOO", "STEPUP_STARTUP_I"]
    assert define_step_client.calls[0][3] == ["FOO", "STEPUP_STARTUP_I"]


def test_step_recheck_default_off(define_step_client):
    info = step("./script.py")
    assert info.env == []
    assert define_step_client.calls[0][3] == []


def test_step_recheck_equals_env(define_step_client):
    info_recheck = step("./script.py", recheck=True)
    info_env = step("./script.py", env="STEPUP_STARTUP_I")
    assert info_recheck.env == info_env.env == ["STEPUP_STARTUP_I"]
    assert define_step_client.calls[0][3] == define_step_client.calls[1][3]


def test_step_recheck_and_env_no_duplicate(define_step_client):
    info = step("./script.py", env="STEPUP_STARTUP_I", recheck=True)
    assert info.env == ["STEPUP_STARTUP_I"]
    assert define_step_client.calls[0][3] == ["STEPUP_STARTUP_I"]


def test_step_env_sorted_and_deduplicated(define_step_client):
    info = step("./script.py", env=["ZED", "FOO", "ZED"], recheck=True)
    assert info.env == ["FOO", "STEPUP_STARTUP_I", "ZED"]
    assert define_step_client.calls[0][3] == ["FOO", "STEPUP_STARTUP_I", "ZED"]


def test_step_recheck_env_overrides_overlap():
    with pytest.raises(StepUpError, match="`env` and `env_overrides` must not share a variable"):
        step("./script.py", recheck=True, env_overrides={"STEPUP_STARTUP_I": "1"})


def test_run_forwards_recheck(captured_step_kwargs):
    run("echo hello", recheck=True)
    assert captured_step_kwargs[-1]["recheck"] is True
    run("echo hello")
    assert captured_step_kwargs[-1]["recheck"] is False


def test_plan_forwards_recheck(captured_step_kwargs):
    plan("./plan.py", recheck=True)
    assert captured_step_kwargs[-1]["recheck"] is True
    plan("./plan.py")
    assert captured_step_kwargs[-1]["recheck"] is False


def test_script_forwards_recheck(captured_step_kwargs):
    script("./script.py", recheck=True)
    assert captured_step_kwargs[-1]["recheck"] is True
    script("./script.py")
    assert captured_step_kwargs[-1]["recheck"] is False


def test_call_forwards_recheck(captured_step_kwargs):
    call("./f.py", "main", recheck=True)
    assert captured_step_kwargs[-1]["recheck"] is True
    call("./f.py", "main")
    assert captured_step_kwargs[-1]["recheck"] is False


def test_call_recheck_not_in_function_arguments(captured_step_kwargs):
    call("./f.py", "main", recheck=True, x=1)
    command = captured_step_kwargs[-1]["command"]
    assert '"x": 1' in command
    assert "recheck" not in command


def test_amend_recheck(amend_step_client):
    amend(recheck=True)
    assert len(amend_step_client.calls) == 1
    _job_i, tr_inp, env_deps, tr_out, tr_vol = amend_step_client.calls[0]
    assert (tr_inp, env_deps, tr_out, tr_vol) == (set(), ["STEPUP_STARTUP_I"], set(), set())


def test_amend_recheck_and_env_no_duplicate(amend_step_client):
    amend(env=["FOO", "STEPUP_STARTUP_I"], recheck=True)
    assert amend_step_client.calls[0][2] == ["FOO", "STEPUP_STARTUP_I"]


def test_amend_recheck_repeated(amend_step_client):
    amend(recheck=True)
    amend(recheck=True)
    amend(env="STEPUP_STARTUP_I")
    assert len(amend_step_client.calls) == 1


def test_amend_recheck_does_not_raise_while_holding(monkeypatch, amend_step_client):
    """`amend(recheck=True)` is like an `env`-only amend, so it is allowed inside `hold()`."""
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    amend(recheck=True)
    assert len(amend_step_client.calls) == 1


@attrs.define
class _NotFoundAmendClient(_CaptureAmendClient):
    """A dummy RPC client whose `amend_step` reports that the inputs are not available."""

    def __call__(self, name: str, *args, _rpc_timeout: float | None = None, **kwargs):
        result = super().__call__(name, *args, _rpc_timeout=_rpc_timeout, **kwargs)
        return False if name == "amend_step" else result


@pytest.fixture
def amend_sub(monkeypatch, path_tmp, amend_step_client):
    """Run in the subdirectory `sub/` of a temporary StepUp root, with an input `a.txt`."""
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    (path_tmp / "sub").makedirs()
    (path_tmp / "sub/a.txt").write_text("a", encoding="utf-8")
    monkeypatch.chdir(path_tmp / "sub")
    return amend_step_client


def test_track_amend_basic(amend_sub):
    with track_amend() as tracker:
        amend(inp="a.txt", env="FOO", out="./b.txt", vol="c.txt")
    info = tracker.get_info()
    assert info.command is None
    assert info.workdir == "."
    assert info.inp == ["a.txt"]
    assert info.env == ["FOO"]
    assert info.out == ["b.txt"]
    assert info.vol == ["c.txt"]
    _job_i, tr_inp, env_deps, tr_out, tr_vol = amend_sub.calls[0]
    assert (tr_inp, env_deps, tr_out, tr_vol) == (
        {"sub/a.txt"},
        ["FOO"],
        {"sub/b.txt"},
        {"sub/c.txt"},
    )


def test_track_amend_before_block(amend_sub):
    amend(inp="a.txt")
    with track_amend() as tracker:
        amend(inp="a.txt")
    assert len(amend_sub.calls) == 1
    assert tracker.get_info().inp == ["a.txt"]


def test_track_amend_after_block(amend_sub):
    with track_amend() as tracker:
        amend(env="FOO")
    amend(env="BAR")
    assert api._AMEND_TRACKERS == []
    assert tracker.get_info().env == ["FOO"]


def test_track_amend_nested(amend_sub):
    with track_amend() as outer:
        amend(env="FOO")
        with track_amend() as inner:
            amend(env="BAR")
        amend(env="EGG")
    assert outer.get_info().env == ["BAR", "EGG", "FOO"]
    assert inner.get_info().env == ["BAR"]


def test_track_amend_chdir(amend_sub, path_tmp):
    (path_tmp / "sub/deep").makedirs()
    (path_tmp / "sub/deep/x.txt").write_text("x", encoding="utf-8")
    with track_amend() as tracker, contextlib.chdir("deep"):
        amend(inp="x.txt", out="../y.txt")
        assert tracker.workdir == ".."
        assert tracker.get_info().workdir == ".."
    info = tracker.get_info()
    assert info.workdir == "."
    assert info.inp == ["deep/x.txt"]
    assert info.out == ["y.txt"]


def test_track_amend_leave_directory(amend_sub, path_tmp):
    with track_amend() as tracker:
        amend(inp="a.txt", out="b.txt")
    info = tracker.get_info()
    with contextlib.chdir(".."):
        assert tracker.workdir == "sub"
        moved = tracker.get_info()
        assert moved.workdir == "sub"
    assert moved == info
    assert moved.inp == ["a.txt"]
    assert moved.out == ["b.txt"]


def test_track_amend_outside_root(monkeypatch, path_tmp, amend_step_client):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "root")
    (path_tmp / "root").makedirs()
    (path_tmp / "ext").makedirs()
    (path_tmp / "root/a.txt").write_text("a", encoding="utf-8")
    monkeypatch.chdir(path_tmp / "ext")
    with track_amend() as tracker:
        amend(inp="../root/a.txt")
    info = tracker.get_info()
    assert info.workdir == "."
    assert info.inp == ["../root/a.txt"]
    assert amend_step_client.calls[0][1] == {"a.txt"}


def test_track_amend_env_var_in_path(monkeypatch, amend_sub):
    monkeypatch.setenv("FOO", ".")
    with track_amend() as tracker:
        amend(inp="${FOO}/a.txt")
    info = tracker.get_info()
    assert info.inp == ["a.txt"]
    assert info.env == ["FOO"]


def test_track_amend_recheck(amend_sub):
    with track_amend() as tracker:
        amend(recheck=True)
    assert tracker.get_info().env == ["STEPUP_STARTUP_I"]


def test_track_amend_input_not_found(monkeypatch, amend_sub, path_tmp):
    monkeypatch.setattr(api, "_get_cached_rpc_client", _NotFoundAmendClient)
    with track_amend() as tracker, pytest.raises(InputNotFoundError):
        amend(inp="a.txt", out="b.txt")
    assert tracker.get_info() == StepInfo(abs_workdir=path_tmp / "sub")
    assert api._AMEND_HISTORY.get_info() == StepInfo(abs_workdir=path_tmp)


def test_track_amend_while_holding(monkeypatch, amend_sub, path_tmp):
    monkeypatch.setattr("stepup.core.api._HOLD_STATE.holding", True)
    with track_amend() as tracker, pytest.raises(AmendWhileHoldingError):
        amend(inp="a.txt", out="b.txt")
    assert tracker.get_info() == StepInfo(abs_workdir=path_tmp / "sub")


def test_track_amend_modify_in_place(amend_sub, path_tmp):
    with track_amend() as tracker:
        amend(inp="a.txt")
    tracker.inp.add("./extra.txt")
    tracker.inp.add(pathlib.Path("extra.txt"))
    tracker.env.add("FOO")
    assert tracker.get_info() == StepInfo(
        inp=["a.txt", "extra.txt"], env=["FOO"], abs_workdir=path_tmp / "sub"
    )


def test_track_amend_exception(amend_sub):
    def fail():
        with track_amend():
            assert len(api._AMEND_TRACKERS) == 1
            raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        fail()
    assert api._AMEND_TRACKERS == []


def test_track_amend_absolute(amend_sub, path_tmp):
    path_abs = (path_tmp / "sub/a.txt").realpath()
    path_out = path_tmp.realpath().parent / "elsewhere.txt"
    with track_amend() as tracker:
        amend(inp=path_abs, out=path_out)
    info = tracker.get_info()
    assert info.inp == [path_abs]
    assert info.out == [path_out]


def test_track_amend_history_spelling(amend_sub):
    with track_amend():
        amend(inp="a.txt")
    assert api._AMEND_HISTORY.inp == {"sub/a.txt"}
    assert api._AMEND_HISTORY._abs_workdir is None


def test_get_amended_info_empty(amend_sub, path_tmp):
    info = get_amended_info()
    assert info.command is None
    assert info.workdir == "."
    assert info == StepInfo(abs_workdir=path_tmp / "sub")


def test_get_amended_info_chdir(amend_sub, path_tmp):
    (path_tmp / "sub/deep").makedirs()
    amend(inp="a.txt", env="FOO", out="./b.txt", vol="c.txt")
    info = get_amended_info()
    assert info.workdir == "."
    assert info == StepInfo(
        inp=["a.txt"], env=["FOO"], out=["b.txt"], vol=["c.txt"], abs_workdir=path_tmp / "sub"
    )
    with contextlib.chdir("deep"):
        info = get_amended_info()
        assert info.workdir == "."
    assert info == StepInfo(
        inp=["../a.txt"],
        env=["FOO"],
        out=["../b.txt"],
        vol=["../c.txt"],
        abs_workdir=path_tmp / "sub/deep",
    )


def test_get_amended_info_inside_and_outside_tracker(amend_sub, path_tmp):
    amend(inp="a.txt")
    with track_amend():
        amend(inp="a.txt", env="FOO")
        with contextlib.chdir(".."):
            amend(out="sub/b.txt")
    amend(env="BAR")
    amend(env="BAR")
    assert len(amend_sub.calls) == 4
    assert get_amended_info() == StepInfo(
        inp=["a.txt"], env=["BAR", "FOO"], out=["b.txt"], abs_workdir=path_tmp / "sub"
    )


def test_get_amended_info_failed_amend(monkeypatch, amend_sub, path_tmp):
    amend(env="FOO")
    monkeypatch.setattr(api, "_get_cached_rpc_client", _NotFoundAmendClient)
    with pytest.raises(InputNotFoundError):
        amend(inp="a.txt", out="b.txt")
    assert get_amended_info() == StepInfo(env=["FOO"], abs_workdir=path_tmp / "sub")
