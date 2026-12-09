# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for stepup.core.path."""

import errno
import ntpath
import os
import pathlib
import pickle
import re
import sys

import path as path_lib
import pytest

from stepup.core.exceptions import PathError
from stepup.core.path import (
    Path,
    _NtPath,
    _realpath_cached,
    anchor_path,
    apply_affixes,
    check_dest_not_input,
    check_extension,
    coerce_path,
    coerce_paths,
    coerce_paths2,
    coerce_str,
    dir_range_upper,
    ensure_dir,
    get_affixes,
    get_here,
    get_root,
    is_path_type,
    lower_extension,
    make_path_out,
    to_slash,
    translate,
    translate_back,
)


def test_path_class():
    path = Path("sub/dir") / "file.txt"
    assert path == "sub/dir/file.txt"
    assert type(path) is Path
    assert isinstance(path, path_lib.Path)
    assert isinstance(path, str)
    assert repr(path) == "Path('sub/dir/file.txt')"
    assert {type(p) for p in (path.parent, path.normpath(), path.with_suffix(".md"))} == {Path}
    assert Path("./sub/") == "./sub/"


def test_path_pickle():
    path = Path("./sub/dir/")
    back = pickle.loads(pickle.dumps(path))
    assert back == path
    assert type(back) is Path


def test_is_path_type():
    assert is_path_type(Path)
    assert is_path_type(path_lib.Path)
    assert is_path_type(_NtPath)
    assert not is_path_type(str)
    assert not is_path_type(pathlib.Path)
    assert not is_path_type(Path("foo"))


def test_to_slash():
    assert to_slash("sub/dir/") == "sub/dir/"
    if sys.platform == "win32":
        assert to_slash("c:\\Users\\me\\") == "C:/Users/me/"
        assert to_slash("\\\\?\\C:\\Users\\me") == "C:/Users/me"
    else:
        assert to_slash("sub\\name") == "sub\\name"


@pytest.mark.parametrize(
    ("arg", "expected"),
    [
        ("sub\\dir\\file.txt", "sub/dir/file.txt"),
        ("sub/dir\\file.txt", "sub/dir/file.txt"),
        (".\\sub\\", "./sub/"),
        ("out\\", "out/"),
        ("c:\\Users\\me", "C:/Users/me"),
        ("c:/Users/me", "C:/Users/me"),
        ("C:rel", "C:rel"),
        ("\\\\server\\share\\dir", "//server/share/dir"),
        ("\\\\?\\c:\\Users\\me", "C:/Users/me"),
        ("//?/C:/Users/me", "C:/Users/me"),
        ("\\\\?\\UNC\\server\\share\\dir", "//server/share/dir"),
        ("\\\\.\\pipe\\name", "//./pipe/name"),
        (pathlib.PureWindowsPath("sub/dir/file.txt"), "sub/dir/file.txt"),
        (path_lib.Path("sub\\file.txt"), "sub/file.txt"),
        ("a", "a"),
        ("", ""),
    ],
)
def test_nt_path_constructor(arg, expected):
    path = _NtPath(arg)
    assert path == expected
    assert type(path) is _NtPath
    assert type(str(path)) is str


def test_nt_path_constructor_invalid():
    with pytest.raises(TypeError):
        _NtPath(None)


def test_nt_path_join():
    path = _NtPath("sub/dir")
    for result in path / "file.txt", path / _NtPath("file.txt"), path.joinpath("file.txt"):
        assert result == "sub/dir/file.txt"
        assert type(result) is _NtPath
    assert "top" / path == "top/sub/dir"
    assert path / "nested\\file.txt" == "sub/dir/nested/file.txt"
    assert path / pathlib.PureWindowsPath("a/b") == "sub/dir/a/b"
    assert path / "" == "sub/dir/"
    assert path + "\\file.txt" == "sub/dir/file.txt"
    assert "top\\" + path == "top/sub/dir"
    assert path / "C:/abs" == "C:/abs"


def test_nt_path_parts():
    path = _NtPath("C:/Users/me/proj/x.tar.gz")
    assert path.parent == "C:/Users/me/proj"
    assert path.name == "x.tar.gz"
    assert path.stem == "x.tar"
    assert path.suffix == ".gz"
    assert path.drive == "C:"
    assert path.with_suffix(".md") == "C:/Users/me/proj/x.tar.md"
    assert path.with_name("y") == "C:/Users/me/proj/y"
    assert path.splitall() == ["C:/", "Users", "me", "proj", "x.tar.gz"]
    assert path.splitpath() == ("C:/Users/me/proj", "x.tar.gz")
    assert path.splitdrive() == ("C:", "/Users/me/proj/x.tar.gz")
    assert path.splitext() == ("C:/Users/me/proj/x.tar", ".gz")
    # The parent of a directory directly under the root is the root, not the drive alone,
    # which would be a relative path.
    assert _NtPath("C:/Users").parent == "C:/"
    assert _NtPath("sub/file.txt").parent == "sub"
    assert _NtPath("file.txt").parent == ""


def test_nt_path_unc():
    path = _NtPath("//server/share/dir/file.txt")
    assert path.splitdrive() == ("//server/share", "/dir/file.txt")
    assert path.parent.parent == "//server/share/"
    assert path.isabs()


def test_nt_path_isabs():
    assert _NtPath("C:/Users").isabs()
    assert _NtPath("C:/").isabs()
    assert _NtPath("//server/share").isabs()
    # A root without a drive counts as absolute, in every Python version.
    assert _NtPath("/dir/file.txt").isabs()
    assert not _NtPath("sub/file.txt").isabs()
    assert not _NtPath("C:rel").isabs()
    assert not _NtPath("C:").isabs()
    assert not _NtPath("").isabs()


@pytest.mark.parametrize(
    ("arg", "expected"),
    [
        ("./a/../b/", "b"),
        ("a//b/./c", "a/b/c"),
        ("../x", "../x"),
        ("C:/a/../b", "C:/b"),
        (".", "."),
        ("a/..", "."),
    ],
)
def test_nt_path_normpath(arg, expected):
    result = _NtPath(arg).normpath()
    assert result == expected
    assert type(result) is _NtPath


@pytest.mark.parametrize(
    ("path", "start", "expected"),
    [
        ("C:/Users/me/proj/x.txt", "C:/Users/me", "proj/x.txt"),
        ("C:/Users/me", "C:/Users/me/proj/sub", "../.."),
        ("C:/Users/me", "C:/Users/me", "."),
        # Drive letters and path components are compared without regard to case.
        ("C:/Users/me/proj/x.txt", "c:/users/ME", "proj/x.txt"),
        # There is no relative path between two drives.
        ("C:/Users/me/x.txt", "D:/data", "C:/Users/me/x.txt"),
    ],
)
def test_nt_path_relpath(path, start, expected):
    result = _NtPath(path).relpath(start)
    assert result == expected
    assert type(result) is _NtPath


def test_nt_path_replace():
    """A substitution has the result of `str.replace`, without normalization."""
    path = _NtPath("C:/Users/me/x.txt")
    native = path.replace("/", "\\")
    assert native == "C:\\Users\\me\\x.txt"
    assert type(native) is _NtPath
    assert path.replace(".txt", ".md") == "C:/Users/me/x.md"
    assert path.replace("/", "\\", 1) == "C:\\Users/me/x.txt"
    # Passing the result to StepUp again restores its spelling.
    assert _NtPath(native) == path


def test_nt_path_module_plain_arguments():
    """The functions of the path module also work on instances of the class."""
    module = _NtPath.module
    paths = [_NtPath("C:/a/b/c"), _NtPath("C:/a/b/d")]
    assert module.commonpath(paths) == "C:/a/b"
    assert module.relpath(paths[0], start=paths[1]) == "../c"
    assert module.split(paths[0]) == ("C:/a/b", "c")
    assert module.isabs(paths[0])
    assert module.sep == "/"


def test_nt_path_pathlib():
    """`pathlib` parses a path into the same components as it does for a plain string."""
    path = _NtPath("C:/Users/me/proj/x.tar.gz")
    pure = pathlib.PureWindowsPath(path)
    assert pure == pathlib.PureWindowsPath("C:/Users/me/proj/x.tar.gz")
    assert pure.name == "x.tar.gz"
    assert pure.stem == "x.tar"
    assert pure.parent == pathlib.PureWindowsPath("C:/Users/me/proj")
    assert pure.parts == ("C:\\", "Users", "me", "proj", "x.tar.gz")
    assert str(pure.relative_to("C:/Users/me")) == "proj\\x.tar.gz"
    assert (pathlib.PureWindowsPath("a") / _NtPath("b/c")).parts == ("a", "b", "c")
    assert pure.as_posix() == path


def test_nt_path_ntpath():
    """The functions of `ntpath` treat a path like a plain string."""
    paths = [_NtPath("C:/a/b/c"), _NtPath("C:/a/b/d")]
    assert ntpath.commonpath(paths) == "C:\\a\\b"
    assert ntpath.normpath(paths[0]) == "C:\\a\\b\\c"
    assert ntpath.basename(paths[0]) == "c"
    assert ntpath.dirname(paths[0]) == "C:/a/b"
    assert ntpath.splitdrive(_NtPath("//server/share/dir")) == ("//server/share", "/dir")
    assert _NtPath(ntpath.join(paths[0], "e")) == "C:/a/b/c/e"


def test_nt_path_upstream():
    """A path of the `path` library is normalized when it is given to StepUp."""
    upstream = path_lib.Path.using_module(ntpath)("sub") / "file.txt"
    assert upstream == "sub\\file.txt"
    assert _NtPath(upstream) == "sub/file.txt"
    assert _NtPath("top") / upstream == "top/sub/file.txt"


@pytest.mark.skipif(sys.platform != "win32", reason="Tests the paths of Windows.")
def test_path_windows(path_tmp):
    assert issubclass(Path, _NtPath)
    assert "\\" not in Path.cwd()
    assert Path.cwd() == Path(os.getcwd())
    assert Path("sub\\dir") / "file.txt" == "sub/dir/file.txt"
    assert "\\" not in path_tmp
    path = path_tmp / "sub" / "file.txt"
    path.parent.makedirs_p()
    path.write_text("hello", encoding="utf-8")
    assert "\\" not in path.realpath()
    assert path.absolute() == path
    assert path_tmp.glob("*/*.txt") == [path]
    assert list(path_tmp.walkfiles()) == [path]
    assert path.relpath(path_tmp) == "sub/file.txt"
    assert Path(str(path).lower()).relpath(path_tmp) == "sub/file.txt"
    assert Path("~/x").expanduser() == Path(os.path.expanduser("~")) / "x"
    # Other libraries see the same file.
    assert pathlib.Path(path).name == "file.txt"
    assert pathlib.Path(path).read_text(encoding="utf-8") == "hello"
    assert os.path.normpath(path) == str(path).replace("/", "\\")
    assert coerce_str(pathlib.Path("sub/dir")) == "sub/dir"
    assert coerce_path("sub\\dir\\") == "sub/dir/"
    assert get_affixes(".\\sub\\") == ("./", "/")


@pytest.mark.skipif(sys.platform == "win32", reason="Tests the paths of POSIX systems.")
def test_path_posix():
    """A backslash is an ordinary character in a file name."""
    assert not issubclass(Path, _NtPath)
    assert Path("sub\\name") == "sub\\name"
    assert Path("sub\\name").parent == ""
    assert coerce_str("sub\\name") == "sub\\name"
    assert Path("a/b").replace("/", "\\") == "a\\b"


def test_coerce_path():
    for arg in "sub/asdf", Path("sub/asdf"), pathlib.PurePath("sub/asdf"):
        result = coerce_path(arg)
        assert isinstance(result, Path)
        assert result == Path("sub/asdf")


def test_coerce_path_affixes():
    # A trailing slash in a str is preserved, but pathlib strips it at construction.
    assert coerce_path("dir/") == "dir/"
    assert coerce_path(pathlib.PurePath("dir/")) == "dir"


def test_coerce_paths():
    # A single path-like argument.
    for arg in "sub/asdf", Path("sub/asdf"), pathlib.PurePath("sub/asdf"):
        result = coerce_paths(arg)
        assert result == [Path("sub/asdf")]
        assert all(isinstance(item, Path) for item in result)
    # A mixed collection of path-like arguments.
    result = coerce_paths(["a/b", Path("c/d"), pathlib.PurePath("e/f")])
    assert result == [Path("a/b"), Path("c/d"), Path("e/f")]
    assert all(isinstance(item, Path) for item in result)
    # An empty collection.
    assert coerce_paths(()) == []


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            [
                "a/b",
                [Path("c/d"), pathlib.PurePath("e/f")],
                ("g/h",),
                [],
            ],
            [Path("a/b"), Path("c/d"), Path("e/f"), Path("g/h")],
        ),
        ([], []),
    ],
)
def test_coerce_paths2(args, expected):
    result = coerce_paths2(args)
    assert result == expected
    assert all(isinstance(item, Path) for item in result)


@pytest.mark.parametrize(
    ("arg", "expected"),
    [
        ("sub/asdf", "sub/asdf"),
        (Path("sub/asdf"), "sub/asdf"),
        (pathlib.PurePath("sub/asdf"), "sub/asdf"),
    ],
)
def test_coerce_str(arg, expected):
    # os.fspath semantics: str is returned unchanged; os.PathLike is converted to str.
    assert coerce_str(arg) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("foo", ("", "")),
        ("sub/foo", ("", "")),
        ("./foo", ("./", "")),
        ("foo/", ("", "/")),
        ("./foo/", ("./", "/")),
        ("./sub/foo/", ("./", "/")),
        ("/foo", ("", "")),
        ("/foo/", ("", "/")),
        (".", ("", "")),
        ("..", ("", "")),
        ("./", ("", "/")),
    ],
)
def test_get_affixes(path, expected):
    assert get_affixes(path) == expected


@pytest.mark.parametrize(
    ("path", "leading", "trailing", "expected"),
    [
        ("foo", "", "", "foo"),
        ("sub/foo", "", "", "sub/foo"),
        ("foo", "./", "", "./foo"),
        ("foo", "", "/", "foo/"),
        ("foo", "./", "/", "./foo/"),
        ("sub/foo", "./", "/", "./sub/foo/"),
    ],
)
def test_apply_affixes(path, leading, trailing, expected):
    assert apply_affixes(path, leading, trailing) == expected


@pytest.mark.parametrize(
    ("path", "leading", "trailing"),
    [
        ("foo", "../", ""),  # leading must be "" or "./"
        ("foo", ".", ""),  # leading must be "" or "./"
        ("foo", "", "//"),  # trailing must be "" or "/"
        ("foo", "", "."),  # trailing must be "" or "/"
        ("./foo", "./", ""),  # path already has a leading "./"
        ("/foo", "./", ""),  # path already has a leading "/"
        ("foo/", "", "/"),  # path already has a trailing "/"
    ],
)
def test_apply_affixes_invalid(path, leading, trailing):
    with pytest.raises(ValueError):
        apply_affixes(path, leading, trailing)


@pytest.mark.parametrize(
    "path",
    ["foo", "sub/foo", "./foo", "foo/", "./foo/", "./sub/foo/", "/foo", "/foo/", "./"],
)
def test_affixes_round_trip(path):
    # Extracting the affixes and re-applying them to the stripped path restores the original.
    leading, trailing = get_affixes(path)
    stripped = path[len(leading) : len(path) - len(trailing)]
    assert apply_affixes(stripped, leading, trailing) == path


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("out/", "out0"),
        ("out/report/", "out/report0"),
        ("é/", "é0"),
    ],
)
def test_dir_range_upper(path, expected):
    # The exclusive upper bound must sort just past every label under the directory
    # (byte-wise, matching SQLite's default BINARY collation on node.label), while a
    # boundary sibling sharing the prefix without the slash falls outside the range.
    upper = dir_range_upper(path)
    assert upper == expected
    assert path < upper  # the directory node itself is in range
    assert path <= f"{path}sub/file.txt" < upper
    assert not (path <= path[:-1] + "_sibling" < upper)


def test_ensure_dir(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    ensure_dir("a/b/c")
    assert Path("a/b/c").is_dir()
    ensure_dir("a/b/c")
    ensure_dir(pathlib.Path("a/b/d"))
    assert Path("a/b/d").is_dir()
    ensure_dir(path_tmp / "a/e/")
    assert Path("a/e").is_dir()


def _check_not_a_directory(exc_info: pytest.ExceptionInfo, filename: str):
    """Check every attribute of the error, which must be the same on all platforms."""
    assert exc_info.type is NotADirectoryError
    assert exc_info.value.errno == errno.ENOTDIR
    assert exc_info.value.strerror == "Not a directory"
    assert exc_info.value.filename == filename
    assert type(exc_info.value.filename) is str
    assert str(exc_info.value) == f"[Errno {errno.ENOTDIR}] Not a directory: {filename!r}"


@pytest.mark.parametrize(
    ("dir_path", "blocker"),
    [
        ("sub", "sub"),
        ("sub/", "sub"),
        ("sub/deeper", "sub"),
        ("sub/deeper/deepest", "sub"),
        (pathlib.PurePath("sub", "deeper"), "sub"),
        ("ok/sub/deeper", "ok/sub"),
    ],
)
def test_ensure_dir_file_in_the_way(
    monkeypatch: pytest.MonkeyPatch, path_tmp: Path, dir_path: str | pathlib.PurePath, blocker: str
):
    monkeypatch.chdir(path_tmp)
    Path("ok").makedirs()
    Path(blocker).write_text("", encoding="utf-8")
    with pytest.raises(OSError) as exc_info:
        ensure_dir(dir_path)
    _check_not_a_directory(exc_info, blocker)


def test_ensure_dir_absolute(path_tmp: Path):
    (path_tmp / "sub").write_text("", encoding="utf-8")
    with pytest.raises(OSError) as exc_info:
        ensure_dir(path_tmp / "sub/deeper")
    _check_not_a_directory(exc_info, str(path_tmp / "sub"))


@pytest.mark.requires_symlinks
def test_ensure_dir_symlink_to_dir(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    Path("real").makedirs()
    Path("link").symlink_to("real", target_is_directory=True)
    ensure_dir("link")
    ensure_dir("link/sub")
    assert Path("real/sub").is_dir()


@pytest.mark.requires_symlinks
@pytest.mark.parametrize(("dir_path", "blocker"), [("link", "link"), ("link/sub", "link")])
def test_ensure_dir_dangling_symlink(
    monkeypatch: pytest.MonkeyPatch, path_tmp: Path, dir_path: str, blocker: str
):
    monkeypatch.chdir(path_tmp)
    Path("link").symlink_to("missing", target_is_directory=True)
    with pytest.raises(OSError) as exc_info:
        ensure_dir(dir_path)
    _check_not_a_directory(exc_info, blocker)


@pytest.mark.requires_symlinks
def test_ensure_dir_symlink_to_file(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    Path("file").write_text("", encoding="utf-8")
    Path("link").symlink_to("file")
    with pytest.raises(OSError) as exc_info:
        ensure_dir("link/sub")
    _check_not_a_directory(exc_info, "link")


@pytest.mark.requires_file_modes
def test_ensure_dir_read_only_parent(monkeypatch: pytest.MonkeyPatch, path_tmp: Path):
    monkeypatch.chdir(path_tmp)
    Path("parent").makedirs()
    Path("parent").chmod(0o555)
    try:
        if os.access("parent", os.W_OK):
            pytest.skip("Permission bits do not apply to this user, e.g. root.")
        with pytest.raises(PermissionError):
            ensure_dir("parent/sub")
    finally:
        Path("parent").chmod(0o755)


def test_make_path_out():
    assert make_path_out("foo.svg", None, ".pdf") == "foo.pdf"
    assert make_path_out("foo.svg", "dst/", ".pdf") == "dst/foo.pdf"
    assert make_path_out("foo.svg", "dst/", None) == "dst/foo.svg"
    assert make_path_out("foo.svg", "bar.pdf", ".pdf") == "bar.pdf"
    assert make_path_out("sub/foo.svg", None, ".pdf") == "sub/foo.pdf"
    assert make_path_out("sub/foo.svg", "dst/", ".pdf") == "dst/foo.pdf"
    assert make_path_out("sub/foo.svg", "dst/", None) == "dst/foo.svg"
    assert make_path_out("sub/foo.svg", "bar.pdf", ".pdf") == "bar.pdf"
    message = "`dest` must have the extension `.pdf`, got bar.txt."
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        make_path_out("foo.svg", "bar.txt", ".pdf")
    with pytest.raises(ValueError):
        make_path_out("foo.pdf", "foo.pdf", ".pdf")
    with pytest.raises(ValueError):
        make_path_out("foo.pdf", None, ".pdf")
    with pytest.raises(ValueError):
        make_path_out("foo.pdf", None, None)


def test_make_path_out_other_exts():
    assert make_path_out("foo.svg", None, ".pdf", [".png"]) == "foo.pdf"
    assert make_path_out("foo.svg", "bar.png", ".pdf", [".png"]) == "bar.png"
    with pytest.raises(ValueError):
        make_path_out("foo.svg", "bar.jpg", ".pdf", [".png"])


def test_make_path_out_other_exts_message():
    other_exts = (ext for ext in [".png", ".pdf", ".svg", ".png"])
    message = "`dest` must have the extension `.pdf` (default), `.png` or `.svg`, got sub/bar.jpg."
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        make_path_out("foo.svg", "sub/bar.jpg", ".pdf", other_exts)


def test_make_path_out_case():
    """An extension matches in any case, and the output cannot be the input in another case."""
    assert make_path_out("foo.svg", "bar.PDF", ".pdf") == "bar.PDF"
    assert make_path_out("foo.svg", "bar.Png", ".pdf", [".png"]) == "bar.Png"
    assert make_path_out("foo.SVG", None, ".pdf") == "foo.pdf"
    message = (
        "`dest` must give an output path other than the input path foo.PDF, "
        "ignoring case, got foo.pdf."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        make_path_out("foo.PDF", None, ".pdf")
    with pytest.raises(ValueError):
        make_path_out("Notes.txt", "notes.txt", None)
    with pytest.raises(ValueError):
        make_path_out("Notes.txt", "./sub/../notes.txt", None)


def test_make_path_out_reject_existing_dir(path_tmp: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(path_tmp)
    Path("out").mkdir()
    # Without the flag, an existing directory without a trailing slash is a file name.
    assert make_path_out("foo.svg", "out", None) == "out"
    assert make_path_out("foo.svg", "out/", ".pdf", reject_existing_dir=True) == "out/foo.pdf"
    assert make_path_out("foo.svg", "bar.pdf", ".pdf", reject_existing_dir=True) == "bar.pdf"
    assert make_path_out("foo.svg", None, ".pdf", reject_existing_dir=True) == "foo.pdf"
    message = "`dest` must end with / for a directory, got out. Use out/ to write out/foo.pdf."
    with pytest.raises(PathError, match=f"^{re.escape(message)}$"):
        make_path_out("foo.svg", "out", ".pdf", reject_existing_dir=True)
    # The suggestion is checked as well, so it never names the input itself.
    with pytest.raises(PathError, match="other than the input path"):
        make_path_out("foo.svg", ".", None, reject_existing_dir=True)


def test_make_path_out_name(path_tmp: Path, monkeypatch: pytest.MonkeyPatch):
    """All messages name the argument given by `name`."""
    monkeypatch.chdir(path_tmp)
    Path("out").mkdir()
    with pytest.raises(PathError, match=r"^`dst` must have the extension"):
        make_path_out("foo.svg", "bar.txt", ".pdf", name="dst")
    with pytest.raises(PathError, match=r"^`dst` must give an output path other than"):
        make_path_out("foo.svg", "foo.svg", None, name="dst")
    with pytest.raises(PathError, match=r"^`dst` must end with / for a directory"):
        make_path_out("foo.svg", "out", None, reject_existing_dir=True, name="dst")
    # The suggestion is checked with the same name.
    with pytest.raises(PathError, match=r"^`dst` must give an output path other than"):
        make_path_out("foo.svg", ".", None, reject_existing_dir=True, name="dst")


@pytest.mark.parametrize("dest", ["a.pdf", "./A.PDF", "sub/../b.pdf", pathlib.PurePath("b.pdf")])
def test_check_dest_not_input(dest):
    with pytest.raises(PathError, match=r"^`dest` must give an output path other than the input"):
        check_dest_not_input(["a.pdf", pathlib.PurePath("b.pdf")], dest)


def test_check_dest_not_input_accepted():
    check_dest_not_input([], "a.pdf")
    check_dest_not_input(["a.pdf", "sub/a.pdf"], "out/a.pdf")


def test_check_dest_not_input_name():
    message = (
        "`dst` must give an output path other than the input path Notes.txt, "
        "ignoring case, got notes.txt."
    )
    with pytest.raises(PathError, match=f"^{re.escape(message)}$"):
        check_dest_not_input(["Notes.txt"], "notes.txt", "dst")


@pytest.mark.parametrize(
    ("path", "extension"),
    [
        ("scan.pdf", ".pdf"),
        ("scan.PDF", ".pdf"),
        (pathlib.PurePath("sub.d/Data.Json"), ".json"),
        ("archive.tar.GZ", ".gz"),
        ("README", ""),
        ("sub.d/", ""),
    ],
)
def test_lower_extension(path: str | pathlib.PurePath, extension: str):
    assert lower_extension(path) == extension


@pytest.mark.parametrize(
    ("path", "extensions", "extension"),
    [
        ("doc.pdf", ".pdf", ".pdf"),
        ("Doc.PDF", ".pdf", ".pdf"),
        (pathlib.PurePosixPath("doc.Md"), [".md", ".html"], ".md"),
        ("sub.d/doc.html", (".md", ".html"), ".html"),
    ],
)
def test_check_extension(path: str | pathlib.PurePath, extensions: str | list[str], extension: str):
    assert check_extension(path, extensions, "path_doc") == extension


@pytest.mark.parametrize(
    ("path", "extensions", "message"),
    [
        ("doc.txt", ".pdf", "`path_doc` must have the extension `.pdf`, got doc.txt."),
        ("doc", ".pdf", "`path_doc` must have the extension `.pdf`, got doc."),
        ("out/", ".pdf", "`path_doc` must have the extension `.pdf`, got out/."),
        (
            "doc.txt",
            [".md", ".html"],
            "`path_doc` must have the extension `.md` or `.html`, got doc.txt.",
        ),
        (
            "doc.txt",
            [".md", ".html", ".md", ".pdf"],
            "`path_doc` must have the extension `.md`, `.html` or `.pdf`, got doc.txt.",
        ),
    ],
)
def test_check_extension_error(path: str, extensions: str | list[str], message: str):
    with pytest.raises(PathError) as excinfo:
        check_extension(path, extensions, "path_doc")
    assert str(excinfo.value) == message


def test_anchor_path(monkeypatch, path_tmp):
    (path_tmp / "base/sub").makedirs()
    monkeypatch.chdir(path_tmp / "base")
    assert anchor_path("a.txt") == path_tmp / "base/a.txt"
    assert anchor_path("./x/../a.txt") == path_tmp / "base/a.txt"
    assert anchor_path("../b.txt") == path_tmp / "b.txt"
    assert anchor_path(".") == path_tmp / "base"
    assert anchor_path("a.txt", "sub") == path_tmp / "base/sub/a.txt"
    assert anchor_path("a.txt", path_tmp) == path_tmp / "a.txt"
    assert anchor_path(path_tmp / "x/./y/../a.txt", "sub") == path_tmp / "x/a.txt"
    assert type(anchor_path("a.txt")) is Path


@pytest.mark.requires_symlinks
def test_anchor_path_symlinks(monkeypatch, path_tmp):
    """Symbolic links in `base` are resolved, those in `path` are not."""
    (path_tmp / "real/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    (path_tmp / "real/alias").symlink_to(path_tmp / "real/sub")
    monkeypatch.chdir(path_tmp / "link")
    assert anchor_path("alias/a.txt") == path_tmp / "real/alias/a.txt"
    assert anchor_path("a.txt", path_tmp / "link/alias") == path_tmp / "real/sub/a.txt"
    assert anchor_path("a.txt", "alias") == path_tmp / "real/sub/a.txt"
    assert anchor_path(path_tmp / "link/a.txt") == path_tmp / "link/a.txt"


@pytest.mark.parametrize("with_stepup_root", [True, False])
def test_translate(monkeypatch, path_tmp, with_stepup_root):
    if with_stepup_root:
        monkeypatch.setenv("STEPUP_ROOT", path_tmp)
        workdir = path_tmp / "foo/bar"
        workdir.makedirs()
        prefix = "foo/bar/"
    else:
        monkeypatch.delenv("STEPUP_ROOT", raising=False)
        workdir = path_tmp
        prefix = ""
    monkeypatch.chdir(workdir)
    assert translate("somefile.txt") == f"{prefix}somefile.txt"
    assert translate("somefile.txt", "../") == Path(f"{prefix}../somefile.txt").normpath()
    egg_rel = Path("/egg/somefile.txt").relpath(path_tmp.realpath())
    assert translate("somefile.txt", "/egg/") == egg_rel
    assert translate("/somefile.txt", "/egg/") == "/somefile.txt"
    assert translate("/egg/somefile.txt", "../") == "/egg/somefile.txt"
    assert translate("/somefile.txt", "../") == "/somefile.txt"


def test_translate_ignores_here(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp)
    (path_tmp / "foo/bar").makedirs()
    monkeypatch.chdir(path_tmp / "foo")
    monkeypatch.setenv("HERE", "foo/bar")
    assert translate("somefile.txt") == "foo/somefile.txt"
    assert translate_back("foo/somefile.txt") == "somefile.txt"


def test_get_here_root(monkeypatch, path_tmp):
    (path_tmp / "project/sub/deep").makedirs()
    (path_tmp / "outside").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project")
    monkeypatch.chdir(path_tmp / "project/sub")
    # Out-of-date environment variables are ignored.
    monkeypatch.setenv("HERE", "wrong")
    monkeypatch.setenv("ROOT", "wrong")
    assert get_here() == "sub"
    assert get_root() == ".."
    assert get_here("deep") == "sub/deep"
    assert get_root("deep/") == "../.."
    assert get_here("..") == "."
    assert get_root("..") == "."
    assert get_here(path_tmp / "outside") == "../outside"
    assert get_root(path_tmp / "outside") == "../project"
    monkeypatch.chdir(path_tmp / "outside")
    assert get_here() == "../outside"
    assert get_root() == "../project"


def test_get_here_root_no_stepup_root(monkeypatch, path_tmp):
    (path_tmp / "sub").makedirs()
    monkeypatch.delenv("STEPUP_ROOT", raising=False)
    monkeypatch.chdir(path_tmp)
    assert get_here() == "."
    assert get_root() == "."
    assert get_here("sub") == "sub"
    assert get_root("sub") == ".."


def test_get_here_root_symlinks(monkeypatch, path_tmp):
    (path_tmp / "real/project/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    (path_tmp / "real/project/alias").symlink_to(path_tmp / "real/project/sub")
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "link/project")
    monkeypatch.chdir(path_tmp / "link/project")
    # A symbolic link above the root is harmless.
    assert get_here("sub") == "sub"
    assert get_root("sub") == ".."
    # A symbolic link inside the project is resolved to the physical directory.
    assert get_here("alias") == "sub"
    monkeypatch.chdir(path_tmp / "link/project/alias")
    assert get_here() == "sub"
    assert get_root() == ".."


def test_translate_outside(monkeypatch, path_tmp):
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "foo")
    (path_tmp / "foo").makedirs()
    (path_tmp / "bar").makedirs()
    monkeypatch.chdir(path_tmp / "bar")
    assert translate("somefile.txt") == "../bar/somefile.txt"
    assert translate("somefile.txt", "../") == "../somefile.txt"
    assert translate("../foo/somefile.txt") == "somefile.txt"
    egg_rel = Path("/egg/somefile.txt").relpath((path_tmp / "foo").realpath())
    assert translate("somefile.txt", "/egg/") == egg_rel
    assert translate("/somefile.txt", "/egg/") == "/somefile.txt"
    assert translate("/egg/somefile.txt", "../") == "/egg/somefile.txt"
    assert translate("/somefile.txt", "../") == "/somefile.txt"


def test_translate_symlink_in_root(monkeypatch, path_tmp):
    (path_tmp / "real/project/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "link/project")
    monkeypatch.chdir(path_tmp / "link/project/sub")
    assert translate("somefile.txt") == "sub/somefile.txt"
    assert translate_back("sub/somefile.txt") == "somefile.txt"
    monkeypatch.chdir(path_tmp / "real/project")
    assert translate("somefile.txt") == "somefile.txt"
    assert translate_back("sub/somefile.txt") == "sub/somefile.txt"


def test_translate_absolute_workdir(monkeypatch, path_tmp):
    root = path_tmp / "project"
    (root / "sub").makedirs()
    (path_tmp / "outside").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", root)
    monkeypatch.chdir(root)
    # Inside the root, an absolute workdir gives the same result as a relative one.
    assert translate("b.txt", root / "sub") == "sub/b.txt"
    assert translate("b.txt", "sub") == "sub/b.txt"
    assert translate_back("sub/b.txt", root / "sub") == "b.txt"
    # Outside the root, the result is still relative to the root.
    assert translate("b.txt", path_tmp / "outside") == "../outside/b.txt"
    assert translate_back("../outside/b.txt", path_tmp / "outside") == "b.txt"
    # An absolute path is kept, also when it lies under the root or under the workdir.
    path_abs = root / "sub/b.txt"
    assert translate(path_abs, root / "sub") == path_abs
    assert translate(path_abs, "sub") == path_abs
    assert translate_back(path_abs, root / "sub") == path_abs
    assert translate_back(path_abs, "sub") == path_abs


@pytest.mark.requires_symlinks
def test_translate_absolute_workdir_symlinks(monkeypatch, path_tmp):
    (path_tmp / "real/project/sub").makedirs()
    (path_tmp / "link").symlink_to(path_tmp / "real")
    (path_tmp / "real/project/alias").symlink_to(path_tmp / "real/project/sub")
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "link/project")
    monkeypatch.chdir(path_tmp / "link/project")
    # The root may be spelled as in STEPUP_ROOT or physically.
    for root in path_tmp / "link/project", path_tmp / "real/project":
        assert translate("b.txt", root / "sub") == "sub/b.txt"
        assert translate_back("sub/b.txt", root / "sub") == "b.txt"
        # A symbolic link inside the project is not resolved, as for a relative workdir.
        assert translate("b.txt", root / "alias") == "alias/b.txt"
        assert translate_back("alias/b.txt", root / "alias") == "b.txt"
    assert translate("b.txt", "alias") == "alias/b.txt"


@pytest.mark.requires_symlinks
@pytest.mark.parametrize("absolute", [True, False])
def test_translate_ignores_disk(monkeypatch, path_tmp, absolute):
    """The result does not depend on whether the working directory exists or is a link."""
    root = path_tmp / "project"
    root.makedirs()
    (path_tmp / "elsewhere/sub").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", root)
    monkeypatch.chdir(root)
    workdir = root / "build/sub" if absolute else Path("build/sub")
    assert translate("b.txt", workdir) == "build/sub/b.txt"
    assert translate_back("build/sub/b.txt", workdir) == "b.txt"
    (root / "build").symlink_to(path_tmp / "elsewhere")
    _realpath_cached.cache_clear()
    assert translate("b.txt", workdir) == "build/sub/b.txt"
    assert translate_back("build/sub/b.txt", workdir) == "b.txt"


@pytest.mark.parametrize("with_stepup_root", [True, False])
def test_translate_back(monkeypatch, path_tmp, with_stepup_root):
    if with_stepup_root:
        monkeypatch.setenv("STEPUP_ROOT", path_tmp)
        workdir = path_tmp / "foo/bar"
        workdir.makedirs()
        prefix = "foo/bar/"
    else:
        monkeypatch.delenv("STEPUP_ROOT", raising=False)
        workdir = path_tmp
        prefix = ""
    monkeypatch.chdir(workdir)
    assert translate_back(f"{prefix}somefile.txt") == "somefile.txt"
    assert translate_back(Path(f"{prefix}../somefile.txt").normpath(), "../") == "somefile.txt"
    assert translate_back("/egg/somefile.txt", "/egg/") == "/egg/somefile.txt"
    assert translate_back("/somefile.txt", "/egg/") == "/somefile.txt"
    assert translate_back("/egg/somefile.txt", "../") == "/egg/somefile.txt"
    assert translate_back("/somefile.txt", "../") == "/somefile.txt"


def test_translate_back_outside(monkeypatch, path_tmp):
    (path_tmp / "project/source").makedirs()
    (path_tmp / "bar/egg").makedirs()
    monkeypatch.setenv("STEPUP_ROOT", path_tmp / "project/source/")
    monkeypatch.chdir(path_tmp / "bar/egg")
    assert translate_back("../public") == "../../project/public"
