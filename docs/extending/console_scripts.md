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
my-prog = "your.package:main_function"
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

StepUp Core uses this same pattern itself.
For example, [`render_jinja()`][stepup.core.api.render_jinja]
creates a step whose command starts with `sc-render-jinja ...`,
which the step executor runs in-process because `sc-render-jinja` is itself a `console_scripts`
entry point.

A console script that downloads or uploads data honors `STEPUP_BUILD_OFFLINE`,
which it checks with [`is_offline()`][stepup.core.api.is_offline],
as explained in [Steps That Use the Network](api.md#steps-that-use-the-network).
