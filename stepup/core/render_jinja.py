# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Render a template with Jinja2.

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
from .constants import DEFAULT_RENDER_JINJA_MODE, LOADNS_EXTENSIONS, RENDER_JINJA_MODES
from .exceptions import PathError
from .extapi import (
    check_input_file,
    console_script,
    get_local_import_paths,
    prepare_output_file,
    report_write_error,
)
from .path import (
    Path,
    StrPath,
    check_dest_not_input,
    check_extension,
    coerce_str,
    lower_extension,
    make_path_out,
    to_slash,
)

__all__ = ("main", "render_jinja_file", "render_jinja_str")


@console_script("sc-render-jinja")
def main(argv: Sequence[str] | None = None) -> None:
    """Run the `sc-render-jinja` console script."""
    args = parse_args(argv)
    check_input_file(args.template, "template")
    for path_variables in args.variables:
        check_input_file(path_variables, "variables")
    prepare_output_file(args.path_out)
    latex = _resolve_latex(args.mode, args.path_out)
    dir_out = args.path_out.parent.absolute()
    variables = vars(loadns(*args.variables, dir_out=dir_out, do_amend=False))
    # The local imports are only known after the Python variable files have been executed.
    amend(inp=get_local_import_paths())
    if args.json is not None:
        variables.update(args.json)
    result = render_jinja_file(args.template, variables, latex=latex)
    # A rendered script must remain executable, so the template's mode is copied over.
    mode = args.template.stat().st_mode
    with report_write_error(args.path_out):
        with open(args.path_out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(result)
        args.path_out.chmod(mode)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and check the command-line arguments of `sc-render-jinja`.

    Returns
    -------
    args
        The arguments, with the output file derived from `dest` in `path_out`
        and the dictionary loaded from the JSON object of `--json` in `json`.
    """
    parser = argparse.ArgumentParser(
        prog="sc-render-jinja",
        description="Render a template with Jinja2.",
    )
    parser.add_argument("template", type=Path, help="The template file.")
    parser.add_argument(
        "variables",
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
        help="Output destination: a directory with a trailing slash, or a file. "
        "When it is a directory, the output has the name of the template.",
    )
    parser.add_argument(
        "--mode",
        choices=RENDER_JINJA_MODES,
        help="The style of the Jinja delimiters. "
        "The default, auto, selects latex when the output file has the extension .tex, "
        "and plain otherwise. "
        "The style plain uses the default Jinja delimiters with curly brackets, e.g. {{ }}, "
        "and latex replaces them by angle brackets, e.g. << >>.",
        default=DEFAULT_RENDER_JINJA_MODE,
    )
    parser.add_argument(
        "--json",
        help="Variables given as a JSON object, which overrule the variables defined in files. "
        "This option holds the dictionary arguments of render_jinja().",
    )
    args = parser.parse_args(argv)
    try:
        for path_variables in args.variables:
            check_extension(path_variables, LOADNS_EXTENSIONS, "variables")
        args.path_out = make_path_out(args.template, args.dest, None, reject_existing_dir=True)
        check_dest_not_input(args.variables, args.path_out)
    except PathError as exc:
        parser.error(str(exc))
    if args.json is not None:
        args.json = _load_json_option(parser, args.json)
    return args


def _load_json_option(parser: argparse.ArgumentParser, value: str) -> dict[str, Any]:
    """Load the JSON object of the `--json` option, or report a usage error."""
    try:
        result = json.loads(value)
    except json.JSONDecodeError as exc:
        parser.error(f"`--json` is not valid JSON: {exc}")
    if not isinstance(result, dict):
        parser.error(f"`--json` must be a JSON object, got {value!r}.")
    return result


def _resolve_latex(mode: str, path_out: StrPath) -> bool:
    """Decide whether angle-style delimiters are used, given the mode and the output path."""
    if mode == "auto":
        return lower_extension(path_out) == ".tex"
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
