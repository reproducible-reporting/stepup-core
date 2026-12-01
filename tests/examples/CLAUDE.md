<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: LGPL-3.0-or-later
-->

# Writing Integration Examples

The conventions below are load-bearing:
an example that ignores them fails in ways that do not point back at the cause
(a missing executable bit surfaces as "Permission denied",
and `STEPUP_OVERWRITE_EXPECTED=1` silently writes nothing
when the `expected_*` placeholder files do not already exist).

The conventions that the extensions share with StepUp Core are in the user documentation,
and those that only apply to StepUp Core are in the contributor README next to this file.
Both are imported here so that they are loaded whenever an example is edited:

@../../docs/extending/testing.md

@README.md
