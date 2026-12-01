# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Rendering of template files with Jinja2.

Variables for the template are loaded from files with [`loadns()`][stepup.core.api.loadns],
and may be complemented with a JSON string on the command line.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

import jinja2

from .api import amend, loadns
from .constants import RENDER_JINJA_MODES
from .exceptions import PathError
from .extapi import get_local_import_paths
from .path import Path, StrPath, coerce_str, lower_suffix, make_path_out, to_slash

__all__ = ("main", "render_jinja_file", "render_jinja_str")


def main(argv: Sequence[str] | None = None) -> None:
    """Command-line entry point for the `sc-render-jinja` console script."""
    args = _parse_args(argv)
    latex = _resolve_latex(args.mode, args.path_out)
    dir_out = args.path_out.parent.absolute()
    variables = vars(loadns(*args.paths_variables, dir_out=dir_out, do_amend=False))
    # The local imports are only known after the Python variable files have been executed.
    amend(inp=get_local_import_paths())
    if args.json is not None:
        variables.update(json.loads(args.json))
    result = render_jinja_file(args.template, variables, latex=latex)
    with open(args.path_out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(result)
    # A rendered script must remain executable, so the template's mode is copied over.
    args.path_out.chmod(args.template.stat().st_mode)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command line arguments of the `sc-render-jinja` console script.

    Returns
    -------
    args
        The arguments, with the output file derived from `dest` in `path_out`.
    """
    parser = argparse.ArgumentParser(
        prog="sc-render-jinja",
        description="Render a file with Jinja2.",
    )
    parser.add_argument("template", type=Path, help="The template file.")
    parser.add_argument(
        "paths_variables",
        nargs="*",
        type=Path,
        help="Python, JSON, TOML or YAML files defining variables. "
        "They are loaded in the given order, "
        "so later variable definitions may overrule earlier ones. "
        "Python files have the advantage of supporting more types and logic. "
        "path.Path instances are interpreted as relative to the parent of the variable file.",
    )
    parser.add_argument(
        "dest",
        type=to_slash,
        help="Output destination: a directory (with a trailing slash) or a file. "
        "In a directory, the output file has the name of the template.",
    )
    parser.add_argument(
        "--mode",
        choices=RENDER_JINJA_MODES,
        help="The delimiter style to use.",
        default="auto",
    )
    parser.add_argument(
        "--json",
        help="Variables are given as a JSON string (overrules the variables defined in files).",
    )
    args = parser.parse_args(argv)
    try:
        args.path_out = _resolve_dest(args.template, args.dest)
    except (PathError, ValueError) as exc:
        parser.error(str(exc))
    return args


def _resolve_dest(path_template: Path, dest: str) -> Path:
    """Derive the output file from the destination given on the command line.

    Parameters
    ----------
    path_template
        The template file.
    dest
        A directory with a trailing slash or a file,
        as the destination of [`render_jinja()`][stepup.core.api.render_jinja].

    Returns
    -------
    path_out
        The output file to write.

    Raises
    ------
    PathError
        When the output file is the template itself.
    ValueError
        When `dest` is an existing directory without a trailing slash.
    """
    # The trailing slash is required, as in the API,
    # so that the meaning of `dest` does not depend on what exists on disk.
    if not dest.endswith("/") and Path(dest).is_dir():
        suggestion = make_path_out(path_template, f"{dest}/", None)
        raise ValueError(f"{dest} is a directory. Use {dest}/ to write {suggestion}")
    return make_path_out(path_template, dest, None)


def _resolve_latex(mode: str, path_out: StrPath) -> bool:
    """Decide whether angle-style delimiters are used, given the mode and the output path."""
    if mode == "auto":
        return lower_suffix(path_out) == ".tex"
    return mode == "latex"


def render_jinja_file(path: StrPath, variables: dict[str, Any], *, latex: bool = False) -> str:
    """Render a template file with Jinja2 and return the result.

    Parameters
    ----------
    path
        The filename of the template to load.
    variables
        A dictionary of variables to substitute into the template.
    latex
        When `True`, angle-style delimiters are used, e.g. `<%` instead of `{%`.

    Returns
    -------
    rendered
        A string with the result.
    """
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    return render_jinja_str(source, variables, latex=latex, name=coerce_str(path))


def render_jinja_str(
    source: str,
    variables: dict[str, Any],
    *,
    latex: bool = False,
    name: str = "<template>",
) -> str:
    """Render a template string with Jinja2 and return the result.

    Parameters
    ----------
    source
        The template as a string.
    variables
        A dictionary of variables to substitute into the template.
    latex
        When `True`, angle-style delimiters are used, e.g. `<%` instead of `{%`.
    name
        How the template is identified in error messages and tracebacks.

    Returns
    -------
    rendered
        A string with the result.
    """
    # Customize the Jinja2 environment
    env_kwargs = {
        "keep_trailing_newline": True,
        "trim_blocks": True,
        "undefined": jinja2.StrictUndefined,
        "autoescape": False,
    }
    if latex:
        env_kwargs.update(
            {
                "block_start_string": "<%",
                "block_end_string": "%>",
                "variable_start_string": "<<",
                "variable_end_string": ">>",
                "comment_start_string": "<#",
                "comment_end_string": "#>",
                "line_statement_prefix": "%==",
            }
        )
    env = jinja2.Environment(**env_kwargs)

    # Load template, assign filename (for tracebacks) and render.
    template = env.from_string(source)
    template.filename = name
    # The variables are passed as a dictionary, not as keyword arguments,
    # because a variable named `self` would collide with the first argument of `render`.
    return template.render(variables)


if __name__ == "__main__":
    sys.exit(main())
