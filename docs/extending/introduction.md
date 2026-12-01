---
description: >-
  Learn what a StepUp extension package can add, namely API functions, console scripts
  and custom CLI tools, and how to test one with stepup.core.pytest.
---

# Introduction

<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

StepUp Core supports domain-specific build features
through extension packages that live outside the core.
An extension is a regular Python package
that implements the desired features and registers them with StepUp Core,
optionally reusing the shared `stepup` namespace.
Two such extensions exist today:

- [StepUp RepRep](https://reproducible-reporting.github.io/stepup-reprep/)
- [StepUp Queue](https://reproducible-reporting.github.io/stepup-queue/)

This section explains how to write your own extension.
A package can implement three types of components:

1. [Custom **API functions**](api.md) that send new steps (and other information)
   to the StepUp director process.

2. [**Console scripts**](console_scripts.md), e.g. wrappers of external tools,
   intended to run as a step in a workflow.

3. [Custom **tools**](tool.md), which appear as new subcommands in the StepUp CLI.

A package that is configured through environment variables
also [registers these variables](env_vars.md),
so that `stepup config` recognizes them without revealing secrets (tokens, passwords, ...).

The utilities of `stepup.core.pytest` help to [test an extension](testing.md).
