---
description: >-
  Test a StepUp extension package with the utilities of stepup.core.pytest,
  which run integration examples, written as described on this page,
  check the coding conventions of StepUp packages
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
  which that page explains together with the attributes that adapt the test to a package,
  and that the console scripts of the package follow the
  [conventions for console scripts](console_scripts.md#testing-the-conventions).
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
  and [`parse_command()`][stepup.core.pytest.parse_command]
  parses such a command with the parser of its console script,
  see [below](#api-functions).

The plugin also provides the fixture `path_tmp`,
which is the temporary directory of pytest's `tmp_path` as a `Path` of StepUp Core,
written with `/` as the only separator on every platform.

## Integration Examples

An integration example is a directory with a small StepUp project, e.g. `tests/examples/spam/`,
and a script `main.sh` that builds the project and checks the outcome.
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

`run_example()` copies the directory of the example to a temporary directory
and runs `main.sh` there.
Every file `expected_*` in the directory of the example is then compared to the file `current_*`
with the same suffix, which `main.sh` must have written,
e.g. `current_stdout.txt` to `expected_stdout.txt`.
The test fails when an output differs or when `main.sh` exits with a nonzero return code.
It then prints the differences, the return code of `main.sh`, the logs under `.stepup/`,
and `main.log`, which holds everything that `main.sh` wrote to stdout and stderr.
Because `main.sh` runs under `bash -x`,
`main.log` names the command on which the example stopped,
e.g. a `stepup` client that could not reach the director.

### Layout of an Example

An example contains at least the following files:

- `main.sh`: the script that runs the example, see [below](#writing-the-script-of-an-example).

- `plan.py`: the plan of the StepUp project.

- `expected_*`: the expected outputs,
  e.g. `expected_stdout.txt` for the output of `stepup build`
  and `expected_graph.txt` for the workflow graph that `stepup graph` writes.
  An output that is not deterministic gets no expected file,
  which may be the case for the output of `stepup build` with more than one worker.

- `.gitignore`: the files that StepUp and `main.sh` write,
  so that none of them is committed by accident.
  The [shell boilerplate](#the-shell-boilerplate-of-the-examples) removes these files
  when `main.sh` starts, so that a run by hand starts from a clean directory.
  Include at least the following:

    ```text
    .stepup/
    current_*
    # Add any other outputs here
    ```

Every script that StepUp runs as a step must have the executable bit set,
including `main.sh`, `plan.py` and any worker scripts like `work.py`.
Without it, the example fails immediately with "Permission denied".
Run `chmod +x` on each such file after creating it.

### Writing the Script of an Example

A minimal `main.sh` looks as follows:

```bash
#!/usr/bin/env -S bash -x
source ../example.rc

sb -j 1 -w & # > current_stdout.txt &
PID=$!
stepup wait
stepup graph current_graph
stepup join

set +e; wait $PID; RETURNCODE=$?; set -e
[[ "${RETURNCODE}" -eq 0 ]] || exit 1

[[ -f result.txt ]] || exit 1
```

- The shebang line runs bash in verbose mode, which writes the trace of every command to `main.log`.

- `source ../example.rc` loads the
  [shell boilerplate](#the-shell-boilerplate-of-the-examples) that StepUp Core ships.

- `sb` is short for `stepup build`, and it is started in the background
  with a commented-out redirect.
  `run_example()` removes the `& #` of every line that starts with `sb` or `stepup`,
  so that the reporter output is captured in `current_stdout.txt`
  and compared to `expected_stdout.txt`.
  When `main.sh` is run by hand, the output goes to the terminal.
  Every option of `stepup build` can also be given to `sb`, e.g. to raise the log level:

    ```bash
    sb --log-level=INFO -j 1 -w & # > current_stdout.txt &
    ```

- The following subcommands of `stepup` interact with the running director
  and inspect the state of the workflow at well-defined points in time:
    - `stepup wait` waits until the builder has finished all pending steps.
      `stepup wait -u <file>` (`--update`) waits for an update or the creation of `<file>`
      instead, and `stepup wait -d <file>` (`--delete`) for its deletion.
    - `stepup rebuild` makes the director start another build phase,
      e.g. after a change to a file.
    - `stepup graph <prefix>` writes the current workflow graph to `<prefix>.txt`,
      which is compared to `expected_<prefix>.txt`.
      Call `stepup wait` first to reach a stable state.
    - `stepup join` waits for the builder to become idle and stops the director.
    - `stepup shutdown` stops the director after the running steps have finished.
    - `stepup clean ...` removes outputs of StepUp.
      Its output can be redirected to `current_cleanup.txt`
      and compared to `expected_cleanup.txt`.

- After `stepup join`, the script waits for `stepup build` and checks its return code.
  It is **0** when all steps succeeded,
  and otherwise a sum of the bits documented in [Return Codes](../reference/returncode.md).
  Never assert a bare number:
  the boilerplate defines one shell constant per bit
  (`RETURN_CODE_INTERNAL`, `RETURN_CODE_INTERRUPTED`, `RETURN_CODE_FAILED`,
  `RETURN_CODE_WARNING`, `RETURN_CODE_PENDING`, `RETURN_CODE_DRAINED`),
  which say what the example expects instead of leaving the reader to decode a literal.
    - When a step is expected to fail, assert the return code
      and look for the failure in the fail log:

        ```bash
        [[ "${RETURNCODE}" -eq "${RETURN_CODE_FAILED}" ]] || exit 1
        grep "expected error text" .stepup/fail.log
        ```

    - Combine bits with an arithmetic expansion.
      A step that fails without `--keep-going` also drains the scheduler,
      which is the most common combination:

        ```bash
        [[ "${RETURNCODE}" -eq $((RETURN_CODE_FAILED | RETURN_CODE_DRAINED)) ]] || exit 1
        ```

- Lines of the form `[[ -f ... ]] || exit 1` and `[[ ! -f ... ]] || exit 1`
  check that files are present or absent after a run,
  e.g. that a failed step did not produce its outputs.

To simulate a change to a file between two build phases
without modifying the committed source files,
commit numbered variants of the file, e.g. `plan1.py` and `plan2.py`,
and copy them to the working name `plan.py` at the right moment in `main.sh`:

```bash
cp plan1.py plan.py        # first phase
sb -j 1 -w & # > current_stdout1.txt &
stepup wait
...

cp plan2.py plan.py        # second phase, triggers a rerun
stepup wait -u plan.py
stepup rebuild
stepup wait
```

The working name is then listed in `.gitignore` as well:

```text
.stepup/
current_*
plan.py
```

### How Outputs Are Compared

`run_example()` cleans up the outputs before comparing them,
so that they do not depend on the machine, the run or the platform:

- Every example runs with `STEPUP_BUILD_DURATION=0`, whatever the environment of `pytest`,
  because measured durations affect the order in which ready steps run.
  Durations declared in `plan.py` with `step(..., duration=...)` are still used.
  An example that needs measured durations passes `--duration` to `sb`,
  which takes precedence over the environment variable.
- Every example runs with `STEPUP_DEBUG=1`,
  which makes the internal consistency checks of StepUp fatal.
- The body of the "Standard error" page in the output of `stepup build`
  is replaced by `(stripped)`,
  because the standard error varies across platforms and Python versions.
  To assert specific text on the standard error or output of a step,
  `grep` it in `.stepup/success.log` from within `main.sh`,
  which keeps the full reporter output.
- On a platform without permission bits of files, which is Windows,
  the file modes and the digests of step hashes are not compared.
  The digests of files are compared on every platform.

Glob patterns in `plan.py` match only files of the workflow itself,
never the files that `main.sh` writes, such as `current_stdout.txt` or `current_graph.txt`.
The output of the example would otherwise depend on how the file watcher reports
the writes to those files, which differs between platforms.
When a pattern would cover them, put the files it should match in a subdirectory.

### Portable Scripts

The scripts of an example must run on every platform on which the tests run.

On macOS, bash is version 3.2, and the command-line tools are the BSD versions.
For example, `wait -f` and `stat -c` do not exist there,
and `wc -l` pads its count with spaces.

On Windows, `run_example()` runs `main.sh` with the bash and the tools of Git for Windows:

- Run Python as `python3`, in `main.sh` and on the shebang lines of scripts.
  Windows has no such program, so `run_example()` puts a wrapper with that name on `PATH`,
  as a user must do to run a step with `shell=True` that starts such a script,
  see [Platforms](../platforms.md).

- A Python script whose output is compared, or redirected to a file of the workflow,
  writes lines that end in `\n`:
  it opens files with `encoding="utf-8", newline="\n"`,
  and calls `sys.stdout.reconfigure(newline="\n")` before it prints to a redirected output.
  Windows ends lines with `\r\n` otherwise, which changes the digests in the expected output.

- Take the separator of a list of paths from `os.pathsep`,
  when StepUp or a script splits the list.

- Check out the files with LF line endings on every platform,
  with the following line in the `.gitattributes` of the repository:

    ```text
    * text=auto eol=lf
    ```

    With CRLF, the digests and sizes of files in the expected output differ,
    and `main.sh` itself fails in bash.

- Git for Windows converts POSIX-looking arguments of a native program,
  such as `/opt` or `--prefix=/usr`, to Windows paths.
  An example that needs the literal text sets `MSYS_NO_PATHCONV=1` for that command.

- Git for Windows converts POSIX paths in the environment of a Windows program,
  such as `${PWD}`, to Windows paths, also in a list of paths separated by colons.
  It leaves a list with an empty item alone, so write
  `"${PWD}/pkgs${PYTHONPATH:+:${PYTHONPATH}}"` instead of `"${PWD}/pkgs:${PYTHONPATH}"`.

- Python prints the file names of a traceback with backslashes,
  so a `grep` for such a name accepts both separators.

- An example that cannot work without permission bits, symbolic links or another feature
  that Windows lacks is skipped with the matching
  [capability marker](#capability-and-resource-markers),
  with a comment that gives the reason.

### Regenerating Expected Outputs

When the environment variable `STEPUP_OVERWRITE_EXPECTED` is set to a true value, e.g. `1`,
`run_example()` writes the outputs to the expected files instead of comparing them:

```bash
STEPUP_OVERWRITE_EXPECTED=1 pytest tests/test_examples.py -k spam
```

Only the expected files that already exist are written,
so a new example needs an empty `expected_*` file for every output that it compares,
e.g. `expected_stdout.txt` and `expected_graph.txt`,
and for every phase of an example with several phases,
e.g. `expected_stdout1.txt` and `expected_stdout2.txt`.
Without these placeholders, nothing is written.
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

A command that is only compared as a string can still be wrong for the console script,
e.g. because of a missing option, a quoting error or a check that only the script performs.
[`parse_command()`][stepup.core.pytest.parse_command]
finds the console script named by the first word of the command,
and returns what the `parse_args()` of its module makes of the remaining words.
A test can then check that the script derives the same arguments as the API function:

```python
from stepup.core.pytest import parse_command


def test_spam_round_trip(run_calls: list[RunCall]):
    spam("eggs.txt", "out/")
    args = parse_command(run_calls[0])
    assert args.path_spam == "eggs.txt"
    assert args.path_out == run_calls[0].kwargs["out"] == "out/eggs.txt"
```

This works because `parse_args()` does not check that the input files exist,
as explained in [The Entry Point Function](console_scripts.md#the-entry-point-function).
When the parser rejects the command, `parse_command()` raises an `AssertionError`,
and its message from `parser.error()` is in the captured standard error.

## The Shell Boilerplate of the Examples

Every `main.sh` of an integration example starts with `source ../example.rc`,
which loads the shell boilerplate that StepUp Core ships as
[`EXAMPLE_RC`][stepup.core.pytest.EXAMPLE_RC].
It stops what `main.sh` leaves running in the background when it exits,
and it defines the bits of the [return code](../reference/returncode.md) of `stepup build`
as shell constants, e.g. `RETURN_CODE_FAILED`.
It also removes the files listed in the `.gitignore` of the example, before the example runs.
`run_example()` copies it next to the directory in which it runs the example,
so an extension does not keep a copy of its own.

The boilerplate installs a trap on `EXIT` that stops the background processes of `main.sh`,
e.g. `sb ... &` after a failed command, and then calls the shell function `cleanup`.
An example that needs a teardown of its own, such as removing a temporary directory,
redefines `cleanup` after sourcing `example.rc`.
It never sets a trap on `EXIT` itself, because that would replace the one of the boilerplate.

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
