---
description: >-
  Limit how many steps run at once with named resources,
  for GPUs, memory, licensed tools and programs that misbehave in parallel.
---

# Resources

<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

It is nearly always preferred to run steps in parallel when possible,
so StepUp will launch any queued step as soon as an execution slot becomes available.
A "resource" is a named quantity that limits how many steps can run concurrently
in cases where full parallelization would be counterproductive:

1. Some programs behave poorly (have bugs) when multiple instances are running in parallel.
   Here are a few examples encountered (and now also resolved) in the development of
   [StepUp Report](https://reproducible-reporting.github.io/stepup-report/):

    - [Inkscape/issue4716](https://gitlab.com/inkscape/inkscape/-/issues/4716)

    - [markdown-katex/issue16](https://github.com/mbarkhau/markdown-katex/issues/16)

2. Some steps may consume a lot of resources, such as memory or GPU compute,
   requiring more resources than available when running in parallel.

3. Some software licenses may limit the number of instances running in parallel.

Available resources are declared via the `STEPUP_BUILD_RESOURCES` environment variable
or the `--resources` CLI argument (CLI values take precedence).
Both accept a comma-separated list of `name:quantity` pairs,
e.g. `STEPUP_BUILD_RESOURCES="cpu:4,gpu:1,memgb:16"`.

Steps declare which resources they need with the `resources` keyword argument,
which accepts either a dict (e.g. `{"gpu": 1}`) or a shorthand string (e.g. `"gpu:1"` or `"gpu"`).
Resources not listed in `STEPUP_BUILD_RESOURCES` or `--resources` are treated as unavailable,
so any step requiring them will never run.
Requesting non-positive quantity of a resource (e.g. `resources={"gpu": 0}`)
is not allowed and will raise an error,
but one can specify a resource with zero quantity in `STEPUP_BUILD_RESOURCES`
to make it unavailable (e.g. `STEPUP_BUILD_RESOURCES="gpu:0"`).
More details can be found in the [`step()`][stepup.core.api.step] API documentation.

## Example

Example source files: [`docs/advanced_topics/resources/`](https://github.com/reproducible-reporting/stepup-core/tree/main/docs/advanced_topics/resources)

The example illustrates three steps with different resource requirements.

Create the following `plan.py`:

```python
--8<--
advanced_topics/resources/plan.py
--8<--
```

The `sleep` command ensures each step lasts long enough to guarantee
they will run in parallel when allowed.

Step C requires 2 CPUs and 1 GPU simultaneously, so it can only start
once both A (which holds 1 CPU) and B (which holds 1 GPU) have finished.

Set the environment variable and run StepUp with four parallel jobs:

```bash
export STEPUP_BUILD_RESOURCES="cpu:2,gpu:1"
chmod +x plan.py
sb -j 4
```

You should get the following output:

```text
--8<--
advanced_topics/resources/stdout.txt
--8<--
```

Steps A and B start immediately in parallel.
Despite allowing 4 steps to run in parallel, step C only starts after both A and B have finished,
because it needs 2 CPUs and 1 GPU at the same time.

## Try the Following

- Run `sb -j 4` again without making changes.
  Skipping steps requires hash computations, which are done by dedicated hashing threads
  and are never subject to resource restrictions.

- Change `STEPUP_BUILD_RESOURCES` to `"cpu:4,gpu:2"` and verify that all three steps
  can now run in parallel.
  When you try this, StepUp will continue skipping steps.
  To forcibly re-execute steps, remove the file `.stepup/graph.db` and restart StepUp.

- Remove a resource from `STEPUP_BUILD_RESOURCES` (e.g. set it to `"cpu:2"`) and observe
  that steps requiring the missing resource are never started and remain pending.
