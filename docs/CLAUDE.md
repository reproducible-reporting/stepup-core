<!--
SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
SPDX-License-Identifier: CC-BY-SA-4.0
-->

# Documentation

## Documentation Examples

Each example directory under `docs/getting_started/`, `docs/advanced_topics/`
and `docs/deprecated/` contains a `main.sh`
that generates `stdout.txt` (the terminal output shown in the tutorial page).
To regenerate after changing example scripts, run:

```bash
cd docs/getting_started/<example>
bash main.sh
```

This runs StepUp locally and captures the output via `sed -f ../../clean_stdout.sed`.
Commit the updated `stdout.txt` alongside any source changes.

The smoke test (`.github/workflows/smoke.yaml`) builds all examples on Linux, macOS and Windows
with `stepup build` in `docs/`, where `run_example.py` runs every `main.sh`.
A failing command in `main.sh` fails the build, and the workflow also fails
when a regenerated `stdout*.txt` gains a `FAIL` line.
Examples with an intended failure run with `-j 1`, so that their `FAIL` lines stay in place.
The scripts of the examples run in the bash of Git for Windows there,
so they follow the rules for portable scripts in `docs/extending/testing.md`,
and need Graphviz (`dot`) and a `python3` wrapper,
which `smoke.yaml` installs and `docs/platforms.md` describes for the wrapper.

## Included Files

Pages include files with the block form of `pymdownx.snippets`, as described in
`docs/development.md`, never with the single-line form `--8<-- "path"`.
Ruff formats the Python code blocks in Markdown files
and turns that single line into `--8 < --"path"`,
which Snippets no longer recognizes,
so the page then shows the mangled line instead of the file, without any build error.

## Code Examples

A code example on a page follows every convention that the page states,
because readers copy the example rather than the prose.
When a page gains a rule, update its examples to follow it.

## The User's View

Pages for users describe what the user writes, runs and sees.
Names of internal parts (the director, the step executor, RPC)
belong on pages about StepUp's design, unless the user deals with them directly.

## Social Card

`docs/social-card.svg` is the editable source of the link preview image
referenced by the Open Graph and Twitter meta tags in `overrides/main.html`.
Only the exported `docs/social-card.jpg` is published,
because `zensical.toml` excludes the SVG from the site.
Regenerate the JPEG after editing the SVG:

```bash
inkscape docs/social-card.svg --export-type=png --export-width=1200 --export-filename=- \
  | magick png:- -quality 90 -sampling-factor 4:2:0 -interlace JPEG -strip docs/social-card.jpg
```

The detour through PNG on standard output is deliberate.
Inkscape 1.4.4 can write a JPEG from its export dialog,
but the same export from the command line fails,
because it hands the SVG to the JPEG output extension instead of a rasterized image.

Three properties of the source must hold, and none of them is checked automatically:

- The card measures 1200 by 630 pixels, the size the meta tags declare.
- The text is set in Inter and JetBrains Mono as live text, not as paths,
  so those fonts have to be installed for the export to look right.
  They are the default fonts of the `modern` theme variant of Zensical,
  which the site uses because `zensical.toml` sets neither a variant nor a font,
  so a change of either there calls for the same change in the card.
  Without them, Inkscape silently substitutes and the card changes.
- The tagline is kept in step with the other copies by `snipwise.md`,
  which locates it through the `id="tagline"` attribute of its `tspan`.
  A `tspan` that lost that attribute is no longer found,
  and `snipwise check` then passes while the card drifts,
  so keep the attribute when the text is redrawn.
