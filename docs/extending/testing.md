---
description: >-
  Test a StepUp extension package with the utilities of stepup.core.pytest,
  which run integration examples, check the coding conventions of StepUp packages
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
  and compares the files it produces to the expected ones in the source directory.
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
