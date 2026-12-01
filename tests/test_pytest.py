# SPDX-FileCopyrightText: 2026 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Unit tests for the helpers in `stepup.core.pytest`."""

import argparse
import importlib.metadata
import pathlib
import re
import sys
import types
from collections.abc import Collection, Iterable

import pytest

import stepup.core.pytest
from stepup.core.enums import ReturnCode
from stepup.core.extapi import console_script
from stepup.core.path import Path, StrPath
from stepup.core.pytest import (
    EXAMPLE_RC,
    EXAMPLE_RC_COPY,
    STDERR_BEGIN,
    STDERR_END,
    ConventionTests,
    EnvVarTests,
    OutputRule,
    RunCall,
    _api_violations,
    _is_path_annotation,
    finalize_output,
    install_example_rc,
    mask_file_modes,
    normalize_reporter_output,
    overwrite_expected_requested,
    parse_command,
    record_run,
    remove_digests,
    run_stepup_config,
    select_output_rule,
    slash_traceback_files,
)

# The three blocks are parallel: line i of each block describes the same reporter output,
# as written on POSIX, as written on Windows, and after masking.
POSIX = """\
 UPDATED │ work.py (mode -rw-r--r-- ➜ -rwxr-xr-x)
 UPDATED │ inp.txt (digest UNKNOWN ➜ 5f2c85fe, size 0 ➜ 6, mode ?--------- ➜ -rw-r--r--)
Modified out hash    copy.txt (digest 2d0abe4a ➜ UNKNOWN, mode -rw-r--r-- ➜ ?---------)
Modified step hash   explained, inp_digest 649fbfbd ➜ 7d90c6ec, out_digest 23dab281 ➜ (unset)
Same step hash       compact, inp_digest 649fbfbd, out_digest 23dab281
""".splitlines()

WINDOWS = """\
 UPDATED │ work.py (mode -rw-rw-rw- ➜ -rw-rw-rw-)
 UPDATED │ inp.txt (digest UNKNOWN ➜ 5f2c85fe, size 0 ➜ 6, mode ?--------- ➜ -rw-rw-rw-)
Modified out hash    copy.txt (digest 2d0abe4a ➜ UNKNOWN, mode -rw-rw-rw- ➜ ?---------)
Modified step hash   explained, inp_digest 0a1b2c3d ➜ 4e5f6a7b, out_digest 8c9d0e1f ➜ (unset)
Same step hash       compact, inp_digest 0a1b2c3d, out_digest 8c9d0e1f
""".splitlines()

MASKED = """\
 UPDATED │ work.py (mode -********* ➜ -*********)
 UPDATED │ inp.txt (digest UNKNOWN ➜ 5f2c85fe, size 0 ➜ 6, mode ?--------- ➜ -*********)
Modified out hash    copy.txt (digest 2d0abe4a ➜ UNKNOWN, mode -********* ➜ ?---------)
Modified step hash   explained, inp_digest ******** ➜ ********, out_digest ******** ➜ (unset)
Same step hash       compact, inp_digest ********, out_digest ********
""".splitlines()


@pytest.mark.parametrize(
    ("posix", "windows", "masked"), list(zip(POSIX, WINDOWS, MASKED, strict=True))
)
def test_mask_file_modes(posix: str, windows: str, masked: str):
    assert mask_file_modes(posix) == masked
    assert mask_file_modes(windows) == masked


@pytest.mark.parametrize(
    "text",
    [
        # The digest of a file does not depend on permission bits.
        "Modified inp hash    subs1.txt (digest 5f2c85fe ➜ 2d0abe4a)",
        # Not the reporter output about a mode.
        "   START │ chmod +x plan.py  # mode -rw-r--r--",
        " SUCCESS │ ./plan.py",
    ],
)
def test_mask_file_modes_keeps(text: str):
    assert mask_file_modes(text) == text


def test_slash_traceback_files():
    text = "\n".join(
        [
            "Traceback (most recent call last):",
            '  File "C:\\Users\\me\\project\\plan.py", line 4, in <module>',
            '    raise ValueError("a\\b")',
            '      File "sub\\work.py", line 1',
            'ValueError: File "a\\b" is not a traceback line',
        ]
    )
    assert slash_traceback_files(text) == "\n".join(
        [
            "Traceback (most recent call last):",
            '  File "C:/Users/me/project/plan.py", line 4, in <module>',
            '    raise ValueError("a\\b")',
            '      File "sub/work.py", line 1',
            'ValueError: File "a\\b" is not a traceback line',
        ]
    )


def test_slash_traceback_files_keeps_posix():
    text = 'Traceback (most recent call last):\n  File "/home/me/plan.py", line 4, in <module>'
    assert slash_traceback_files(text) == text


# The same traceback as printed by Python 3.11 and 3.14, with one frame per Python feature:
# a call spanning several lines, carets under part of a line, and carets under the whole line.
TRACEBACK_311 = """\
Traceback (most recent call last):
  File "/home/me/tb.py", line 16, in <module>
    main()
  File "/home/me/tb.py", line 7, in main
    result = serve(
             ^^^^^^
  File "/home/me/tb.py", line 2, in serve
    return a + b * c[d]
                   ~^^^
IndexError: list index out of range
"""

TRACEBACK_314 = """\
Traceback (most recent call last):
  File "/home/me/tb.py", line 16, in <module>
    main()
    ~~~~^^
  File "/home/me/tb.py", line 7, in main
    result = serve(
        1,
    ...<2 lines>...
        3,
    )
  File "/home/me/tb.py", line 2, in serve
    return a + b * c[d]
                   ~^^^
IndexError: list index out of range
"""

TRACEBACK_NORMALIZED = """\
Traceback (most recent call last):
  File "/home/me/tb.py", line ---, in <module>
    main()
  File "/home/me/tb.py", line ---, in main
    result = serve(
  File "/home/me/tb.py", line ---, in serve
    return a + b * c[d]
IndexError: list index out of range
"""


@pytest.mark.parametrize("text", [TRACEBACK_311, TRACEBACK_314])
def test_normalize_reporter_output_traceback(text: str):
    assert normalize_reporter_output(text) == TRACEBACK_NORMALIZED


def test_normalize_reporter_output_keeps_other_lines():
    # Lines that end in whitespace and lines with carets outside a traceback are not touched.
    text = "   START │ echo    \n    ^^^^\n  SUCCESS │ echo\n"
    assert normalize_reporter_output(text) == text


def test_normalize_reporter_output_run():
    text = "\n".join(
        [
            "DIRECTOR │ Listening on /tmp/stepup-abc/director (StepUp Core 4.1.0)",
            "   START │ ./plan.py",
            STDERR_BEGIN,
            "Some text that depends on the platform",
            STDERR_END,
            "DIRECTOR │ Wall 0.1s, Director 0.1u/0.0s, Steps 0.0u/0.0s",
            "",
        ]
    )
    assert normalize_reporter_output(text) == "\n".join(
        ["   START │ ./plan.py", STDERR_BEGIN, "(stripped)", STDERR_END, ""]
    )


def test_remove_digests():
    text = "\n".join(
        [
            "file:plan.py",
            "               state = CONFIRMED",
            "              digest = " + " ".join(["0123abcd"] * 8),
            "step:./plan.py",
            "          inp_digest = " + " ".join(["4567ef01"] * 8),
            "          out_digest = " + " ".join(["89abcdef"] * 8),
            "             creator   root:",
            "",
        ]
    )
    assert remove_digests(text) == "\n".join(
        [
            "file:plan.py",
            "               state = CONFIRMED",
            "step:./plan.py",
            "             creator   root:",
            "",
        ]
    )


def test_finalize_output(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    workdir = path_tmp / "example"
    monkeypatch.chdir(path_tmp)
    text = f"Changing to {workdir}/sub  \nFile {path_tmp}/plan.py\t\n\n\n"
    assert finalize_output(text, workdir) == "Changing to ${CASE}/sub\nFile ${PWD}/plan.py"


def test_path_tmp(path_tmp: Path, tmp_path: pathlib.Path):
    assert isinstance(path_tmp, Path)
    assert path_tmp == Path(tmp_path)
    assert "\\" not in path_tmp


@pytest.mark.parametrize(
    ("value", "requested"), [(None, False), ("1", True), ("yes", True), ("0", False), ("no", False)]
)
def test_overwrite_expected_requested(monkeypatch, value: str | None, requested: bool):
    if value is None:
        monkeypatch.delenv("STEPUP_OVERWRITE_EXPECTED", raising=False)
    else:
        monkeypatch.setenv("STEPUP_OVERWRITE_EXPECTED", value)
    assert overwrite_expected_requested() is requested


def test_overwrite_expected_requested_invalid(monkeypatch):
    monkeypatch.setenv("STEPUP_OVERWRITE_EXPECTED", "maybe")
    with pytest.raises(ValueError):
        overwrite_expected_requested()


def _real_run(command, **kwargs):
    raise AssertionError("The real run() must not be called.")


@pytest.fixture
def fake_api_module(monkeypatch) -> types.ModuleType:
    """An importable API module, whose function `spam` returns the result of `run()`."""
    module = types.ModuleType("fake_api")
    module.run = _real_run
    module.spam = lambda path: module.run(f"spam {path}", inp=[path], optional=True)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


@pytest.mark.parametrize("by_name", [True, False])
def test_record_run(monkeypatch, fake_api_module: types.ModuleType, by_name: bool):
    calls = record_run(monkeypatch, "fake_api" if by_name else fake_api_module)
    result = fake_api_module.spam("a.txt")
    assert calls == [RunCall("spam a.txt", {"inp": ["a.txt"], "optional": True})]
    assert result is calls[0]
    fake_api_module.spam("b.txt")
    assert [call.command for call in calls] == ["spam a.txt", "spam b.txt"]
    monkeypatch.undo()
    assert fake_api_module.run is _real_run


def test_record_run_without_run(monkeypatch):
    with pytest.raises(AttributeError):
        record_run(monkeypatch, types.ModuleType("fake_api"))


def test_parse_command():
    args = parse_command("sc-render-jinja 'my template.txt' vars.json out/ --json='{\"a\": 1}'")
    assert args.template == "my template.txt"
    assert args.variables == ["vars.json"]
    assert args.path_out == "out/my template.txt"
    assert args.json == {"a": 1}


def test_parse_command_run_call():
    args = parse_command(RunCall("sc-render-jinja t.txt o.txt", {"inp": ["t.txt"]}))
    assert args.template == "t.txt"
    assert args.path_out == "o.txt"


def test_parse_command_rejected(capsys):
    with pytest.raises(AssertionError, match="The parser of sc-render-jinja rejects the command"):
        parse_command("sc-render-jinja t.txt v.csv o.txt")
    assert "`variables` must have the extension" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "exception"),
    [
        ("", ValueError),
        ("no-such-console-script t.txt", ValueError),
        (lambda: "sc-render-jinja t.txt o.txt", TypeError),
    ],
)
def test_parse_command_invalid(command, exception):
    with pytest.raises(exception):
        parse_command(command)


def test_select_output_rule():
    first = OutputRule("_stdout1.txt", normalize=str.upper)
    second = OutputRule("_stdout*.txt", mask=str.lower)
    rules = (first, second)
    assert select_output_rule(rules, "_stdout1.txt") is first
    assert select_output_rule(rules, "_stdout2.txt") is second
    # The match is case-sensitive on every platform.
    for suffix in "_graph.txt", "_STDOUT.txt":
        rule = select_output_rule(rules, suffix)
        assert rule.normalize("Text") == "Text"
        assert rule.mask("Text") == "Text"


def test_output_rule_validates():
    with pytest.raises(TypeError):
        OutputRule("_stdout*.txt", normalize="not callable")


def test_example_rc_return_code_constants():
    """The `RETURN_CODE_*` constants in `EXAMPLE_RC` match the `ReturnCode` enum.

    The integration examples assert exit codes through these shell constants,
    so a renumbered or renamed flag must not silently leave them behind:
    the examples would keep passing while testing the wrong bit.
    """
    text = EXAMPLE_RC.read_text(encoding="utf-8")
    constants = {
        match.group(1): int(match.group(2))
        for match in re.finditer(r"^RETURN_CODE_(\w+)=(\d+)$", text, re.MULTILINE)
    }
    assert constants == {flag.name: flag.value for flag in ReturnCode}


def test_install_example_rc(path_tmp: Path):
    (path_tmp / "tests/examples").makedirs_p()
    install_example_rc(path_tmp)
    path_copy = path_tmp / EXAMPLE_RC_COPY
    text = path_copy.read_text(encoding="utf-8")
    assert text.endswith(EXAMPLE_RC.read_text(encoding="utf-8"))
    assert text.startswith("# Written by the pytest plugin")
    assert b"\r" not in path_copy.read_bytes()
    assert sorted(path.name for path in path_copy.parent.iterdir()) == ["example.rc"]

    path_copy.write_text("stale\n", encoding="utf-8")
    install_example_rc(path_tmp)
    assert path_copy.read_text(encoding="utf-8") == text


def test_install_example_rc_without_examples(path_tmp: Path):
    install_example_rc(path_tmp)
    assert list(path_tmp.iterdir()) == []


def test_run_stepup_config(monkeypatch, path_tmp: Path):
    """Only the given variables and the config file in the replaced home directory are seen."""
    monkeypatch.setenv("STEPUP_SHELL", "leaked")
    (path_tmp / ".config").mkdir()
    (path_tmp / ".config/stepup.toml").write_text("[build]\njobs = 3\n", encoding="utf-8")
    cp = run_stepup_config(path_tmp, {"STEPUP_MAX_OUTPUT_SIZE": "1000"})
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "#   FOUND:   ~/.config/stepup.toml\n" in cp.stdout
    assert '#   STEPUP_MAX_OUTPUT_SIZE = "1000"\n' in cp.stdout
    assert "leaked" not in cp.stdout


FAKE_PACKAGE = "fake_env_pkg"

FAKE_ENV_VARS = """\
from stepup.core.env_vars import EnvVarInfo, EnvVarRegistry


def env_vars():
    return EnvVarRegistry(
        "Fake Package",
        {
            "STEPUP_FAKE_ENV_PKG_MODE": EnvVarInfo(secret=False),
            "STEPUP_FAKE_ENV_PKG_TOKEN": EnvVarInfo(secret=True),
            "STEPUP_FAKE_ENV_PKG_PDF_ARGS": EnvVarInfo(secret=False),
        },
    )
"""

FAKE_MODULE = """\
import os

MODE = os.getenv("STEPUP_FAKE_ENV_PKG_MODE")
TOKEN = os.getenv("STEPUP_FAKE_ENV_PKG_TOKEN")
ROOT = os.getenv("STEPUP_ROOT")


def args(ext):
    return os.getenv(f"STEPUP_FAKE_ENV_PKG_{ext.upper()}_ARGS")
"""


class FakeEnvVarTests(EnvVarTests):
    package = FAKE_PACKAGE
    title = "Fake Package"
    secret_names = frozenset({"STEPUP_FAKE_ENV_PKG_TOKEN"})
    dynamic_names = frozenset({"STEPUP_FAKE_ENV_PKG_PDF_ARGS"})


@pytest.fixture
def fake_package(monkeypatch, path_tmp: Path):
    """Write the source of a package whose variables are tested, with its entry point.

    The returned function takes the source of `env_vars.py` and `mod.py`.
    """

    def write(env_vars: str = FAKE_ENV_VARS, mod: str = FAKE_MODULE) -> None:
        path_package = path_tmp / FAKE_PACKAGE
        path_package.mkdir()
        (path_package / "__init__.py").write_text("", encoding="utf-8")
        (path_package / "env_vars.py").write_text(env_vars, encoding="utf-8")
        (path_package / "sub").mkdir()
        (path_package / "sub/__init__.py").write_text("", encoding="utf-8")
        (path_package / "sub/mod.py").write_text(mod, encoding="utf-8")

    real = importlib.metadata.entry_points

    def entry_points(*, group: str) -> list[importlib.metadata.EntryPoint]:
        result = list(real(group=group))
        if group == "stepup.env_vars":
            value = f"{FAKE_PACKAGE}.env_vars:env_vars"
            result.append(importlib.metadata.EntryPoint(FAKE_PACKAGE, value, group))
        return result

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)
    monkeypatch.syspath_prepend(path_tmp)
    yield write
    for name in list(sys.modules):
        if name == FAKE_PACKAGE or name.startswith(f"{FAKE_PACKAGE}."):
            del sys.modules[name]
    stepup.core.pytest._find_package_dir.cache_clear()
    stepup.core.pytest._find_module_paths.cache_clear()


def test_env_var_tests_pass(fake_package):
    fake_package()
    tests = FakeEnvVarTests()
    assert tests.prefix == "STEPUP_FAKE_ENV_PKG_"
    tests.test_env_vars_are_registered()
    tests.test_registry()


def test_env_var_tests_unregistered(fake_package):
    fake_package(mod=FAKE_MODULE + 'SPAM = os.getenv("STEPUP_FAKE_ENV_PKG_SPAM")\n')
    with pytest.raises(AssertionError, match=r"STEPUP_FAKE_ENV_PKG_SPAM in sub/mod\.py"):
        FakeEnvVarTests().test_env_vars_are_registered()


def test_env_var_tests_unused(fake_package):
    fake_package()

    class Tests(FakeEnvVarTests):
        dynamic_names = frozenset()

    with pytest.raises(AssertionError, match=r"not found .*'STEPUP_FAKE_ENV_PKG_PDF_ARGS'"):
        Tests().test_env_vars_are_registered()


def test_env_var_tests_dynamic_unregistered(fake_package):
    fake_package()

    class Tests(FakeEnvVarTests):
        dynamic_names = frozenset({"STEPUP_FAKE_ENV_PKG_PDF_ARGS", "STEPUP_FAKE_ENV_PKG_PNG_ARGS"})

    with pytest.raises(AssertionError, match="STEPUP_FAKE_ENV_PKG_PNG_ARGS in dynamic_names"):
        Tests().test_env_vars_are_registered()


def test_env_var_tests_secret(fake_package):
    fake_package()

    class Tests(FakeEnvVarTests):
        secret_names = frozenset()

    with pytest.raises(AssertionError, match=r"\['STEPUP_FAKE_ENV_PKG_TOKEN'\] are secret"):
        Tests().test_registry()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('"Fake Package"', '"Other Package"', "Other Package"),
        ("STEPUP_FAKE_ENV_PKG_MODE", "STEPUP_FAKE_MODE", r"Not prefixed .*'STEPUP_FAKE_MODE'"),
        (
            'PDF_ARGS": EnvVarInfo(secret=False)',
            'PDF_ARGS": EnvVarInfo(secret=False, overridden=True)',
            r"overridden by StepUp: \['STEPUP_FAKE_ENV_PKG_PDF_ARGS'\]",
        ),
    ],
    ids=["title", "prefix", "overridden"],
)
def test_env_var_tests_registry(fake_package, old, new, message):
    assert old in FAKE_ENV_VARS
    fake_package(env_vars=FAKE_ENV_VARS.replace(old, new))
    with pytest.raises(AssertionError, match=message):
        FakeEnvVarTests().test_registry()


@pytest.mark.parametrize(
    ("package", "message"),
    [
        ("fake_env_missing", "Expected one entry point 'fake_env_missing'"),
        ("other.core", "points to stepup.core.cli.env_vars_loader:core_env_vars, which is outside"),
    ],
    ids=["missing", "outside"],
)
def test_env_var_tests_entry_point(package, message):
    class Tests(FakeEnvVarTests):
        pass

    Tests.package = package
    with pytest.raises(AssertionError, match=message):
        Tests().test_registry()


@pytest.mark.parametrize(
    ("annotation", "result"),
    [
        (StrPath, True),
        (StrPath | None, True),
        (pathlib.Path, True),
        (Collection[StrPath], True),
        (StrPath | Iterable[StrPath], True),
        (tuple[StrPath, ...], True),
        (str, False),
        (str | None, False),
        (Collection[str], False),
        (dict[str, StrPath], False),
        (bool, False),
    ],
)
def test_is_path_annotation(annotation, result: bool):
    assert _is_path_annotation(annotation) == result


def api_good(
    path_src: StrPath,
    dest: StrPath | None = None,
    *,
    inp: Collection[StrPath] = (),
    workdir: StrPath = "./",
    paths_extra: Collection[StrPath] = (),
    sysinp: dict[str, StrPath] | None = None,
    path_info: StrPath | None = None,
    optional: bool = False,
    duration: float | None = None,
):
    pass


def api_bad(
    workdir: StrPath,
    step_info: StrPath,
    optional: bool = False,
    *,
    path_workdir: StrPath = "./",
    paths_inp: Collection[StrPath] = (),
):
    pass


def test_api_violations_good():
    assert _api_violations(api_good, True) == {}


def test_api_violations_bad():
    assert _api_violations(api_bad, True) == {
        "workdir": ["must be keyword-only"],
        "step_info": ["is a path, so its name must be paths or start with path_ or paths_"],
        "optional": ["must be keyword-only"],
        "path_workdir": ["must be named workdir, as in step()"],
        "paths_inp": ["must be named inp, as in step()"],
    }


def test_api_violations_short_path_names():
    assert "step_info" not in _api_violations(api_bad, False)


def api_core_order(
    command: str,
    *,
    inp: Collection[StrPath] = (),
    env: Collection[str] = (),
    recheck: bool = False,
    out: Collection[StrPath] = (),
    vol: Collection[StrPath] = (),
    workdir: StrPath = "./",
    shell: bool = False,
    step_info: StrPath | None = None,
    optional: bool = False,
    planning: bool = False,
    need: int = 0,
    resources: str | None = None,
    duration: float | None = None,
    **kwargs,
):
    pass


def api_bad_order(
    path_src: StrPath,
    *,
    resources: str | None = None,
    inp: Collection[StrPath] = (),
    path_info: StrPath | None = None,
    level: int = 0,
    optional: bool = False,
    out: Collection[StrPath] = (),
):
    pass


def test_api_violations_core_order():
    assert _api_violations(api_core_order, False) == {}


def test_api_violations_bad_order():
    assert _api_violations(api_bad_order, True) == {
        "resources": ["must come after inp, path_info, level, optional, out"],
        "inp": ["must come before resources"],
        "path_info": ["must come before resources", "must come after level, out"],
        "level": ["must come before resources, path_info", "must come after out"],
        "optional": ["must come before resources", "must come after out"],
        "out": ["must come before resources, path_info, level, optional"],
    }


def test_api_violations_exempt():
    assert _api_violations(api_bad_order, True, {"resources", "out"}) == {
        "path_info": ["must come after level"],
        "level": ["must come before path_info"],
    }


class FakeApiTests(ConventionTests):
    package = "fake_api_pkg"


@pytest.fixture
def fake_api(monkeypatch):
    """Install a package `fake_api_pkg` whose API module exports the `api_*` functions above."""
    package = types.ModuleType("fake_api_pkg")
    module = types.ModuleType("fake_api_pkg.api")
    module.__all__ = ("ApiClass", "api_bad", "api_bad_order", "api_good")
    module.ApiClass = type("ApiClass", (), {"__init__": api_bad})
    module.api_bad = api_bad
    module.api_bad_order = api_bad_order
    module.api_good = api_good
    package.api = module
    monkeypatch.setitem(sys.modules, "fake_api_pkg", package)
    monkeypatch.setitem(sys.modules, "fake_api_pkg.api", module)


def test_api_functions(fake_api):
    assert FakeApiTests()._api_functions() == {
        "api_bad": api_bad,
        "api_bad_order": api_bad_order,
        "api_good": api_good,
    }


def test_api_signature_good(fake_api):
    FakeApiTests().test_api_signature("api_good")


def test_api_signature_bad(fake_api):
    message = (
        r"api\.api_bad\(\) breaks .*: optional must be keyword-only; "
        r"path_workdir must be named workdir, as in step\(\); .*; workdir must be keyword-only\."
    )
    with pytest.raises(AssertionError, match=message):
        FakeApiTests().test_api_signature("api_bad")


def test_api_exceptions(fake_api):
    class Tests(FakeApiTests):
        api_exceptions = (
            "api_bad.workdir",
            "api_bad.step_info",
            "api_bad.optional",
            "api_bad.path_workdir",
            "api_bad.paths_inp",
        )

    Tests().test_api_signature("api_bad")
    Tests().test_api_exceptions_needed()


def test_api_signature_bad_order(fake_api):
    message = (
        r"api\.api_bad_order\(\) breaks .*: inp must come before resources; "
        r"level must come before resources, path_info, must come after out; .*\."
    )
    with pytest.raises(AssertionError, match=message):
        FakeApiTests().test_api_signature("api_bad_order")


def test_api_exceptions_order(fake_api):
    class Tests(FakeApiTests):
        api_exceptions = ("api_bad_order.resources", "api_bad_order.out", "api_bad_order.level")

    Tests().test_api_signature("api_bad_order")
    Tests().test_api_exceptions_needed()


def test_api_exceptions_order_needless(fake_api):
    class Tests(FakeApiTests):
        api_exceptions = (
            "api_bad_order.resources",
            "api_bad_order.out",
            "api_bad_order.level",
            "api_bad_order.inp",
        )

    with pytest.raises(AssertionError, match=r"\['api_bad_order\.inp'\]"):
        Tests().test_api_exceptions_needed()


def test_api_exceptions_needless(fake_api):
    class Tests(FakeApiTests):
        api_exceptions = ("api_bad.workdir", "api_good.dest", "api_bad.spam", "ApiClass.workdir")
        api_long_path_names = False

    message = r"\['api_good\.dest', 'api_bad\.spam', 'ApiClass\.workdir'\]"
    with pytest.raises(AssertionError, match=message):
        Tests().test_api_exceptions_needed()


def test_api_module_none():
    class Tests(FakeApiTests):
        api_module = None

    with pytest.raises(pytest.skip.Exception):
        Tests().test_api_exceptions_needed()


class FakeScriptTests(ConventionTests):
    package = "fake_cs_pkg"


def _fake_script_module(name: str, prog: str | None, parser_prog: str | None):
    """Create a module of a console script.

    `main()` is decorated with `console_script(prog)`, unless `prog` is `None`,
    and `parse_args()` only exists when `parser_prog` is not `None`.
    """
    module = types.ModuleType(name)

    def main(argv: list[str] | None = None) -> None:
        module.parse_args(argv)

    module.main = main if prog is None else console_script(prog)(main)
    if parser_prog is not None:

        def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
            return argparse.ArgumentParser(prog=parser_prog).parse_args(argv)

        module.parse_args = parse_args
    return module


@pytest.fixture
def fake_scripts(monkeypatch):
    """Install a package `fake_cs_pkg` with console scripts, and one of another package."""
    modules = {
        "fake_cs_pkg.good": _fake_script_module("fake_cs_pkg.good", "fk-good", "fk-good"),
        "fake_cs_pkg.wrong": _fake_script_module("fake_cs_pkg.wrong", "fk-other", "fk-other"),
        "fake_cs_pkg.plain": _fake_script_module("fake_cs_pkg.plain", None, None),
        "fake_cs_pkg_other": _fake_script_module("fake_cs_pkg_other", None, None),
    }
    monkeypatch.setitem(sys.modules, "fake_cs_pkg", types.ModuleType("fake_cs_pkg"))
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    entry_points = [
        importlib.metadata.EntryPoint(name, value, "console_scripts")
        for name, value in [
            ("fk-good", "fake_cs_pkg.good:main"),
            ("fk-wrong", "fake_cs_pkg.wrong:main"),
            ("fk-plain", "fake_cs_pkg.plain:main"),
            ("fk-other-pkg", "fake_cs_pkg_other:main"),
        ]
    ]

    def fake_entry_points(*, group: str):
        return [ep for ep in entry_points if ep.group == group]

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


def test_console_scripts(fake_scripts):
    assert sorted(FakeScriptTests()._console_scripts()) == ["fk-good", "fk-plain", "fk-wrong"]


def test_console_script_good(fake_scripts, capsys):
    FakeScriptTests().test_console_script_decorated("fk-good")
    FakeScriptTests().test_console_script_parser("fk-good", capsys)


def test_console_script_not_decorated(fake_scripts):
    message = r"fake_cs_pkg\.plain:main of the console script fk-plain is not decorated"
    with pytest.raises(AssertionError, match=message):
        FakeScriptTests().test_console_script_decorated("fk-plain")


def test_console_script_no_parse_args(fake_scripts, capsys):
    message = r"fake_cs_pkg\.plain of the console script fk-plain has no function parse_args"
    with pytest.raises(AssertionError, match=message):
        FakeScriptTests().test_console_script_parser("fk-plain", capsys)


def test_console_script_wrong_prog(fake_scripts, capsys):
    message = r"console_script\('fk-other'\) instead of console_script\('fk-wrong'\)"
    with pytest.raises(AssertionError, match=message):
        FakeScriptTests().test_console_script_decorated("fk-wrong")
    message = r"does not have prog='fk-wrong': --help starts with 'usage: fk-other'"
    with pytest.raises(AssertionError, match=message):
        FakeScriptTests().test_console_script_parser("fk-wrong", capsys)


def test_console_script_exceptions(fake_scripts, capsys):
    class Tests(FakeScriptTests):
        console_script_exceptions = ("fk-plain",)

    Tests().test_console_script_decorated("fk-plain")
    Tests().test_console_script_parser("fk-plain", capsys)
    Tests().test_console_script_exceptions_needed()


def test_console_script_exceptions_needless(fake_scripts):
    class Tests(FakeScriptTests):
        console_script_exceptions = ("fk-plain", "fk-good", "fk-other-pkg", "fk-missing")

    message = r"\['fk-good', 'fk-other-pkg', 'fk-missing'\]"
    with pytest.raises(AssertionError, match=message):
        Tests().test_console_script_exceptions_needed()
