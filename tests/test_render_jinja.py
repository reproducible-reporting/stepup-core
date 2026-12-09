# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for stepup.core.render_jinja."""

import jinja2
import pytest

from stepup.core.path import Path
from stepup.core.render_jinja import _resolve_latex, main, render_jinja_file, render_jinja_str


def test_plain_delimiters():
    assert render_jinja_str("Hello {{ name }}!", {"name": "Alice"}) == "Hello Alice!"


def test_latex_delimiters():
    template = "%== for name in names\nHi << name >>.\n%== endfor\n"
    result = render_jinja_str(template, {"names": ["Alice", "Bob"]}, latex=True)
    assert result == "Hi Alice.\nHi Bob.\n"


def test_latex_leaves_curly_brackets_alone():
    assert render_jinja_str(r"\section{<< title >>}", {"title": "Intro"}, latex=True) == (
        r"\section{Intro}"
    )


def test_undefined_is_strict():
    with pytest.raises(jinja2.UndefinedError):
        render_jinja_str("Hello {{ name }}!", {})


def test_name_shows_up_in_traceback():
    with pytest.raises(jinja2.UndefinedError) as exc_info:
        render_jinja_str("{{ name }}", {}, name="my_template")
    assert any(str(frame.path) == "my_template" for frame in exc_info.traceback)


def test_variable_named_self():
    # A variable whose name collides with an argument of `jinja2.Template.render`
    # must not break the rendering of the others.
    # (Jinja2 reserves `self` inside the template, so the variable itself is not reachable.)
    assert render_jinja_str("{{ x }}", {"self": "me", "x": 1}) == "1"


def test_trailing_newline_is_kept():
    assert render_jinja_str("{{ x }}\n", {"x": 1}) == "1\n"


def test_render_file(path_tmp: Path):
    path_template = path_tmp / "template.txt"
    path_template.write_text("Hello {{ name }}!\n", encoding="utf-8")
    assert render_jinja_file(path_template, {"name": "Alice"}) == "Hello Alice!\n"


def test_render_file_name_shows_up_in_traceback(path_tmp: Path):
    path_template = path_tmp / "template.txt"
    path_template.write_text("{{ name }}\n", encoding="utf-8")
    with pytest.raises(jinja2.UndefinedError) as exc_info:
        render_jinja_file(path_template, {})
    assert any(Path(frame.path) == path_template for frame in exc_info.traceback)


@pytest.mark.parametrize(
    ("mode", "path_out", "latex"),
    [
        ("auto", "report.tex", True),
        ("auto", "report.TEX", True),
        ("auto", "report.md", False),
        ("plain", "report.tex", False),
        ("latex", "report.md", True),
    ],
)
def test_resolve_latex(mode: str, path_out: str, latex: bool):
    assert _resolve_latex(mode, path_out) is latex


@pytest.fixture
def template_dir(path_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Change to a directory with a template and a file with its variables."""
    monkeypatch.chdir(path_tmp)
    Path("template.txt").write_text("Hello {{ name }}!\n", encoding="utf-8")
    Path("report.tex").write_text("Hello << name >>!\n", encoding="utf-8")
    Path("variables.json").write_text('{"name": "Alice"}', encoding="utf-8")
    Path("out").mkdir()
    return path_tmp


def test_main_dest_file(template_dir: Path):
    main(["template.txt", "variables.json", "out/hello.txt"])
    assert Path("out/hello.txt").read_text(encoding="utf-8") == "Hello Alice!\n"


def test_main_without_variables(template_dir: Path):
    Path("static.txt").write_text("No {{ 'variables' }} here.\n", encoding="utf-8")
    main(["static.txt", "out/static.txt"])
    assert Path("out/static.txt").read_text(encoding="utf-8") == "No variables here.\n"


def test_main_dest_directory(template_dir: Path):
    main(["template.txt", "variables.json", "out/"])
    assert Path("out/template.txt").read_text(encoding="utf-8") == "Hello Alice!\n"


def test_main_dest_directory_auto_mode(template_dir: Path):
    # The delimiters follow the suffix of the output file derived from the directory.
    main(["report.tex", "variables.json", "out/"])
    assert Path("out/report.tex").read_text(encoding="utf-8") == "Hello Alice!\n"


def test_main_dest_missing_directory(template_dir: Path):
    main(["template.txt", "variables.json", "missing/deeper/hello.txt"])
    assert Path("missing/deeper/hello.txt").read_text(encoding="utf-8") == "Hello Alice!\n"


@pytest.mark.parametrize("dest", ["sub/hello.txt", "sub/deeper/hello.txt", "sub/deeper/"])
def test_main_dest_below_file(template_dir: Path, capsys: pytest.CaptureFixture, dest: str):
    Path("sub").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        main(["template.txt", "variables.json", dest])
    assert exc_info.value.code == 1
    path_out = dest + "template.txt" if dest.endswith("/") else dest
    message = f"sc-render-jinja: error: Could not write {path_out}: Not a directory: sub"
    assert capsys.readouterr().err.startswith(message)
    assert Path("sub").read_text(encoding="utf-8") == ""


def test_main_dest_existing_directory_without_slash(
    template_dir: Path, capsys: pytest.CaptureFixture
):
    with pytest.raises(SystemExit):
        main(["template.txt", "variables.json", "out"])
    message = "`dest` must end with / for a directory, got out. Use out/ to write out/template.txt."
    assert message in capsys.readouterr().err


def test_main_dest_equals_template(template_dir: Path, capsys: pytest.CaptureFixture):
    with pytest.raises(SystemExit):
        main(["template.txt", "variables.json", "./"])
    assert "other than the input path template.txt" in capsys.readouterr().err
    assert Path("template.txt").read_text(encoding="utf-8") == "Hello {{ name }}!\n"


def test_main_dest_equals_variables(template_dir: Path, capsys: pytest.CaptureFixture):
    with pytest.raises(SystemExit):
        main(["template.txt", "variables.json", "variables.json"])
    assert "other than the input path variables.json" in capsys.readouterr().err
    assert Path("variables.json").read_text(encoding="utf-8") == '{"name": "Alice"}'


def test_main_json_overrules_files(template_dir: Path):
    main(["template.txt", "variables.json", "out/", '--json={"name": "Carol"}'])
    assert Path("out/template.txt").read_text(encoding="utf-8") == "Hello Carol!\n"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("{", "`--json` is not valid JSON: Expecting property name"),
        ("[1]", "`--json` must be a JSON object, got '[1]'."),
        ('"name"', "`--json` must be a JSON object, got '\"name\"'."),
    ],
)
def test_main_json_invalid(
    template_dir: Path, capsys: pytest.CaptureFixture, value: str, message: str
):
    with pytest.raises(SystemExit) as exc_info:
        main(["template.txt", "variables.json", "out/", f"--json={value}"])
    assert exc_info.value.code == 2
    assert f"sc-render-jinja: error: {message}" in capsys.readouterr().err
    assert not Path("out/template.txt").exists()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["missing.txt", "variables.json", "out/"], "`template` must be an existing file"),
        (["template.txt", "missing.json", "out/"], "`variables` must be an existing file"),
    ],
)
def test_main_missing_input(
    template_dir: Path, capsys: pytest.CaptureFixture, argv: list[str], message: str
):
    with pytest.raises(SystemExit) as exc_info:
        main(argv)
    assert exc_info.value.code == 1
    assert capsys.readouterr().err.startswith(f"sc-render-jinja: error: {message}")
    assert not Path("out/template.txt").exists()


def test_main_variables_unsupported_extension(template_dir: Path, capsys: pytest.CaptureFixture):
    # The extension is checked before any file is read, so the file need not exist.
    with pytest.raises(SystemExit) as exc_info:
        main(["template.txt", "variables.json", "variables.txt", "out/"])
    assert exc_info.value.code == 2
    message = (
        "sc-render-jinja: error: `variables` must have the extension "
        "`.json`, `.toml`, `.yaml`, `.yml` or `.py`, got variables.txt.\n"
    )
    assert capsys.readouterr().err.endswith(message)
    assert not Path("out/template.txt").exists()


def test_main_variables_extension_any_case(template_dir: Path):
    Path("variables.JSON").write_text('{"name": "Bob"}', encoding="utf-8")
    main(["template.txt", "variables.JSON", "out/"])
    assert Path("out/template.txt").read_text(encoding="utf-8") == "Hello Bob!\n"
