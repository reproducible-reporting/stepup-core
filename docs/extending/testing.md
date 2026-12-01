---
description: >-
  Test a StepUp extension package with the utilities of stepup.core.pytest,
  which run integration examples, check the coding conventions of StepUp packages
  and the registry of their environment variables,
  and skip the tests that need a capability the platform lacks.
---

# Testing an Extension

<!--
SPDX-FileCopyrightText: 2026 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

The module [`stepup.core.pytest`](../reference/stepup.core.pytest.md)
holds test utilities that extension packages can reuse:

- [`run_example()`][stepup.core.pytest.run_example]
  runs an integration example in a temporary directory
  and compares the files it produces to the expected ones in the source directory,
  see [below](#integration-examples).
  [`run_plan()`][stepup.core.pytest.run_plan]
  runs the `plan.py` of an example as an ordinary Python script.
- [`OutputRule`][stepup.core.pytest.OutputRule] tells `run_example()`
  how to clean up the outputs whose names match a pattern.
  It normalizes an output into the form that is stored in the expected file,
  e.g. by removing a date,
  and it masks what may only differ in some environments while comparing,
  e.g. file modes on a platform without permission bits.
  The first rule that matches an output applies.
  The default rules, [`OUTPUT_RULES`][stepup.core.pytest.OUTPUT_RULES],
  cover the output of `stepup build` and `stepup graph`.
  An extension implementing a new output format can put its rules in front of them,
  and passes `rules=RULES` to `run_example()`:

    ```python
    import re

    from stepup.core.pytest import OUTPUT_RULES, OutputRule


    def normalize_report(text: str) -> str:
        return re.sub(r"^Date: .*\n", "", text, flags=re.MULTILINE)


    RULES = (OutputRule("_report*.txt", normalize=normalize_report), *OUTPUT_RULES)
    ```

- [`ConventionTests`][stepup.core.pytest.ConventionTests]
  collects the tests for the coding conventions of the StepUp packages,
  most importantly that every module declares `__all__`
  and that no module imports a name another module does not export.
  The tests cover the modules of subpackages as well.
  They also check that the signatures of the functions in the module `api` follow the
  [conventions for API functions](api.md#signatures-of-api-functions),
  which that page explains together with the attributes that adapt the test to a package.
  Subclass it in a test module and name the package to be tested:

    ```python
    from stepup.core.pytest import ConventionTests


    class TestConventions(ConventionTests):
        package = "stepup.spam"
    ```

    Add the following line to `conftest.py`,
    so that the failing assertions explain themselves,
    and so that pytest reports the output of failed examples legibly on Windows:

    ```python
    pytest_plugins = ("stepup.core.pytest",)
    ```

- [`EnvVarTests`][stepup.core.pytest.EnvVarTests]
  checks the [environment variables](env_vars.md) that a package registers,
  see [below](#environment-variables).
- [`record_run()`][stepup.core.pytest.record_run]
  records what the API functions of a package pass to `run()`,
  see [below](#api-functions).

The plugin also provides the fixture `path_tmp`,
which is the temporary directory of pytest's `tmp_path` as a `Path` of StepUp Core,
written with `/` as the only separator on every platform.

## Integration Examples

A test module of integration examples needs little more than the call of `run_example()`:

```python
import pytest

from stepup.core.path import Path
from stepup.core.pytest import EXAMPLE_TIMEOUT_MARK, run_example

pytestmark = EXAMPLE_TIMEOUT_MARK


@pytest.mark.parametrize("name", ["spam", "eggs"])
@pytest.mark.asyncio
async def test_example(path_tmp: Path, name: str):
    await run_example(Path("tests/examples") / name, path_tmp)
```

[`EXAMPLE_TIMEOUT_MARK`][stepup.core.pytest.EXAMPLE_TIMEOUT_MARK]
gives each test a timeout of pytest-timeout,
which is long enough for `run_example()` to report an example that is stuck
with the output it produced so far.
The decorator `asyncio` is not needed when `asyncio_mode = "auto"` is set for pytest-asyncio.

When the environment variable `STEPUP_OVERWRITE_EXPECTED` is set to a true value, e.g. `1`,
`run_example()` writes the outputs to the expected files instead of comparing them:

```bash
STEPUP_OVERWRITE_EXPECTED=1 pytest tests/test_examples.py -k spam
```

Only the expected files that already exist are written,
so a new example needs an empty `expected_*` file for every output that it compares.
Review the changes in the expected files with `git diff` before committing them.
The argument `overwrite_expected` of `run_example()` overrides the variable when it is given.
A test that compares other outputs to files in the source tree
can follow the same variable with
[`overwrite_expected_requested()`][stepup.core.pytest.overwrite_expected_requested].

## Environment Variables

[`EnvVarTests`][stepup.core.pytest.EnvVarTests] checks the registry of
the [environment variables](env_vars.md) of a package.
It loads the registry through the `stepup.env_vars` entry point,
as `stepup config` does,
so the tests also fail when the entry point is missing from `pyproject.toml`.
The name of the entry point is the last part of the package name,
e.g. `spam` for `stepup.spam`.
Subclass it in a test module and name the package to be tested
and the package name of its registry:

```python
from stepup.core.pytest import EnvVarTests


class TestEnvVars(EnvVarTests):
    package = "stepup.spam"
    title = "StepUp Spam"
    secret_names = frozenset({"STEPUP_SPAM_TOKEN"})
    dynamic_names = frozenset({"STEPUP_SPAM_PDF_ARGS", "STEPUP_SPAM_PNG_ARGS"})
```

The tests find the variables that the package uses in its source code,
as the string literals that have the form of a variable name,
leaving out the module in which the registry is defined.
They check that every variable the package uses is registered by the package or by StepUp Core,
and that every registered variable is used,
so that `stepup config` lists no variable as being without effect by mistake.
A name that the package builds at run time,
e.g. with `f"STEPUP_SPAM_{ext}_ARGS"`, cannot be found this way,
so it is listed in `dynamic_names`.
The tests also check the package name of the registry, the prefix of every variable,
that no variable is registered as overridden by StepUp,
and that the secret variables are exactly those listed in `secret_names`,
which is empty by default.

[`run_stepup_config()`][stepup.core.pytest.run_stepup_config]
runs `stepup config` with the given variables,
in an environment without the other `STEPUP_*` variables and the config file of the developer,
so that a test can check how the output shows the variables of the package:

```python
from stepup.core.pytest import run_stepup_config


def test_stepup_config(tmp_path):
    cp = run_stepup_config(tmp_path, {"STEPUP_SPAM_MODE": "fast"})
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert '#   STEPUP_SPAM_MODE = "fast"\n' in cp.stdout
```

## API Functions

The API functions of an extension usually end with a call of `run()` from `stepup.core.api`,
which needs a running director.
[`record_run()`][stepup.core.pytest.record_run]
replaces `run()` in the API module for the duration of a test,
and returns the list to which every call is appended as a
[`RunCall`][stepup.core.pytest.RunCall],
with the command and the keyword arguments:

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

The replacement of `run()` returns the `RunCall` it records, in place of a `StepInfo`,
so a test can check that the API function returns the result of `run()`.

## The Shell Boilerplate of the Examples

Every `main.sh` of an integration example starts with `source ../example.rc`,
which loads the shell boilerplate that StepUp Core ships as
[`EXAMPLE_RC`][stepup.core.pytest.EXAMPLE_RC].
It stops what `main.sh` leaves running in the background when it exits,
and it defines the bits of the [return code](../reference/returncode.md) of `stepup build`
as shell constants, e.g. `RETURN_CODE_FAILED`.
`run_example()` copies it next to the directory in which it runs the example,
so an extension does not keep a copy of its own.

When the rootdir of pytest has a directory `tests/examples/`,
the plugin also writes a copy to `tests/examples/example.rc` at the start of every run,
so that `bash main.sh` works when it is run by hand in the directory of an example.
The copy is overwritten when StepUp Core is upgraded,
so list it in the `.gitignore` of the repository:

```text
tests/examples/example.rc
```

## Capability and Resource Markers

The plugin registers markers for tests that cannot run everywhere.
A test that needs a feature which not every platform offers
carries the marker of that capability, instead of a `skipif` on `sys.platform`:

```python
import pytest


@pytest.mark.requires_symlinks
def test_link(tmp_path): ...
```

The plugin skips such a test when the capability is missing, and gives the reason.
[`CAPABILITY_MARKERS`][stepup.core.pytest.CAPABILITY_MARKERS] lists the markers,
each with the predicate that tests for its capability.
Most of these predicates are functions of `stepup.core.platform.oscompat`,
which code outside the tests can call as well.
`pytest --markers` shows the description of every marker.

The marker `heavy` is for a test that needs more CPU or memory than a GitHub Actions runner has.
The plugin only registers it, without deselecting the tests that carry it,
so that `pytest -m heavy` and an explicit selection keep working as usual.
A test suite with heavy tests deselects them by default in `pyproject.toml`.
Together with `--strict-markers`, which turns a misspelled marker into an error,
the options of pytest then read:

```toml
[tool.pytest.ini_options]
addopts = "--strict-markers -m 'not heavy'"
```
