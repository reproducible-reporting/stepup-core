---
description: >-
  Ship a program as a console_scripts entry point that runs as a step
  and still works when StepUp is not running.
---

# Console Scripts

<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

New console scripts are added to a Python package
using the standard `console_scripts` entry point mechanism,
e.g. as explained in the [Python Packaging User Guide](https://packaging.python.org/en/latest/specifications/entry-points/#console-scripts).

This is the recommended approach for scripts that can also work outside of StepUp,
e.g. wrappers of external tools.
Such scripts can still call functions from `stepup.core.api`,
as these are silent no-ops when StepUp is not running.
Set `STEPUP_DEBUG=1` to see these calls, which are then printed on standard error.

Install the relevant function as a `console_scripts` entry point in your package's `pyproject.toml`:

```toml
[project.scripts]
my-prog = "your.package.my_prog:main"
```

This can be paired with a [custom API function](api.md), e.g. in `your.package.api`:

```python
from stepup.core.api import run, shq
from stepup.core.path import StrPath, make_path_out
from stepup.core.stepinfo import StepInfo


def my_prog(path_txt: StrPath, dest: StrPath | None = None) -> StepInfo:
    path_out = make_path_out(path_txt, dest, ".out")
    return run(f"my-prog {shq(path_txt)} {shq(path_out)}", inp=path_txt, out=path_out)
```

When a user calls `my_prog()` in a workflow `plan.py`,
StepUp creates a step whose command starts with `my-prog ...`.
Upon execution, StepUp recognizes `my-prog` as a Python entry point and runs it in-process,
as described under [Command Dispatch](api.md#command-dispatch).

## Command-Line Arguments

A console script that is paired with an API function has a command line that resembles it.
The positional arguments are named after what they are, e.g. `template` or `notebook`,
and they are followed by `dest`, which has the same meaning as in the API function.
The script derives its output file from `dest` with
[`make_path_out()`][stepup.core.path.make_path_out],
and reports an invalid argument with `parser.error()`, which prints a usage error
instead of a traceback:

```python
import argparse
from collections.abc import Sequence

from stepup.core.exceptions import PathError
from stepup.core.path import make_path_out


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and check the command-line arguments of `my-prog`."""
    parser = argparse.ArgumentParser(
        prog="my-prog", description="Convert a text file to an output file."
    )
    parser.add_argument("txt", help="The text file.")
    parser.add_argument(
        "dest",
        nargs="?",
        help="Output destination: omitted, a directory with a trailing slash, or a file. "
        "When omitted, the output is written next to the text file, with the extension .out. "
        "When it is a directory, the output has the name of the text file, "
        "with the extension .out. "
        "A file must have the extension .out.",
    )
    args = parser.parse_args(argv)
    try:
        args.path_out = make_path_out(
            args.txt,
            args.dest,
            ".out",
            reject_existing_dir=True,
        )
    except PathError as exc:
        parser.error(str(exc))
    return args
```

A directory as `dest` requires a trailing slash, also on the command line,
so that its meaning does not depend on what exists on disk.

With `reject_existing_dir=True`, `make_path_out()` looks at the disk,
but only to improve the error message, never to change the output path.
It reports an existing directory without a trailing slash,
and suggests the destination with the slash.
Without it, the error would be a misleading one about the extension of the output,
or an `IsADirectoryError` when the output is written.
An API function does not pass `reject_existing_dir=True`,
because it runs while the plan is made,
and an unrecorded read of the disk would make the workflow graph depend on its state.

A console script handles an option without effect in the same way as its API function,
following [Options Without Effect](api.md#options-without-effect):
it rejects the option only when ignoring it would change the output.
For example, a resolution is ignored for a vector PDF,
but parameters for a notebook that is not executed are rejected,
because the output would then show results computed with other parameters.
The help of an option that may be ignored says when it is used,
e.g. "Only used with --execute.",
where the docstring of the API function says "Only used when `execute` is `True`."

## The Entry Point Function

The module of a console script has a function `main()`, which is the entry point,
followed by a function `parse_args()`, which builds the parser and checks the arguments.
Both take an optional `argv`, so that tests can call them.
`main()` is decorated with [`console_script()`][stepup.core.extapi.console_script],
which reports the expected errors of the script, as explained in [Errors](#errors):

```python
from stepup.core.extapi import check_input_file, console_script


@console_script("my-prog")
def main(argv: Sequence[str] | None = None) -> None:
    """Run the `my-prog` console script."""
    args = parse_args(argv)
    check_input_file(args.txt, "txt")
    ...
```

`main()` checks with [`check_input_file()`][stepup.core.extapi.check_input_file]
that the input files exist before the work starts.
In a step, this check always passes,
because StepUp only runs a step when its inputs exist.
When the script is run by hand, a wrong path is reported as an error message,
instead of a traceback or a confusing error of an external program
that cannot open the file.
The check applies to every input file on the command line
that the API function declares with `inp=`,
but not to a file that the script declares itself with [`amend()`][stepup.core.api.amend],
because such a file may not exist yet when the step starts.
The check is not part of `parse_args()`,
so that tests can parse the command of a step without creating its input files,
e.g. with [`parse_command()`][stepup.core.pytest.parse_command].

The return value of `main()` becomes the exit status of the step,
where `None` means success:

- Annotate `main()` with `-> None` when it reports a failure
  by raising an exception or by calling `sys.exit()`.
- Annotate it with `-> int` when it returns a nonzero status itself,
  and explain each status in a `Returns` section named `returncode`.

The docstring of `main()` is ``Run the `my-prog` console script.``,
with a `Returns` section when needed.
What the program does belongs in the `description` of the argument parser,
which `--help` shows.
The summary line of the module docstring repeats the first sentence of that `description`,
shortened when it does not fit on one line, e.g. "Convert a text file to an output file.",
so it is in the imperative mood, like the summary line of a function.
The summary line of the docstring of `parse_args()` is
``Parse and check the command-line arguments of `my-prog`.``

## Errors

A failure that the user can fix without changing the code of the script
is reported as a message without a traceback,
because a traceback from inside the script helps to fix none of them.
Such failures are not limited to wrong arguments or environment variables.
They also include an input file with unsuitable contents
and an external program that fails.

For these failures, the script raises a [`ReportedError`][stepup.core.exceptions.ReportedError]
or an exception class of its own that derives from it.
`console_script()` prints such an error as `my-prog: error: <message>` on standard error
and exits with status `1`, both in a step and when the script is run by hand.
With `STEPUP_DEBUG=1`, it shows the traceback instead, to find where the error was raised.

```python
from stepup.core.exceptions import ReportedError


class SpamError(ReportedError):
    """The input file of `my-prog` contains no spam."""
```

An exception class of shared code that console scripts call takes `ReportedError`
as an extra base, so that it does not have to be converted in every script.
[`StepUpError`][stepup.core.exceptions.StepUpError]
and [`ConfigError`][stepup.core.exceptions.ConfigError] of StepUp Core do so,
e.g. for an invalid argument of a function in `stepup.core.path`
or an invalid environment variable.
So do the errors that [`run_subprocess()`][stepup.core.extapi.run_subprocess] raises
for a program that fails or is not found.

Any other exception that leaves `main()` keeps its traceback, because it points at a bug.
For the same reason, a console script does not raise a
[`UsageError`][stepup.core.exceptions.UsageError] of its own.
That class is meant for errors in `plan.py` and other local scripts of a workflow,
and is normally raised through the functions of an `api` module.
Errors in the command line are reported with `parser.error()`,
as shown in [Command-Line Arguments](#command-line-arguments).

### Writing Output Files

StepUp creates the directories of the outputs of a step before the step runs,
but not when the script is run by hand,
nor for outputs that the step only declares when it runs.
Writing an output may also fail for reasons outside the script,
e.g. a file in place of a directory or a full disk.
`main()` therefore calls [`prepare_output_file()`][stepup.core.extapi.prepare_output_file]
for every output file before the work starts,
and wraps the code that writes it in
[`report_write_error()`][stepup.core.extapi.report_write_error]:

```python
from stepup.core.extapi import (
    check_input_file,
    console_script,
    prepare_output_file,
    report_write_error,
)


@console_script("my-prog")
def main(argv: Sequence[str] | None = None) -> None:
    """Run the `my-prog` console script."""
    args = parse_args(argv)
    check_input_file(args.txt, "txt")
    prepare_output_file(args.path_out)
    ...
    with (
        report_write_error(args.path_out),
        open(args.path_out, "w", encoding="utf-8", newline="\n") as fh,
    ):
        fh.write(result)
```

Both raise a `ReportedError` with a message such as
`Could not write sub/deeper/out.txt: Not a directory: sub`,
which names the output and, when it differs, the path that the operating system rejected.
`report_write_error()` takes extra exception types after the output file,
for libraries that raise their own exceptions for I/O errors.

## Step Info Files

An API function with the option `path_info` lets the step write its dependencies to a file,
e.g. to archive them with `make_inventory()` of StepUp Data.
The option is not required.
It matters for a script that amends its step with dependencies that follow-up steps also need,
because such dependencies are only found when the step runs, and are not known in `plan.py`.
The function adds `--info=PATH` to the command and declares the file as an output of the step.
The docstring of `path_info` starts with
"A JSON file to which the dependencies of the step are written when the step succeeds,
in the format of `dump_step_info()` of StepUp Core."
and the help of `--info` with "Write a step info file with the dependencies of the step",
followed by the specifics of the script and ", useful for archiving.",
and ends with "Only possible in a step of StepUp."

A step info file can only be written in a step,
because the dependencies declared in the plan are unknown when the script is run by hand.
`main()` checks this with [`check_in_step()`][stepup.core.extapi.check_in_step]
before the work starts,
and writes the file with [`write_step_info()`][stepup.core.extapi.write_step_info]
after the work is done.
The step info file is the exception to [Writing Output Files](#writing-output-files),
because `write_step_info()` creates its directory and reports a failure to write it:

```python
from stepup.core.extapi import check_in_step, console_script, write_step_info


@console_script("my-prog")
def main(argv: Sequence[str] | None = None) -> None:
    """Run the `my-prog` console script."""
    args = parse_args(argv)
    if args.info is not None:
        check_in_step("--info")
    ...
    if args.info is not None:
        write_step_info(args.info)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and check the command-line arguments of `my-prog`."""
    ...
    parser.add_argument(
        "--info",
        help="Write a step info file with the dependencies of the step, "
        "including the files that the text file includes, useful for archiving. "
        "Only possible in a step of StepUp.",
    )
    ...
```

Like `check_input_file()`, the check is not part of `parse_args()`,
so that tests can parse the command of a step outside a step.

## Network Access

A console script that downloads or uploads data honors `STEPUP_BUILD_OFFLINE`,
which it checks with [`is_offline()`][stepup.core.api.is_offline],
as explained in [Steps That Use the Network](api.md#steps-that-use-the-network).

## Testing the Conventions

[`ConventionTests`][stepup.core.pytest.ConventionTests]
(see [Testing an Extension](testing.md) for how to use it)
checks every `console_scripts` entry point whose function is in the package.
The function must be decorated with `console_script()`, which gets the name of the entry point,
and the module must have a `parse_args()` whose parser has that name as `prog`.
The name is then spelled the same in `pyproject.toml`, in the messages of errors and in `--help`.

A script that cannot follow these conventions is listed in `console_script_exceptions`
with a comment that gives the reason,
as StepUp Core does for `stepup`, which reports the errors of its subcommands itself.
An entry in `console_script_exceptions` that is not needed makes the test fail,
so that the list does not outlive its reasons.

```python
from stepup.core.pytest import ConventionTests


class TestConventions(ConventionTests):
    package = "stepup.spam"
    console_script_exceptions = (
        # A shortcut for another command, which has no parser of its own.
        "spam-short",
    )
```

## Examples

StepUp Core uses this same pattern itself.
For example, [`render_jinja()`][stepup.core.api.render_jinja]
creates a step whose command starts with `sc-render-jinja ...`,
which the step executor runs in-process because `sc-render-jinja` is itself a `console_scripts`
entry point.
