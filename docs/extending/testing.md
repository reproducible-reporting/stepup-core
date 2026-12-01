---
description: >-
  Test a StepUp extension package with the utilities of stepup.core.pytest,
  which run integration examples and check the coding conventions of StepUp packages.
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

    Set `example_rc = None` in the subclass when the test suite has no integration examples.
    Add the following line to `conftest.py`,
    so that the failing assertions explain themselves,
    and so that pytest reports the output of failed examples legibly on Windows:

    ```python
    pytest_plugins = ("stepup.core.pytest",)
    ```
