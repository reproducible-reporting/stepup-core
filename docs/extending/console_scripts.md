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
from stepup.core.path import StrPath
from stepup.core.stepinfo import StepInfo


def my_prog(path_inp: StrPath, dest: StrPath) -> StepInfo:
    return run(f"my-prog {shq(path_inp)} {shq(dest)}", inp=path_inp, out=dest)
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
    parser = argparse.ArgumentParser(prog="my-prog")
    parser.add_argument("inp", help="The input file.")
    parser.add_argument(
        "dest",
        nargs="?",
        help="Output destination: omitted, a directory (with a trailing slash) or a file.",
    )
    args = parser.parse_args(argv)
    try:
        args.path_out = make_path_out(args.inp, args.dest, ".out", reject_existing_dir=True)
    except PathError as exc:
        parser.error(str(exc))
    return args
```

A directory as `dest` requires a trailing slash, also on the command line,
so that its meaning does not depend on what exists on disk.
With `reject_existing_dir=True`, `make_path_out()` reports an existing directory
without a trailing slash, and suggests the destination with the slash.
Without it, the error would be a misleading one about the extension of the output,
or an `IsADirectoryError` when the output is written.
An API function does not pass `reject_existing_dir=True`,
because it runs while the plan is made,
and an unrecorded read of the disk would make the workflow graph depend on its state.

## The Entry Point Function

The module of a console script has a function `main()`, which is the entry point,
followed by a function `parse_args()`, which builds the parser and checks the arguments.
Both take an optional `argv`, so that tests can call them:

```python
def main(argv: Sequence[str] | None = None) -> None:
    """Run the `my-prog` console script."""
    args = parse_args(argv)
    ...
```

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
The summary line of the docstring of `parse_args()` is
``Parse and check the command-line arguments of `my-prog`.``

## Examples

StepUp Core uses this same pattern itself.
For example, [`render_jinja()`][stepup.core.api.render_jinja]
creates a step whose command starts with `sc-render-jinja ...`,
which the step executor runs in-process because `sc-render-jinja` is itself a `console_scripts`
entry point.

A console script that downloads or uploads data honors `STEPUP_BUILD_OFFLINE`,
which it checks with [`is_offline()`][stepup.core.api.is_offline],
as explained in [Steps That Use the Network](api.md#steps-that-use-the-network).
