<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: LGPL-3.0-or-later
-->

# Examples

Each subdirectory of `examples` contains a short example of how to use StepUp.
The script `main.sh` executes the whole example.
Example directories also contain a `README.txt` file describing what is being demonstrated.

All examples are included in the test suite,
for which some technicalities are required in the `main.sh` scripts.
These technical details are not relevant for understanding how StepUp works,
so you may ignore them when you just use them as a reference for how to make something with StepUp.
(Some examples are pathological edge cases, not intended as templates for real use cases.)

## Writing an Example

The conventions for writing an example are the same for StepUp Core and its extensions,
so they are documented in
[Testing an Extension](../../docs/extending/testing.md#integration-examples).
This covers the layout of an example, the script `main.sh`,
how the outputs are compared, the rules for portable scripts,
and how the expected outputs are regenerated.

The following conventions only apply to the examples of StepUp Core:

- **Register the example** in the `EXAMPLES` list at the top of `tests/test_examples.py`,
  from which `test_example` is parametrized.
  Examples are *not* auto-discovered from this directory,
  but forgetting to register one is not silent:
  the guard tests `test_examples_list_has_all_dirs` and `test_examples_list_has_no_extra`
  fail when `EXAMPLES` and the directories under `tests/examples/` disagree.

- A smaller set of examples also has a `test_plan` test in `tests/test_examples.py`,
  which runs `plan.py` directly as an ordinary Python script (without StepUp) to verify
  that plan scripts do not raise exceptions when executed standalone.
  To exercise the `plan.py` of a new example in this way, add its name to that list as well.

- CI runs the whole example suite twice on Linux and macOS,
  once with `STEPUP_BUILD_FORKSERVER=1` and once with `STEPUP_BUILD_FORKSERVER=0`,
  so an example must pass under **both** the forkserver and the
  plain-subprocess execution paths.
  Do not pin `forkserver` in a per-example `stepup.toml`
  unless the example is specifically about one path.
  Windows has no forkserver, so the examples run there once, with plain subprocesses.

- An example that cannot work without permission bits, symbolic links or another feature
  that Windows lacks is listed in the matching `EXAMPLES_REQUIRE_*` set
  in `tests/test_examples.py`, with a comment that gives the reason.
  Examples of the portable alternatives are `env_vars_multi`,
  which takes the separator of a list of paths from `os.pathsep`,
  and `error_debug_traceback`, whose `grep` for a file name in a traceback
  accepts both separators.

- `example.rc` is part of the package, at `stepup/core/example.rc`.
  Edit it there, because `tests/examples/example.rc` is a generated copy, ignored by git.
  `tests/test_pytest.py` keeps its `RETURN_CODE_*` constants in sync with the `ReturnCode` enum.
