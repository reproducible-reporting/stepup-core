---
title: A Dynamic Build Tool for Python
description: >-
  StepUp is a dynamic build tool whose running steps can add more steps,
  for workflows whose dependencies are not known in advance.
---

# StepUp Core: A Dynamic Build Tool for Python

<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

<!-- snipwise.md BEGIN abstract -->
StepUp is a dynamic build tool for workflows written in Python.
Like [Make](https://en.wikipedia.org/wiki/Make_(software)),
it reruns only the steps whose inputs have changed.
Unlike most build tools, StepUp starts executing steps before the workflow is fully known.
The first steps are defined in a `plan.py` script.
While the workflow runs, any step can define more steps and dependencies,
based on the outputs built so far.
This makes StepUp well suited to workflows that cannot be fully specified before they run,
such as those that produce scientific publications or datasets.
<!-- snipwise.md END abstract -->

## In a Nutshell

The following small `plan.py` illustrates a few key features of StepUp:

```python
#!/usr/bin/env python3

# StepUp Core provides functions to define the workflow.
from stepup.core.api import glob, run, shq, static

# Declare static files, which are provided by you, not built by other steps.
static("plot.py", "data/")

# Define plotting steps that will run in parallel, one for each CSV in data/.
# Glob patterns are tracked, so adding matching CSVs later will rerun the plan.
paths_png = []
for path_csv in glob("data/*.csv"):
    path_png = f"plots/{path_csv.stem}.png"
    # Quote one or more files with shq()
    run(f"./plot.py {shq(path_csv)} {shq(path_png)}", inp=path_csv, out=path_png)
    paths_png.append(path_png)

# Pack all plots into a single archive, which will wait for all plots to complete.
run(f"tar -czf plots.tar.gz {shq(paths_png)}", inp=paths_png, out="plots.tar.gz")
```

Execute `chmod +x plan.py plot.py` once and then `stepup build`
(or its shorthand `sb`) to run the workflow.

Adding, removing or changing CSV files in `data/`, followed by a second `sb`
will (re)run appropriate steps and clean up outdated outputs.
Because the plotting commands start with `./plot.py`,
StepUp makes `plot.py` an input of these steps,
so the next `sb` after a change to `plot.py` reruns them.
The file `plots.tar.gz` will always contain the latest plots.

## Core Versus Extensions

This is the documentation for StepUp Core, the basic framework for StepUp.
Domain-specific features are implemented in extension packages:

- [StepUp Data](https://reproducible-reporting.github.io/stepup-data/)
  records data files in inventories, packs them into ZIP files and keeps them in sync with Zenodo.
- [StepUp Notebook](https://reproducible-reporting.github.io/stepup-notebook/)
  executes Jupyter notebooks with parameters and converts them to HTML or another format.
- [StepUp Queue](https://reproducible-reporting.github.io/stepup-queue/)
  submits jobs to a SLURM scheduler.
- [StepUp Report](https://reproducible-reporting.github.io/stepup-report/)
  builds scientific documents, such as papers, presentations and theses,
  from LaTeX, Typst and Markdown sources, figures, PDF files and BibTeX databases.

To try StepUp, follow the [installation instructions](installation.md)
and the [Getting Started](getting_started/introduction.md) tutorial.

## When to Use StepUp?

Many build and workflow tools overlap with StepUp, so whether it fits depends on what you need.
StepUp sits between build tools, such as Make and Ninja,
and workflow tools, such as Snakemake and Nextflow.
It is a good fit if you want either:

- a **build tool** with features more typical of workflow tools, such as
  dynamic workflows, advanced scheduling, file hashing, or automatic cleanup; or
- a **workflow tool** with features more typical of build tools, such as
  complex dependencies, pattern matching, or incremental building.

A few use cases are out of scope by design:

- **Very short steps (a few milliseconds each).**
  The overhead of scheduling, file hashing, and process execution adds up.
  Workflow tools built on long-running worker processes or threads are faster here,
  but risk carrying side effects from one step to the next,
  whereas StepUp starts or forks a new process for each step.
- **Huge graphs (hundreds of thousands of steps or more).**
  StepUp's SQLite storage overhead becomes significant.
  A pure in-memory graph (with specialized data structures)
  can handle larger workflows more efficiently,
  at the cost of giving up the persistent workflow state
  that lets StepUp resume an interrupted build.

## Quick Visual Impression of StepUp

<script src="https://asciinema.org/a/pJXDBvCXT9ndHDuo.js" id="asciicast-pJXDBvCXT9ndHDuo" async="true"></script>

## StepUp in the Wild

A real-world example of StepUp is the
[AutoCorrelation Integral Drill (ACID) dataset](https://github.com/molmod/acid).
This project uses a StepUp workflow to regenerate a 43 GB collection of 15360 synthetic
test cases of time series used to benchmark algorithms that compute the autocorrelation integral.
The workflows generate the dataset, validate it and upload it to Zenodo.

## What Makes StepUp Different?

StepUp is a [greenfield project](https://en.wikipedia.org/wiki/Greenfield_project)
inspired by similar tools, such as
[Ninja](https://ninja-build.org/),
[pydoit](https://pydoit.org/) and
[tup](https://gittup.org/tup).

The **defining feature** of StepUp is that it treats the generation and execution
of the build workflow as one and the same thing.
This may sound abstract,
so let's break it down by reviewing how build tools work and have evolved over time.

Traditional build tools run programs in parallel using a fixed workflow as input:
you must define this workflow in advance by writing all steps and
their dependencies in a text file, such as a `Makefile`.
In practice, these workflow definitions are rarely written manually.
Instead, they are often generated by other tools,
such as [CMake](https://cmake.org) or [Automake](https://www.gnu.org/software/automake/),
which handle the configuration and discovery of build steps.
This separation into generation and execution simplifies the build tool,
but it also prevents steps from being defined using the output of previous steps.

More modern build tools, such as
[Bazel](https://bazel.build/),
[Meson](https://mesonbuild.com) and
[Buck2](https://buck2.build/)
have abandoned the traditional separation between build generator and executor.
They introduce a domain-specific language (DSL),
such as [Starlark](https://github.com/bazelbuild/starlark/), to specify the build steps.
These DSLs are designed to be powerful for build tasks,
but are limited in what they can do for security reasons.

For software compilation, established build tools usually make acceptable assumptions,
and workarounds exist for certain exceptions,
see for example `depfile`, `deps`, `dyndep` and `generator rule` in [Ninja](https://ninja-build.org/).
In build scenarios other than software compilation,
e.g., building a scientific publication from LaTeX sources and raw data,
these workarounds are too limited.
For example, if a LaTeX source contains `\input` commands with TeX files generated by a script,
one cannot know in advance whether these generated TeX files will reference additional input files,
e.g., figures.
In such cases, it is natural to determine all inputs of a LaTeX document on the fly
instead of doing so in advance.
(StepUp's predecessor,
[RepRepBuild](https://github.com/reproducible-reporting/reprepbuild),
generated build instructions for
[Ninja](https://ninja-build.org/)
and addressed this problem with an elaborate generator rule.)

StepUp overcomes such difficulties by taking a different approach.
When you run `stepup build`, StepUp first runs your `plan.py` as a step,
which defines the next steps.
While the build runs, any step can send new steps and dependencies to StepUp,
which adds them to the workflow.
Each build step can use intermediate results to add new information to the workflow.
Steps can even be added rather late in the build, if this is necessary to correctly define them.

The program [tup](https://gittup.org/tup/) deserves a special mention in this brief review.
StepUp's algorithm for rebuilding steps (in response to changed inputs) resembles that of tup.
Both programs traverse *up*wards through the dependency graph:
from changed inputs up to the terminal output nodes.
The "Up" part of StepUp's name acknowledges this source of inspiration,
while "Step" reflects how StepUp defines operations as individual *steps*.

## Other Noteworthy Features

- 🐍 **Python Scripting:**
  Build scripts are written in Python (in so-called `plan.py` files),
  instead of introducing a new domain-specific language (DSL).
  The steps themselves can run any program or shell command.

- 🕸️ **Partial Directed Acyclic Graph (PDAG) Execution:**
  StepUp supports execution of partially known DAGs, similar to [tup](https://gittup.org/tup).
  Execution can begin before the complete workflow graph is defined.
  In interactive mode,
  the cost of a rebuild is proportional to the number of steps that need to be rebuilt,
  not the total number of steps in the workflow.

- 🔄 **Dynamic Workflows:**
  StepUp makes no distinction between the generation and execution of the workflow.
  Any step can extend the workflow with new files and steps based on runtime information.
  Dynamic workflows in StepUp even go a step further:
  a running step can dynamically register newly discovered dependencies
  (inputs, outputs, or environment variables) on the fly.
  If a dynamic input is missing when requested, the step is automatically deferred
  until its dependencies are built by other steps.

- 🗓️ **Advanced Scheduling:**
  StepUp runs steps in parallel
  and gives priority to steps on the critical path of the workflow.
  In addition, one can define resources and resource limits for steps,
  which StepUp will respect when scheduling.
  For instance, this can be used to limit the number of concurrent steps using a GPU.

- 🌐 **Graph Visualization Webserver:**
  The `stepup browse` command launches a small local web server
  and opens your browser to interactively explore the build graph.
  It serves a snapshot of the workflow database,
  letting you inspect every node (files and steps), their states,
  and the dependencies connecting them.
  This makes it easy to understand and debug how a workflow is wired together.

- 👁️ **Watching File Changes:**
  In [interactive mode](getting_started/interactive_usage.md),
  StepUp keeps watching your files after the build is complete.
  When you rebuild, with a keypress or automatically after a change,
  it knows exactly which part of the DAG needs to be rebuilt.
  This allows efficient edit-build iterations to incrementally build and refine a project.

- 💻 **Cross-Platform:**
  StepUp runs on Linux, macOS and Windows.
  Inside StepUp, paths always use `/` as separator,
  and every file StepUp writes is UTF-8 with `\n` line endings,
  so a `plan.py` defines the same workflow on every platform.
  A few features depend on the operating system,
  as explained in [Supported Platforms](platforms.md).

- 🧹 **Automatic Cleanup:**
  Old outputs are *automatically removed*
  when the steps creating those files are removed from the workflow.
  This cleanup is only performed after a complete and successful build.
  Static files are never removed, and the cleanup can be postponed,
  as explained in [Automatic Cleaning](getting_started/automatic_cleaning.md).

- ⏳ **Progress Bar:**
  The StepUp terminal user interface provides easy-to-follow *progress* information.

- 📥 **Input Declaration:**
  Every input file must first be declared as *static*, which means you provide it,
  or as *built*, which means a step creates it.
  Static declarations are uncommon in other build tools.
  They let StepUp tell a missing source file from an output that is not built yet,
  so it can correctly execute steps with partial knowledge of the workflow.
  Many static files can be declared at once with
  [patterns](getting_started/static_patterns.md).

- 🔑 **File Hashing:**
  When the modification time or the size of an input file has changed,
  StepUp compares its *file hash* with that of the previous run,
  and reruns the step only when the contents or permissions differ.
  This prevents unnecessary step executions in two common scenarios:

    - A file is changed and then reverted to its original state.
    - Switching between branches in Git.

- 💲 **Environment Variable Dependencies:**
  Steps can have environment variables as dependencies,
  so that they are flagged for re-execution after the variables change.

- 🧩 **Pattern Matching:**
  Rich pattern-matching rules make it easy to run the same step on many similar input files.

- 💾 **Optional Outputs:**
  Steps *do not need to have output files*.
  They will be rerun if inputs have changed since the last run.
