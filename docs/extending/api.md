---
description: >-
  Bundle your own step-generating functions in a package,
  building on stepup.core.api, stepup.core.extapi and stepup.core.path.
---

# Custom API Functions

<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

This is the most common way to extend StepUp Core.
It is essentially the same as writing helper functions
explained in the [No Rules](../getting_started/no_rules.md) tutorial.
The main difference is that the functions are bundled in a Python package,
which makes it easier to share and reuse these functions.

The following modules of StepUp Core facilitate the implementation of such new API functions:

- [`stepup.core.api`](../reference/stepup.core.api.md) provides
  Basic (and Composite) API functions.

    For example, the [`run()`][stepup.core.api.run] function,
    also used by end users to define new steps in their `plan.py` files,
    is convenient for extension developers.
    It can be used to write a specialized function to submit a step for a specific software package,
    with some extra logic to handle the software package's specific requirements.

- [`stepup.core.extapi`](../reference/stepup.core.extapi.md) contains some low-level utilities,
  which are useful for implementing new API functions.
  (These are also used internally by StepUp Core to implement the API functions in `stepup.core.api`.)

- [`stepup.core.path`](../reference/stepup.core.path.md)
  offers higher-level path manipulation utilities
  (see [Path Manipulation](#path-manipulation) below).

- [`stepup.core.exceptions`](../reference/stepup.core.exceptions.md)
  defines the exceptions raised by the functions above,
  e.g. [`PathError`][stepup.core.exceptions.PathError]
  and [`EnvVarError`][stepup.core.exceptions.EnvVarError],
  so callers can catch them selectively instead of a generic `ValueError`.

- [`stepup.core.converters`](../reference/stepup.core.converters.md)
  converts the value of an option or an environment variable,
  e.g. [`boolean()`][stepup.core.converters.boolean] interprets `yes` or `0`
  in the same way as StepUp Core does for its own settings.

A few things to keep in mind:

- API functions that (indirectly) call the [`step()`][stepup.core.api.step] function
  should always return the resulting [`StepInfo`][stepup.core.stepinfo.StepInfo] object.
- Keep the computational cost of the API function low.
  They should only be used to plan the execution of a step
  and not perform any of the actual work.
- If the step runs a Python script or program, make sure you keep `shell=False` in the `step()` call.
  StepUp will then run it in-process via the forkserver when available,
  without spawning a new Python interpreter.
- When a new API function runs a corresponding new [Console Script](console_scripts.md),
  make the Python API and the command-line interface as consistent and similar as possible.
  This makes it easier to understand how the API calls in `plan.py`
  relate to the commands executed in a workflow.

## Signatures of API Functions

The API functions of an extension are called in `plan.py` together with those of StepUp Core,
so their arguments follow the conventions of [`step()`][stepup.core.api.step]
and [`run()`][stepup.core.api.run].
`ConventionTests` in `stepup.core.pytest` checks these conventions,
see [Testing the Signatures](#testing-the-signatures).

### Positional and Keyword-Only Arguments

The paths of the files that a step is about, usually its main inputs, are positional arguments.
They are followed by the destination `dest`, if the function has one.
The options that the API functions of StepUp Core have as well
are keyword-only wherever they appear:
`inp`, `env`, `out`, `vol`, `workdir`, `optional`, `resources`, `duration` and `path_info`.
Make the other options keyword-only too, so that a call in `plan.py` names them,
even though the test only checks the options in this list.

### Order of the Keyword-Only Arguments

The keyword-only arguments come in the same order in every package,
so that the signatures in the reference pages of all packages read alike:

1. the options of `step()` that the function has: `inp`, `env`, `recheck`, `out`, `vol` and
   `workdir`, in this order,
2. the options of the function itself,
3. `path_info`,
4. `optional`, `resources` and `duration`, in this order.

The options in the command of the step follow the order of the signature,
see [Building the Command](#building-the-command),
and so do the arguments in the parser of the console script,
so that its help lists them in the same order as the reference page of the API function.

A few arguments of StepUp Core itself take the place of one in this list.
`need` of [`step()`][stepup.core.api.step] and `planning` of [`call()`][stepup.core.api.call]
take the place of `optional`, because they select the same thing.
The deprecated `step_info` of [`script()`][stepup.core.api.script] takes the place of `path_info`.
Other options of StepUp Core, such as `shell`, are options of the function itself.

### Names of Path Arguments

- **An argument with the same meaning as in `step()` keeps its short name:**
  `inp`, `out`, `vol` and `workdir`, and `dest` for the destination.
  Users know these names from StepUp Core, so `path_workdir` or `paths_inp` is an error.
- **Every other path argument has a long name**,
  which is `paths` or starts with `path_` or `paths_`, e.g. `path_tex` or `paths_css`.
  This holds for positional arguments as well.
  The long form keeps a path apart from the object that the file holds.
  For example, the file to which a step writes its [`StepInfo`][stepup.core.stepinfo.StepInfo]
  is an option `path_info`, so that a call
  `step_info = convert_jupyter("demo.ipynb", path_info="demo.json")`
  does not use the same name for the returned object and for the file.

An argument is a path argument when its annotation is `StrPath`,
optional or not, or an iterable of it, e.g. `StrPath | Iterable[StrPath]`,
see [Path Coercion](#path-coercion).
A mapping, e.g. `dict[str, StrPath]`, is not a path argument.

The long names do not apply to StepUp Core itself,
whose positional arguments are named after what they are, e.g. `command` of `run()`
or `src` and `dst` of [`copy()`][stepup.core.api.copy].
The deprecated `step_info` argument of [`script()`][stepup.core.api.script]
does not follow them either.

### The Destination Argument

For StepUp extensions, it is recommended to name the destination parameter `dest`,
as [`make_path_out()`][stepup.core.path.make_path_out] does,
and to place it right after the positional input path(s) and before the keyword-only arguments.
Additional input paths may be passed as keyword-only arguments.
Give `dest` the default `None` when the function can derive a sensible output path from its input.
For example, `convert_svg(path_svg, dest=None)` can write a PNG file next to the SVG file.
Make `dest` required when there is no such default,
for example when the derived path would be the input itself,
or when there is no single input to derive it from.
Describe in the docstring which destinations `dest` accepts
and which file extensions the output may have.
StepUp Core's `copy()` names its destination `dst` instead,
because it pairs with `src`, as in `shutil.copy()`.

### When to Offer `optional`

An API function need not have an argument `optional`,
but when it has one, it is keyword-only.

An optional step only runs when a step that needs one of its outputs runs.
So `optional` only makes sense for a step whose outputs are likely to be inputs of follow-up steps,
because those steps then decide whether the optional step is needed.
A step whose main job is something other than writing its outputs
is needed for that job, not for its outputs, which are then mostly side effects.
For example, `check_hrefs()` in StepUp Report checks links,
and `sync_zenodo()` in StepUp Data uploads files to Zenodo,
so neither of them has an argument `optional`.

### Docstrings of API Functions

The docstring of an API function is the text of its reference page,
which users read side by side with those of the other packages.
It uses the NumPy style, with the sections `Parameters`, `Returns`, `Raises` and `Notes`,
and it repeats the following paragraphs word for word,
so that the same argument is explained in the same way everywhere:

- **`optional`, `resources` and `duration`** each have a standard paragraph,
  as in the example below.
  StepUp Core explains these options in `step()`, to which the standard paragraphs refer,
  so that its other functions refer to `step()` for them as a group.
- **The `Returns` section** names the result `step_info`,
  and explains it as "Holds relevant information of the step, useful for defining follow-up steps."
- **The `Notes` section** says when the environment variables in the path arguments
  are substituted, with the paragraph in the example below.
- **`dest`** starts with "Output destination:" followed by what it may be,
  e.g. "`None`, a directory with a trailing slash, or a file.",
  and then has one sentence for each of these cases, in the same order.
  When `dest` can only be a file, the extension is part of the first sentence,
  e.g. "Output destination: a file with the extension `.pdf`."
  The help of `dest` in the parser of the console script has the same sentences,
  with "omitted" in place of `None`.
- **A default that is read from an environment variable** is phrased in one of two ways.
  When `None` only means that the argument is not given,
  the sentence is "The default is `${STEPUP_SPAM_DPI}`, or `96` when the variable is not set."
  When an empty or false value has a meaning of its own,
  e.g. an empty list of additional arguments for a program,
  or when the variable is not a dependency of the step,
  the sentence names the console script that reads the variable:
  "When `None`, `spam-convert-svg` uses `${STEPUP_SPAM_ARGS}`, split like a shell command,
  or no additional arguments when the variable is not set."
  When the variable is not a dependency of the step, the next sentence is
  "Changing `STEPUP_SPAM_TIMEOUT` does not make the step run again."
- **An option that may have no effect** says when it is used,
  see [Options Without Effect](#options-without-effect).
- **`path_info`** starts with the sentence given in
  [Step Info Files](console_scripts.md#step-info-files).

For example, the docstring of `convert_svg()`, whose console script reads the resolution from
the variable `STEPUP_SPAM_DPI`, looks as follows:

```python
from stepup.core.path import StrPath
from stepup.core.stepinfo import StepInfo


def convert_svg(
    path_svg: StrPath,
    dest: StrPath | None = None,
    *,
    dpi: int | None = None,
    optional: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Convert an SVG file to a PNG file.

    Parameters
    ----------
    path_svg
        The SVG file to convert.
    dest
        Output destination: `None`, a directory with a trailing slash, or a file.
        When `None`, the output is written next to `path_svg`, with the extension `.png`.
        When `dest` is a directory, the output has the name of `path_svg`,
        with the extension `.png`.
        A file must have the extension `.png`.
    dpi
        The resolution of the PNG file in dots per inch.
        The default is `${STEPUP_SPAM_DPI}`, or `96` when the variable is not set.
    optional
        When `True`, the step is only executed when needed by other steps.
    resources
        Named resources required to run this step, e.g. `{"gpu": 1}`.
        See `stepup.core.api.step()` for details.
    duration
        An initial estimate of the step's wall time in seconds.
        See `stepup.core.api.step()` for details.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.

    Raises
    ------
    PathError
        When `path_svg` does not have the extension `.svg`,
        or when `dest` is a file without the extension `.png`.

    Notes
    -----
    Environment variables in all path arguments are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.
    """
```

### Testing the Signatures

[`ConventionTests`][stepup.core.pytest.ConventionTests]
checks the signatures of the functions in `__all__` of the module `api` of a package
(see [Testing an Extension](testing.md) for how to use it),
and reports every argument that is not keyword-only, is out of order or has the wrong name,
following the conventions above.
It does not check the docstrings.
It only compares the order of the keyword-only arguments,
and treats every name that is not listed in
[Order of the Keyword-Only Arguments](#order-of-the-keyword-only-arguments)
as an option of the function itself.
Two arguments in the wrong order are both reported.
Other names in `__all__`, e.g. classes, are not checked.
The following attributes of a subclass adapt the test to a package:

- `api_exceptions` lists the arguments that are exempt from all conventions,
  as `function.argument`, each with a comment that gives the reason.
  They are also left out when the order of the other arguments is compared.
  An exception that is not needed makes the test fail,
  so that the list does not outlive its reasons.
- `api_module` names another module, relative to the package,
  or skips the test when it is `None`.
- `api_long_path_names = False` stops the test from requiring the long names,
  which StepUp Core itself does.

An argument that names an executable is a typical exception,
because it is usually the name of a program on the `PATH`, not a file in the workflow.
Another one is a path that is the subject of the step but has a short name,
such as the job directory `workdir` of `sbatch()` in StepUp Queue, which is positional:

```python
from stepup.core.pytest import ConventionTests


class TestConventions(ConventionTests):
    package = "stepup.spam"
    api_exceptions = (
        # The program is looked up in PATH unless it is given as a path.
        "compile_spam.spam",
    )
```

## Checking Arguments

An API function should reject an invalid argument with an exception
instead of defining a step that is bound to fail.
Such a check looks only at the arguments themselves,
e.g. the value of an option or the extension of a path.
[`make_path_out()`][stepup.core.path.make_path_out] checks a destination in the same way.
A helper function that checks an argument returns nothing,
so that its callers cannot mistake it for a conversion,
unless it also computes a value that its callers need,
as `check_extension()` returns the extension.

An extension is recognized in any case, e.g. `scan.PDF` as a PDF file.
In an API function and in its console script,
check the extension of a path argument
with [`check_extension()`][stepup.core.path.check_extension],
which raises a `PathError` that names the argument:

```python
extension = check_extension(path_src, [".md", ".html"], "path_src")
```

Call it after the substitution of the environment variables, as for any other check.

Check the extension of every path argument whose format is known,
also for an auxiliary file such as a configuration, a style sheet or a step info file,
and also when a step would not fail on a file with another extension.
A wrong extension is almost always a mistake, e.g. two arguments in the wrong order,
and the step may then quietly give another result than intended.

It returns the extension in lower case.
Use that result wherever the extension selects what the step does, e.g. its output format,
so that the code after the check treats a file in the same way as the check did.
Where an extension only selects behavior and is not checked,
compare it with the result of [`lower_extension()`][stepup.core.path.lower_extension].

An API function never opens a file passed as an argument to check its contents,
and never requires such a file to exist.
The function only plans a step,
and its input files may still have to be built by other steps when `plan.py` runs.
Whether a file exists at that point depends on the order in which the steps run,
which must not affect the workflow.
A check that reads a file would also not be recorded as a dependency,
so it would not be repeated when the file changes.
The contents of the files are checked by the program that the step runs,
e.g. the [console script](console_scripts.md) that belongs to the API function.

A file is only read during planning when the plan itself depends on its contents,
e.g. a file that lists the steps to define,
or the variables loaded by [`loadns()`][stepup.core.api.loadns].
The calling step is then amended with that file as an input,
so that the plan is made again when the file changes.
Call `amend(inp=...)` before reading the file,
for the reasons given in [Dynamic Dependencies](../advanced_topics/dynamic_dependencies.md).

### Which Exception to Raise

An API function raises a [`StepUpError`][stepup.core.exceptions.StepUpError]
for every argument it rejects, including an argument of the wrong type.
Where one of its subclasses fits better, e.g. `PathError` for a path, raise that subclass instead.
A `StepUpError` is a [`UsageError`][stepup.core.exceptions.UsageError],
which StepUp reports as a short message without a traceback,
because the user can fix it in `plan.py`.

The message names the argument in backticks, says what it must be,
and ends with the value that was given,
e.g. "`duration` must be a finite non-negative number, got -1.0."
A function that does not know the name of the argument puts a short description in its place,
e.g. "A glob pattern must not be empty."
A `TypeError` would get a full traceback, which StepUp keeps for bugs in StepUp itself.

Check the type of an argument only where the function has to tell types apart,
e.g. a `resources` argument that is either a string or a dict,
or where an argument of the wrong type would otherwise end up in a step that is bound to fail.
For example, a float or a boolean passed for an option that the console script parses
with `type=int` ends up in the command and makes the step fail.
[`check_positive_int()`][stepup.core.extapi.check_positive_int],
[`check_non_negative_int()`][stepup.core.extapi.check_non_negative_int] and
[`check_non_negative_float()`][stepup.core.extapi.check_non_negative_float]
reject such values with a `StepUpError`.
The type annotations cover everything else.

Two cases keep their `TypeError`:

- A call that does not match the signature, e.g. a missing argument, which Python reports itself.
  An API function that takes `*args` raises a `TypeError` too,
  when it gets the wrong number of positional arguments.
- A helper that only extension code calls, such as `run_subprocess()`,
  because a wrong type passed to it is a bug in the extension and not in `plan.py`.

### Options Without Effect

An option may have no effect for some steps,
e.g. a resolution when the output is a vector PDF,
or a timeout when no code is executed.
An API function rejects such an option only when ignoring it
would make the output differ from what the call asks for,
and ignores it otherwise.
For example, parameters for a notebook that is converted without executing it are rejected,
because the result would show the outputs stored in the notebook,
which were computed with other parameters,
and nothing would tell the user.

Ignoring the other options keeps plans simple,
because a plan often passes the same options to several calls,
e.g. `resolution=300` in a loop over a PDF and a PNG output.
Such an option is a default at the scope of the plan,
and it behaves like a default from an environment variable,
which never makes a step fail that does not use it
(see [Reading a Variable](env_vars.md#reading-a-variable)).

An ignored option is left out of the command,
so that changing it does not make the step run again.
Its value is still checked, e.g. `resolution=0` is an error also for a PDF output,
because that check only looks at the argument itself.
The docstring of such an option says when it is used,
with a sentence such as "Only used when `execute` is `True`."

## Building the Command

An API function builds the command of its step as a list `parts`,
with one element for each argument of the command,
and joins it with spaces in the call of `run()` or `step()`:

```python
import shlex

from stepup.core.api import run, shq, subs_env_vars
from stepup.core.path import StrPath, check_extension, make_path_out
from stepup.core.stepinfo import StepInfo


def render_svg(
    path_svg: StrPath,
    dest: StrPath | None = None,
    *,
    dpi: int = 96,
    title: str | None = None,
) -> StepInfo:
    with subs_env_vars() as subs_env:
        su_path_svg = subs_env(path_svg)
        su_dest = subs_env(dest)
    check_extension(su_path_svg, ".svg", "path_svg")
    path_out = make_path_out(su_path_svg, su_dest, ".png")
    parts = ["my-render-svg", shq(su_path_svg), shq(path_out)]
    if dpi != 96:
        parts.append(f"--dpi={dpi}")
    if title is not None:
        parts.append(f"--title={shlex.quote(title)}")
    return run(" ".join(parts), inp=su_path_svg, out=path_out)
```

The command follows these rules:

- **The program comes first**, followed by the positional arguments
  and then by the options, both in the order of the signature.
- **An option is written as `--option=value`**, and only when its value differs from the default.
  An option added in a later release then leaves the commands of existing steps unchanged,
  so that these steps do not run again.
  An option that takes several values is written with spaces, e.g. `--css a.css b.css`,
  and is still a single element of `parts`.
- **Paths are quoted with [`shq()`][stepup.core.api.shq]**,
  which also accepts a list of paths.
  Other strings are quoted with `shlex.quote()`.
  A number and a value that was checked against a fixed set of names need no quotes.

The local variables have the same names in every package, so that the API functions read alike.
An argument after the substitution of the environment variables is `su_` followed by its name,
the result of `make_path_out()` is `path_out`,
and a list for the `inp` or `out` argument of `run()` is `paths_inp` or `paths_out`.
These names are only for local variables,
see [Names of Path Arguments](#names-of-path-arguments) for the arguments themselves.

## Command Dispatch

When a step executes, StepUp's executor automatically selects how to run the command.
The dispatch logic depends on the `shell` flag passed to [`step()`][stepup.core.api.step]
and the form of the command string:

- **Shell mode** (`shell=True`):
  The full command string is passed to a POSIX shell,
  which is `/bin/sh` on Linux and macOS
  and [one that StepUp looks for](../installation.md#posix-shell-on-windows) on Windows,
  unless the environment variable `STEPUP_SHELL` names another one.
  Shell features such as pipes and redirections are available.

- **Built-in copy** (`shell=False` and the command is exactly `cp -p SRC DST`):
  StepUp copies the file itself, without starting a process.
  This is the command of the steps that [`copy()`][stepup.core.api.copy] creates.

- **Python script** (`shell=False` and the first word ends in `.py`):
  The script is executed via a Python wrapper that auto-detects local imports
  and amends them as step inputs.

- **Python entry point** (`shell=False`, no slashes in the first word,
  and the command matches a `console_scripts` entry point in the current Python environment):
  The entry point function is called in-process via the forkserver when available,
  avoiding the overhead of spawning a new Python interpreter.
  If the executable belongs to a different Python environment, a warning is printed
  and execution falls back to a direct execution.

- **Direct execution** (all other cases):
  The command is executed directly without a shell.
  This is the fastest and safest mode for non-Python commands.

Extension developers should keep this dispatch logic in mind and
prefer `shell=False`:
either rely on the Python entry point mechanism to benefit from the forkserver,
or execute external commands directly.

## Extension Utilities

The [`stepup.core.extapi`](../reference/stepup.core.extapi.md) module provides
some reusable low-level functions for extension developers.
The first three below, `subs_env_vars()`, `track_amend()` and `get_amended_info()`,
live in [`stepup.core.api`](../reference/stepup.core.api.md) instead,
because they share state with `amend()`.

### Environment Variable Substitution

Use [`subs_env_vars()`][stepup.core.api.subs_env_vars] in any custom API function that
accepts path arguments that may contain shell variable references (e.g. `${MYDIR}/file.txt`).
It yields an [`EnvSubstitutor`][stepup.core.api.EnvSubstitutor] that performs the substitution
and automatically tracks which variables were used,
amending the current step's environment dependencies accordingly:

```python
from stepup.core.api import subs_env_vars


def my_api_function(path_txt, dest):
    with subs_env_vars() as subs_env:
        su_path_txt = subs_env(path_txt)
        su_dest = subs_env(dest)
    # su_path_txt and su_dest are now substituted and normalized Path objects
```

Calling the substitutor normalizes the result,
but a leading `./` and a trailing `/` are restored after the normalization,
because a trailing slash marks a directory in StepUp.
An affix introduced by the environment variable itself is preserved as well,
e.g. when `${MYDIR}` holds `data/`.

### Tracking Amended Dependencies

[`track_amend()`][stepup.core.api.track_amend] records the dependencies
that the code in a `with` block amends,
e.g. to write them to a file that a follow-up step uses.
It yields an [`AmendTracker`][stepup.core.api.AmendTracker],
whose `get_info()` method returns the recorded dependencies
as a [`StepInfo`][stepup.core.stepinfo.StepInfo] without a command:

```python
from stepup.core.api import amend, track_amend
from stepup.core.stepinfo import dump_step_info

with track_amend() as tracker:
    run_user_code()
tracker.inp.add("config.toml")
amend(out="deps.json")
dump_step_info("deps.json", tracker.get_info())
```

The tracker records every successful call to `amend()` in the current process,
also those made by other API functions, with its complete arguments.
It therefore holds all dependencies of the code in the block,
also those that were amended before the block or declared when the step was defined.
In the example, `config.toml` is added to the tracker in place,
and `deps.json` is amended after the block,
so that it is not part of the dependencies it records.
The API documentation of [`track_amend()`][stepup.core.api.track_amend]
and [`AmendTracker`][stepup.core.api.AmendTracker]
covers nested blocks, subprocesses and the working directory of relative paths.

### Dependencies Amended by a Process

[`get_amended_info()`][stepup.core.api.get_amended_info] returns the dependencies
that the current process has amended so far, as a `StepInfo` without a command.
It works like a tracker whose scope is the whole process, so it needs no `with` block.

When a step starts a child process that amends dependencies,
`get_amended_info()` in the step does not include them.
The child process can call `get_amended_info()` itself and report the result to its parent,
e.g. as JSON on its standard output.
This JSON holds the working directory as an absolute path,
so the parent uses the report as it is,
and its `workdir` is relative to the current directory of the parent.
The parent then combines the reports with
[`StepInfo.merge()`][stepup.core.stepinfo.StepInfo.merge],
which rebases the paths of each report onto its own `workdir`.
The following child process runs in a subdirectory `child/` of the step:

```python
import json

from stepup.core.api import amend, get_amended_info
from stepup.core.cattrs import json_converter

amend(inp="data.txt", out="result.txt")
# Write result.txt here.
print(json.dumps(json_converter.unstructure(get_amended_info())))
```

The step combines the dependencies declared in the plan, those it amended itself,
and those amended by the child,
and writes them to a file, apart from that file itself:

```python
import json
import subprocess
import sys

from stepup.core.api import amend, get_amended_info, get_info
from stepup.core.cattrs import json_converter
from stepup.core.stepinfo import StepInfo, dump_step_info

amend(out="extra.txt")
# Write extra.txt here.
cp = subprocess.run(
    [sys.executable, "child.py"], cwd="child", check=True, capture_output=True, text=True
)
child_info = json_converter.structure(json.loads(cp.stdout), StepInfo)
info = get_info().merge(get_amended_info(), child_info)
info.out = [path for path in info.out if path != "all_info.json"]
dump_step_info("all_info.json", info)
```

The result keeps the `command` and `workdir` of `get_info()`,
and holds paths such as `child/result.txt`.
In a console script,
[`write_step_info()`][stepup.core.extapi.write_step_info] combines and writes these dependencies
in one call, `write_step_info("all_info.json", child_info)`,
which also leaves out the volatile outputs,
see [Step Info Files](console_scripts.md#step-info-files).

### Dependency Filtering

[`filter_dependencies()`][stepup.core.extapi.filter_dependencies] filters a collection of
file paths according to the `${STEPUP_PATH_FILTER}` environment variable.
It is useful when a step dynamically discovers which local files it depends on at runtime,
and needs to report only the relevant subset back to the director.

[`get_local_import_paths()`][stepup.core.extapi.get_local_import_paths] builds on this to
return all Python modules currently loaded in `sys.modules` that pass the filter,
which is useful for scripts that need to amend their Python-import dependencies.

### Recording Subprocesses

A common pattern in extension modules is to wrap an external tool in a Python script
that also handles the communication with StepUp's director process.
When the wrapper runs the external tool as a subprocess with Python's built-in `subprocess` module,
this subprocess is not visible to StepUp's director process.

To make calls to such external tools transparent,
one can execute them with [`run_subprocess()`][stepup.core.extapi.run_subprocess],
which also registers the invocation as metadata in the workflow database.

For example, the following function wraps the `typst` command-line tool:

```python
import shlex
from stepup.core.extapi import run_subprocess


def compile_typst(src, out, root):
    run_subprocess(shlex.join(["typst", "compile", "--root", root, src, out]))
```

The `cmd` argument is a single shell-quoted string.
By default, `run_subprocess()` splits the command with `shlex.split` and runs it without a shell.
With the option `shell=True`, the command is run via a POSIX shell,
the same one as for a step with `shell=True`,
which allows you to use shell features like pipes and redirections.
The string is stored and displayed verbatim and you are responsible for proper quoting.
This gives you the opportunity to prepare a convenient human-readable command string.

`run_subprocess()` captures the subprocess's standard output and error into
the returned `CompletedProcess` object (`cp.stdout` and `cp.stderr`).

When `check=True`, `run_subprocess()` raises a
[`ProgramFailedError`][stepup.core.exceptions.ProgramFailedError] if the subprocess
exits with a non-zero return code, after recording the invocation in the workflow database.
In this case, it also writes out the subprocess's standard output and error.
A program that is not found raises a
[`ProgramNotFoundError`][stepup.core.exceptions.ProgramNotFoundError], also when `check=False`.
A console script reports both errors as a message without a traceback,
as explained in [Errors](console_scripts.md#errors).

Wrappers that need streaming output or `Popen`-style pipe interaction
run the subprocess themselves using the built-in `subprocess` module and record it afterwards with
[`record_subprocess()`][stepup.core.extapi.record_subprocess].

When such a subprocess runs in another directory and executes user-written code,
pass it an environment from [`child_env()`][stepup.core.extapi.child_env],
as `run_subprocess()` does,
so that `HERE` and `ROOT` refer to its own working directory.
See [`HERE` and `ROOT` Variables](../advanced_topics/here_and_root.md) for more details.

## Path Manipulation

StepUp uses the [`path`](https://pypi.org/project/path/) library instead of the
built-in `pathlib`, because some path affixes carry meaning that `pathlib` would discard.
The [`stepup.core.path`](../reference/stepup.core.path.md) module collects a few helpers
for working with such paths in custom API functions.
Refer to the [reference page](../reference/stepup.core.path.md) for the full signatures.
The sections below explain when they can be used.

### The `Path` Class

Inside StepUp, the only path separator is `/`, on every platform.
[`Path`][stepup.core.path.Path] in `stepup.core.path` is a subclass of `path.Path`
that guarantees this:
on Windows, it converts backslashes to `/` and its methods return paths with `/`.
On other platforms, it behaves exactly like `path.Path`.

An extension package should import `Path` from `stepup.core.path`, not from `path`,
and should not use `os.sep` or the functions of `os.path` to manipulate paths,
because these produce backslashes on Windows.
`ConventionTests` in `stepup.core.pytest` contains a test of these rules,
which a package can skip by setting `native_path_modules = None`.

### Path Coercion

While `Path` is used internally, all end-user API functions in `stepup.core.api`
also accept `os.PathLike` objects (i.e. `pathlib.Path`) as path arguments.
To facilitate the conversion, the module `stepup.core.path` provides the following:

- `StrPath`: a type alias for `Union[str, os.PathLike]` that can be used in type hints.
- `coerce_path()`:
    converts a single path argument to `Path`.
- `coerce_paths()`:
    converts a single path argument or an iterable of path arguments
    to a list of `Path` objects.
- `coerce_paths2()`:
    converts a list of path arguments or lists thereof to a list of `Path` objects.
- `coerce_str()`:
    converts a single path argument to `str`, preserving any trailing slash.

### Affix Handling

A leading `./` or a trailing `/` is significant in StepUp:

- a trailing `/` marks a directory destination,
- a local executable must contain at least one slash (e.g. `./script.sh`), and
- static-tree paths are always stored with a trailing slash.

While the [`path`](https://pypi.org/project/path/) library can handle these affixes,
it does not always preserve them when manipulating paths.
Use [`get_affixes()`][stepup.core.path.get_affixes]
to extract them before transforming a path and
[`apply_affixes()`][stepup.core.path.apply_affixes] to restore them afterwards.

### Output Path Construction

[`make_path_out()`][stepup.core.path.make_path_out] derives an output path
from an input path, an optional destination, and an optional new extension.
The destination can be three things:

1. `None`, which writes the output next to the input,
2. a directory with a trailing `/`, in which the output keeps the stem of the input, or
3. an explicit file.

The optional `other_exts` argument lists further extensions a file destination may have,
so that its extension can select the output format.
A file destination may write its extension in any case,
and an output path that equals the input path, ignoring case, is refused.
`make_path_out()` is the mechanism behind the `dst` argument of [`copy()`][stepup.core.api.copy],
and it is handy whenever an API function turns one input file into a derived output.
When the function has more input arguments than the one passed to `make_path_out()`,
also pass the output and these inputs to
[`check_dest_not_input()`][stepup.core.path.check_dest_not_input],
which refuses an output that would overwrite one of them, in the same way.
The files in `inp` need no such check,
because Core refuses a step with a file that is both an input and an output.

An API function of an extension that uses `make_path_out()`
takes the destination as an argument `dest`,
see [The Destination Argument](#the-destination-argument).
A console script that derives its output from `dest` passes `reject_existing_dir=True`,
as explained in [Command-Line Arguments](console_scripts.md#command-line-arguments).

### Director-Relative Translation

Steps run in their own working directory, while the director tracks paths relative to the
project root (`STEPUP_ROOT`).
[`translate()`][stepup.core.path.translate] converts a path from a step's working directory
into a director-relative path, and [`translate_back()`][stepup.core.path.translate_back]
does the reverse.
Use them when an API function exchanges paths with the director on the user's behalf.

[`anchor_path()`][stepup.core.path.anchor_path] makes a path absolute
by joining it to a directory whose symbolic links are resolved,
e.g. the current directory or the directory of a file that is being read.
Relative paths computed between such anchored paths are consistent,
also on Windows, where the current directory may be spelled through a symbolic link.

## Steps That Use the Network

A step that downloads or uploads data depends on a remote server, which StepUp does not watch.
The [External Data](../advanced_topics/external_data.md) tutorial explains how such a step works.
An extension package that defines such a step
passes `recheck=True` in the API function that defines it,
so that the step runs at every start of StepUp,
see [`STEPUP_STARTUP_I`](../reference/configuration.md#environment-variables-in-step-execution).
The step then follows the
[Rules for Steps That Run at Every Start](../advanced_topics/external_data.md#rules-for-steps-that-run-at-every-start),
and it handles `STEPUP_BUILD_OFFLINE` as explained in
[Working Offline](../advanced_topics/external_data.md#working-offline),
so that a build without network access still works.
The following conventions complete these rules for extension packages:

- **Offline, an upload sends nothing**, says so in its output, and succeeds.
- **Offline, a download keeps only the outputs that it can vouch for**,
  e.g. because a record of its last download shows that they are complete.
  When it cannot vouch for an output, it fails with a message that says why.
- **An unset `STEPUP_BUILD_OFFLINE` means online**,
  which [`is_offline()`][stepup.core.api.is_offline] does,
  so that a console script also works when it is run by hand.

For example, an API function defines a download step that runs at every start:

```python
from stepup.core.api import run, shq
from stepup.core.path import StrPath
from stepup.core.stepinfo import StepInfo


def download(url: str, dest: StrPath) -> StepInfo:
    return run(f"my-download {shq(url)} {shq(dest)}", out=dest, recheck=True)
```

The console script `my-download` (see [Console Scripts](console_scripts.md)) starts as follows:

```python
import sys

from stepup.core.api import is_offline
from stepup.core.path import Path


def main():
    url, dest = sys.argv[1:]
    if is_offline():
        if not Path(dest).is_file():
            sys.exit(f"Working offline, so {dest} cannot be downloaded.")
        print(f"Working offline, keeping {dest}.")
        return
    # Download the data, and rewrite dest only when its content differs.
    ...
```

## Supporting Windows

StepUp Core runs on Windows, see [Supported Platforms](../platforms.md).
An extension package that should also run on Windows needs more than the
path test of `ConventionTests` (see [The `Path` Class](#the-path-class)),
which only finds the most common mistakes.
Check the following points as well:

- **Native paths.**
  `os.getcwd()`, `tempfile`, `shutil.which()` and `pathlib` give paths with backslashes.
  Wrap them in `Path` before they are stored, compared or put in a command.
  Pass a native path to a program only when the program needs one.
- **Relative paths across drives.**
  `Path.relpath()` raises a `ValueError` for two paths on different drives.
  Keep such a path absolute.
- **Paths in commands.**
  Embed them with [`shq()`][stepup.core.api.shq], never with an f-string around a native path,
  because a backslash in a command is an escape character.
- **Text files.**
  Open them with `encoding="utf-8"` and write them with `newline="\n"`.
  Otherwise Python 3.14 and older use the ANSI code page and `\r\n` on Windows,
  which changes what is read and the digests of what is written.
  Ruff reports a missing encoding with the preview rule `PLW1514`.
- **POSIX-only modules and features.**
  `fcntl`, `termios` and `resource` cannot be imported on Windows,
  and some libraries do not offer every transport there.
  For example, the Windows wheels of pyzmq have the `ipc` transport disabled
  (as of pyzmq 26.2).
  Test for the feature, not for the platform.
- **Shell commands.**
  A step with `shell=True` needs a POSIX shell, which a Windows user must install.
  A script with a `python3` shebang line that is started by a shell command,
  e.g. `./work.py > out.txt`, needs the `python3` wrapper described in
  [Shell Commands](../platforms.md#shell-commands).
- **Tests.**
  Load `stepup.core.pytest` as a pytest plugin in `conftest.py`
  (`pytest_plugins = ("stepup.core.pytest",)`),
  so that pytest reports the output of failed examples legibly on Windows.
  Add a `.gitattributes` with `* text=auto eol=lf`,
  so that a Windows checkout does not change the line endings of files and shell scripts,
  which would also change their digests.
  `run_example()` already provides a `python3` wrapper for the `main.sh` of an example.
