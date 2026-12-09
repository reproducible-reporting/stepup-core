# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Specialized path operations.

Three members of this module are useful in `plan.py` files:

- [`Path`][stepup.core.path.Path] writes paths with `/` as the only separator, on every platform.
- [`get_here()`][stepup.core.path.get_here] and [`get_root()`][stepup.core.path.get_root]
  compute the values of the `HERE` and `ROOT` variables for the current working directory.

All other members are meant for developers of StepUp extension packages.
"""

import errno
import functools
import ntpath
import os
import shlex
import sys
import types
from collections.abc import Callable, Iterable
from typing import Any, Self

from path import Path as BasePath

from .exceptions import PathError

__all__ = (
    "Path",
    "StrPath",
    "anchor_path",
    "apply_affixes",
    "check_dest_not_input",
    "check_extension",
    "coerce_path",
    "coerce_paths",
    "coerce_paths2",
    "coerce_str",
    "dir_range_upper",
    "ensure_dir",
    "format_local_executable",
    "get_affixes",
    "get_here",
    "get_root",
    "get_stepup_root",
    "is_path_type",
    "lower_extension",
    "make_path_out",
    "parent_dir",
    "short_path",
    "to_slash",
    "translate",
    "translate_back",
)


StrPath = str | os.PathLike[str]
"""The type of a path-like argument: a `str` or any `os.PathLike`, such as a `pathlib.Path`.

Use it in the type hints of functions that accept paths written in a `plan.py`,
and convert such arguments with [`coerce_path()`][stepup.core.path.coerce_path]
or one of its variants.
"""


def _nt_to_slash(path: str) -> str:
    r"""Write a Windows path with `/` separators and an upper-case drive letter.

    The prefix of an extended-length path is removed:
    `\\?\C:\dir` becomes `C:/dir`, and `\\?\UNC\server\share` becomes `//server/share`.
    The drive letter is only changed when it is followed by a separator or by nothing,
    because a colon after a one-letter file name may also start the name of a data stream.
    """
    # The unbound `str.replace` returns an exact `str`, also for an instance of a subclass.
    path = str.replace(path, "\\", "/")
    if path.startswith("//?/UNC/"):
        path = "//" + path[8:]
    elif path.startswith("//?/"):
        path = path[4:]
    if path[1:2] == ":" and path[2:3] in ("/", "") and "a" <= path[0] <= "z":
        path = path[0].upper() + path[1:]
    return path


def to_slash(path: str) -> str:
    r"""Convert a path string received from the operating system to StepUp's spelling.

    Inside StepUp, `/` is the only path separator on every platform.
    On Windows, backslashes are replaced by `/`, the drive letter is written in upper case,
    and the prefix `\\?\` of an extended-length path is removed,
    because the operating system does not distinguish these spellings,
    while StepUp compares paths as strings.
    Some programs report paths with this prefix, as observed with Typst 0.15 on Windows.
    On other platforms, a backslash is an ordinary file name character
    and the path is returned unchanged.

    Use this function for plain strings.
    The constructor of [`Path`][stepup.core.path.Path] performs the same conversion.
    """
    if sys.platform == "win32":
        return _nt_to_slash(path)
    return path


def _plain(arg: Any) -> Any:
    """Convert a path argument to an exact `str`, and return any other argument unchanged.

    `os.fspath()` returns an instance of a `str` subclass as it is.
    Pure-Python functions of `ntpath` call `str` methods on their arguments,
    such as `replace`, which path classes may override.
    """
    if isinstance(arg, (str, os.PathLike)):
        arg = os.fspath(arg)
        return str(arg) if isinstance(arg, str) else arg
    if isinstance(arg, (list, tuple)):
        return [_plain(item) for item in arg]
    return arg


def _nt_to_slash_all(results: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_nt_to_slash(result) for result in results)


def _wrap_nt(func: Callable, convert: Callable | None) -> Callable:
    """Wrap a function of `ntpath` to take plain strings and, optionally, convert its result."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        result = func(
            *[_plain(arg) for arg in args],
            **{key: _plain(value) for key, value in kwargs.items()},
        )
        return result if convert is None else convert(result)

    return wrapper


def _nt_isabs(path: StrPath) -> bool:
    """Test whether a Windows path has a root, with or without a drive.

    `ntpath.isabs("/dir")` is true up to Python 3.12 and false in later versions,
    because such a path is relative to the current drive.
    StepUp treats it as absolute in all versions:
    the path does not depend on the current directory,
    which is what the callers of this function need to know.
    """
    path = _nt_to_slash(os.fspath(path))
    return path.startswith("/") or path[1:3] == ":/"


# Functions of `ntpath` that return a path, or a tuple of parts of a path.
_NT_STR_FUNCS = frozenset(
    {
        "abspath",
        "basename",
        "commonpath",
        "commonprefix",
        "dirname",
        "expanduser",
        "expandvars",
        "join",
        "normcase",
        "normpath",
        "realpath",
        "relpath",
    }
)
_NT_TUPLE_FUNCS = frozenset({"split", "splitdrive", "splitext", "splitroot"})


def _make_nt_slash_module() -> types.ModuleType:
    """Create a stand-in for `ntpath` whose functions return paths in StepUp's spelling.

    The results get the same conversion as the argument of the `_NtPath` constructor.
    Methods of `path.Path` compare results of these functions to parts of instances,
    which only works when both are spelled the same way.

    The set of functions follows `ntpath.__all__`,
    because some of them only exist in recent Python versions.
    """
    module = types.ModuleType("ntslashpath", "A variant of ntpath that returns forward slashes.")
    for name in ntpath.__all__:
        obj = getattr(ntpath, name)
        if callable(obj):
            if name in _NT_STR_FUNCS:
                obj = _wrap_nt(obj, _nt_to_slash)
            elif name in _NT_TUPLE_FUNCS:
                obj = _wrap_nt(obj, _nt_to_slash_all)
            else:
                obj = _wrap_nt(obj, None)
        setattr(module, name, obj)
    module.isabs = _nt_isabs
    module.sep = "/"
    module.altsep = "\\"
    return module


class _NtPath(BasePath):
    """The Windows flavor of `Path`.

    It only uses string operations of `ntpath`, which is importable on every platform,
    so that this class can be instantiated and tested everywhere.
    """

    # Two properties of this class are easy to break:
    #
    # - `os.fspath()` returns an instance of a `str` subclass unchanged,
    #   so `pathlib` and `ntpath` call `str` methods on the instance itself.
    #   `path.Path` overrides `replace`, `__add__` and `__radd__` to return a new path,
    #   which passes through the normalizing constructor.
    #   `replace` therefore builds its result without normalization,
    #   or `p.replace("/", "\\")` would return `p`,
    #   and `pathlib.Path(p)` would be parsed incorrectly.
    #   For the same reason, the `ntpath` variant converts its arguments to plain strings.
    # - Methods of `path.Path` compare results of the path module with parts of instances
    #   (e.g. `relpathto` with `normcase`),
    #   so the module and the constructor must produce the same spelling.

    module = _make_nt_slash_module()

    def __new__(cls, other: Any = ".") -> Self:
        return str.__new__(cls, _nt_to_slash(os.fspath(other)))

    def replace(self, target_or_old: str, *args) -> Self:
        """Rename the file (one argument) or substitute substrings (more arguments).

        The result of a substitution is not normalized,
        so that it is the same string as `str.replace` would return.
        """
        if args:
            return str.__new__(type(self), str.replace(self, target_or_old, *args))
        return super().replace(target_or_old)


class Path(_NtPath if sys.platform == "win32" else BasePath):
    r"""A file system path with `/` as its only separator, on every platform.

    This is a subclass of `path.Path` from the [path](https://pypi.org/project/path/) library,
    and therefore also of `str`.
    It preserves a leading `./` and a trailing `/`, which carry meaning in StepUp.

    On POSIX systems, it behaves exactly like `path.Path`.
    On Windows, the constructor replaces backslashes by `/`,
    writes the drive letter in upper case and removes the prefix `\\?\` of an extended-length path,
    and all methods return paths with `/` separators, e.g. `C:/Users/me/project/plan.py`.
    Windows accepts such paths in all its file system functions.
    Use `os.path.normpath()` to obtain the native spelling when another program requires it.
    """


def is_path_type(cls: Any) -> bool:
    """Test whether `cls` is the `Path` class of StepUp or of the `path` library, or a subclass.

    Use this function to recognize path objects created by a user,
    who may have imported either class.
    """
    return isinstance(cls, type) and issubclass(cls, BasePath)


def coerce_str(arg: StrPath) -> str:
    """Convert a path-like argument to a string in StepUp's spelling.

    See [`to_slash()`][stepup.core.path.to_slash] for the conversion on Windows.
    """
    return to_slash(os.fspath(arg))


def coerce_path(arg: StrPath) -> Path:
    """Convert a path-like argument to a `Path` instance."""
    return Path(os.fspath(arg))


def coerce_paths(args: StrPath | Iterable[StrPath]) -> list[Path]:
    """Convert a path-like argument or flat iterable to `Path` instances."""
    if isinstance(args, (str, os.PathLike)):
        args = [args]
    return [Path(os.fspath(arg)) for arg in args]


def coerce_paths2(args: Iterable[StrPath | Iterable[StrPath]]) -> list[Path]:
    """Convert an iterable of paths or path sub-iterables, flattening one level of nesting."""
    result = []
    for arg in args:
        if isinstance(arg, (str, os.PathLike)):
            result.append(Path(os.fspath(arg)))
        else:
            result.extend(Path(os.fspath(a)) for a in arg)
    return result


def get_affixes(path: StrPath) -> tuple[str, str]:
    """Get the leading `./` and trailing `/` of a path.

    Parameters
    ----------
    path
        The path from which the affixes will be extracted.

    Returns
    -------
    leading
        The leading `./` of the path, or `""` if there is none.
    trailing
        The trailing slash of the path, or `""` if there is none.

    Notes
    -----
    For the special case of the path `"./"`, the leading is `""` and the trailing is `"/"`.
    """
    path = coerce_str(path)
    trailing = ""
    if path.endswith("/"):
        trailing = "/"
        path = path[:-1]
    leading = "./" if path.startswith("./") else ""
    return leading, trailing


def apply_affixes(path: StrPath, leading: str, trailing: str) -> Path:
    """Apply leading `./` and trailing `/` slashes to a path.

    Parameters
    ----------
    path
        The path to which the affixes will be applied.
    leading
        The leading `./` to apply or `""`.
    trailing
        The trailing slash to apply or `""`.

    Raises
    ------
    PathError
        If the path already has a leading or trailing slash
        and the corresponding affix is not empty.
    ValueError
        If `leading` is neither `""` nor `"./"`,
        or if `trailing` is neither `""` nor `"/"`.
    """
    path = coerce_str(path)
    if leading != "":
        if leading != "./":
            raise ValueError(f"`leading` must be '' or './', got {leading!r}.")
        if path.startswith(("/", "./")):
            raise PathError(f"`path` must not start with / or ./ when `leading` is ./, got {path}.")
        path = leading + path
    if trailing != "":
        if trailing != "/":
            raise ValueError(f"`trailing` must be '' or '/', got {trailing!r}.")
        if path.endswith("/"):
            raise PathError(f"`path` must not end with / when `trailing` is /, got {path}.")
        path = path + trailing
    return coerce_path(path)


def parent_dir(path: StrPath) -> str:
    """The directory containing `path`, written as `.` when `path` has no directory part.

    A path ending in a separator names a directory,
    and its parent is then that same directory without the trailing separator.
    Strip the trailing separator before calling
    to get the directory one level up instead.

    Parameters
    ----------
    path
        An absolute path, or a path relative to some directory.

    Returns
    -------
    parent
        The parent directory, relative to the same directory as `path` unless absolute,
        never empty and without a trailing separator.
    """
    return str(coerce_path(path).parent) or "."


def ensure_dir(path: StrPath) -> None:
    """Create a directory and its missing parents, and do nothing when the directory exists.

    Unlike `makedirs_p()` of `path.Path`,
    this function does not succeed when `path` exists but is not a directory,
    and it raises the same error on every platform
    when something other than a directory exists at that path or at one of its parents.

    Parameters
    ----------
    path
        The directory to create.
        A symbolic link to a directory counts as a directory.

    Raises
    ------
    NotADirectoryError
        When `path` or one of its parents exists but is not a directory,
        e.g. a file or a dangling symbolic link.
        Its `errno` is `errno.ENOTDIR`, its `strerror` is `Not a directory`,
        and its `filename` is the path that is not a directory, as a `str` spelled with `/`,
        which is relative when `path` is relative.
    OSError
        Any other error of the operating system,
        e.g. a `PermissionError` when a parent is read-only.
    """
    path = coerce_path(path)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        blocker = _find_non_directory(path)
        if blocker is None:
            raise
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(blocker)) from exc


def _find_non_directory(path: Path) -> Path | None:
    """Return `path` or its nearest existing ancestor when that is not a directory.

    The walk stops at the first path that exists, without following a symbolic link,
    because the operating system could only reach that path through directories.
    The result is `None` when that path is a directory, or when no such path is found.
    """
    while True:
        if path.module.lexists(path):
            return None if path.is_dir() else path
        parent = path.parent
        if parent in ("", path):
            return None
        path = parent


def lower_extension(path: StrPath) -> str:
    """Return the extension of a path in lower case, e.g. `.pdf` for `scan.PDF`.

    Compare the extension of a path with the result of this function,
    so that a file is recognized whatever the case of its extension.
    A path without an extension gives an empty string.
    """
    return coerce_path(path).suffix.lower()


def check_extension(path: StrPath, extensions: str | Iterable[str], name: str) -> str:
    """Check that a path has one of the given extensions, ignoring case.

    Parameters
    ----------
    path
        The path to check.
    extensions
        The allowed extension, or several allowed extensions, in lower case, e.g. `.pdf`.
    name
        The name of the argument or the option that holds `path`, used in the error message.

    Returns
    -------
    extension
        The extension of `path` in lower case, as returned by `lower_extension()`,
        which is one of `extensions`.

    Raises
    ------
    PathError
        When the extension of `path` is not one of `extensions`.
    """
    extensions = [extensions] if isinstance(extensions, str) else list(dict.fromkeys(extensions))
    extension = lower_extension(path)
    if extension in extensions:
        return extension
    raise PathError(
        f"`{name}` must have the extension {_format_extensions(extensions)}, got {path}."
    )


def _format_extensions(extensions: list[str], default: bool = False) -> str:
    """Format extensions for an error message, each in backticks, joined by commas and "or".

    When `default` is `True`, the first extension is marked as the default.
    """
    items = [f"`{extension}`" for extension in extensions]
    if default and len(items) > 1:
        items[0] += " (default)"
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} or {items[-1]}"


def make_path_out(
    path_in: StrPath,
    dest: StrPath | None,
    ext: str | None,
    other_exts: Iterable[str] = (),
    *,
    reject_existing_dir: bool = False,
    name: str = "dest",
) -> Path:
    """Construct an output path given the input path, a destination and the expected extension.

    Parameters
    ----------
    path_in
        The input path from which the output path can be derived.
    dest
        Output destination: `None`, a directory with a trailing slash, or a file.
        When `None`, the output is next to `path_in`.
        When `dest` is a directory, the output has the name of `path_in`.
        In all three cases, the output must have extension `ext`,
        unless `ext` is `None` or the extension is one of `other_exts`.
        A destination file may write its extension in any case, e.g. `out.PDF` for `.pdf`.
    ext
        The (new) extension of the output in lower case, e.g. `.pdf`.
        When `None`, the extension of the input is preserved.
    other_exts
        Other extensions in lower case that are allowed for the output.
    reject_existing_dir
        When `True`, raise a `PathError` if `dest` has no trailing slash
        but is an existing directory,
        with a message that suggests the destination with a trailing slash.
        This reads the file system,
        so use it only when the output path is derived while the step runs,
        not while the plan is made.
    name
        The name of the argument or the option that holds `dest`, used in the error messages.

    Returns
    -------
    path_out
        A properly formatted output path.

    Raises
    ------
    PathError
        When the output path is equal to the input path, after normalization and ignoring case,
        when the output path does not have the expected extension,
        or when `reject_existing_dir` is `True` and `dest` is an existing directory
        without a trailing slash.
        Paths that differ only in case are the same file
        on the default file systems of macOS and Windows.
    """
    path_in = coerce_path(path_in)
    if dest is not None:
        dest = coerce_str(dest)
        # The trailing slash stays required,
        # so that the meaning of `dest` does not depend on what exists on disk.
        if reject_existing_dir and not dest.endswith("/") and Path(dest).is_dir():
            suggestion = make_path_out(path_in, f"{dest}/", ext, other_exts, name=name)
            raise PathError(
                f"`{name}` must end with / for a directory, got {dest}. "
                f"Use {dest}/ to write {suggestion}."
            )
    if dest is None or dest.endswith("/"):
        path_out = path_in
        if ext is not None:
            path_out = Path(path_out.stem + ext)
        if dest is None:
            path_out = path_in.parent / path_out
        else:
            path_out = path_out.basename()
            if dest not in (".", "./"):
                path_out = Path(dest) / path_out
    else:
        path_out = Path(dest)
    check_dest_not_input([path_in], path_out, name)
    if ext is None:
        return path_out
    extensions = list(dict.fromkeys([ext, *other_exts]))
    if lower_extension(path_out) in extensions:
        return path_out
    expected = _format_extensions(extensions, default=True)
    raise PathError(f"`{name}` must have the extension {expected}, got {path_out}.")


def check_dest_not_input(paths_in: Iterable[StrPath], dest: StrPath, name: str = "dest"):
    """Raise a `PathError` when an output file is also one of the inputs.

    Parameters
    ----------
    paths_in
        The input files.
    dest
        The output file.
    name
        The name of the argument or the option that holds `dest`, used in the error message.

    Raises
    ------
    PathError
        When `dest` is the same file as one of `paths_in`,
        after normalization and ignoring case.
        Paths that differ only in case are the same file
        on the default file systems of macOS and Windows.
    """
    dest = coerce_path(dest)
    key = dest.normpath().lower()
    for path_in in paths_in:
        path_in = coerce_path(path_in)
        if path_in.normpath().lower() == key:
            raise PathError(
                f"`{name}` must give an output path other than the input path {path_in}, "
                f"ignoring case, got {dest}."
            )


def short_path(path: str | Path) -> Path:
    """Shorten a path for display in a message.

    A path inside the working directory is made relative to it, with a `./` prefix.
    Any other path is shown as it is:
    an absolute path is easier to read than a relative one climbing out of the tree,
    and a path like `~/.config/stepup.toml` already says where it is.
    """
    path = Path(path)
    if not path.startswith(Path.cwd() + "/"):
        return path
    short = path.relpath()
    return short if short.startswith(".") else "./" / short


def get_stepup_root() -> Path:
    """Get the StepUp root directory.

    Returns
    -------
    stepup_root
        The StepUp root directory, which is either the value of `${STEPUP_ROOT}`,
        or the current working directory if the environment variable is not set.
        The returned path is absolute and normalized.
    """
    return Path(os.getenv("STEPUP_ROOT", os.getcwd())).absolute()


def get_here(workdir: StrPath = ".") -> Path:
    """Get the relative path from the StepUp root to a working directory.

    This is the Python counterpart of the environment variable `HERE`,
    which is not consulted, so the result is also correct in a process
    that changed its working directory without updating `HERE`.
    See [HERE and ROOT](../advanced_topics/here_and_root.md) for more details.

    Parameters
    ----------
    workdir
        The working directory, relative to the current working directory.
        The default is the current working directory itself.

    Returns
    -------
    here
        The relative path from the StepUp root to `workdir`.
        Both directories are physical paths, with all symbolic links resolved.
        The path starts with `../` when `workdir` lies outside the StepUp root.
    """
    return coerce_path(workdir).realpath().relpath(_get_real_root())


def get_root(workdir: StrPath = ".") -> Path:
    """Get the relative path from a working directory to the StepUp root.

    This is the Python counterpart of the environment variable `ROOT`,
    which is not consulted, so the result is also correct in a process
    that changed its working directory without updating `ROOT`.
    See [HERE and ROOT](../advanced_topics/here_and_root.md) for more details.

    Parameters
    ----------
    workdir
        The working directory, relative to the current working directory.
        The default is the current working directory itself.

    Returns
    -------
    root
        The relative path from `workdir` to the StepUp root.
        Both directories are physical paths, with all symbolic links resolved.
    """
    return _get_real_root().relpath(coerce_path(workdir).realpath())


def _get_real_root() -> Path:
    """Get the physical StepUp root, with all symbolic links resolved."""
    return _realpath_cached(get_stepup_root())


@functools.lru_cache(maxsize=16)
def _realpath_cached(path: Path) -> Path:
    """Resolve symbolic links, with caching because API functions may translate many paths."""
    return path.realpath()


def anchor_path(path: StrPath, base: StrPath = ".") -> Path:
    """Make a path absolute by joining it to a directory whose symbolic links are resolved.

    Relative paths computed between two anchored paths are then consistent,
    because all anchors are spelled physically.
    This matters on Windows, which reports the current directory
    through the path by which it was entered, symbolic links included,
    while POSIX reports it as a physical path.

    Parameters
    ----------
    path
        The path to anchor.
        Its own symbolic links are not resolved,
        so it need not exist and the result does not change when it is created later.
    base
        The directory to which a relative `path` is relative.
        If relative, it is relative to the current directory.
        It must exist, because its symbolic links are resolved.

    Returns
    -------
    anchored_path
        An absolute `path` as it is, after normalization,
        or the normalized join of the resolved `base` and a relative `path`.
    """
    path = coerce_path(path).normpath()
    if path.isabs():
        return path
    return (_realpath_cached(coerce_path(base).absolute()) / path).normpath()


def _matching_root(workdir: Path) -> Path:
    """Select the spelling of the StepUp root against which `workdir` can be compared lexically.

    A relative path computed from the spelled root is only valid as long as it stays below it,
    because the director follows `..` from the physical root,
    which may differ from the spelled one above a symbolic link.

    Parameters
    ----------
    workdir
        A normalized working directory, absolute or relative to the current directory.

    Returns
    -------
    root
        The value of `STEPUP_ROOT` when `workdir` is absolute and lies under it,
        and the physical root otherwise.
    """
    real_root = _get_real_root()
    if workdir.isabs():
        spelled_root = get_stepup_root()
        if spelled_root != real_root:
            rel = workdir.relpath(spelled_root)
            if not (rel.isabs() or rel == ".." or rel.startswith("../")):
                return spelled_root
    return real_root


def translate(path: StrPath, workdir: StrPath = ".") -> Path:
    """Normalize the path and, if relative, make it relative to `STEPUP_ROOT`.

    Neither `path` nor `workdir` is accessed on disk, so they need not exist,
    and the result does not change when they are created later.

    Parameters
    ----------
    path
        The path to translate.
        If relative, it is assumed to be relative to `workdir`.
    workdir
        The working directory.
        If relative, it is assumed to be relative to the current working directory.

    Returns
    -------
    translated_path
        An absolute `path` as it is, after normalization.
        A relative `path` relative to `STEPUP_ROOT`, whether `workdir` is absolute or relative,
        also when the result lies outside `STEPUP_ROOT`.
    """
    path = coerce_path(path).normpath()
    if not path.isabs():
        workdir = coerce_path(workdir).normpath()
        path = (anchor_path(workdir) / path).relpath(_matching_root(workdir))
    return path


def translate_back(path: StrPath, workdir: StrPath = ".") -> Path:
    """If relative, make the path relative to `workdir`, assuming it is relative to `STEPUP_ROOT`.

    This is the inverse of `translate()`.
    Neither `path` nor `workdir` is accessed on disk, so they need not exist.

    Parameters
    ----------
    path
        The path to translate.
        If relative, it is assumed to be relative to `STEPUP_ROOT`.
    workdir
        The working directory.
        If relative, it is assumed to be relative to the current working directory.

    Returns
    -------
    back_translated_path
        An absolute `path` as it is, after normalization.
        A relative `path` relative to `workdir`.
    """
    path = coerce_path(path).normpath()
    if not path.isabs():
        workdir = coerce_path(workdir).normpath()
        path = (_matching_root(workdir) / path).relpath(anchor_path(workdir))
    return path


def dir_range_upper(parent: str) -> str:
    """Compute the exclusive upper bound for a range of paths that are all under the given parent.

    SQL queries can define the range of all paths under parent with the following WHERE clause:

    ```sql
    WHERE path >= :parent AND path < :upper_bound
    ```

    where `:parent` is the parent path and `:upper_bound` is the result of this function.

    Raises
    ------
    ValueError
        If `parent` does not end with a trailing slash.
    """
    # `parent` must end in `/` (`0x2F`).
    # Since `0x2F + 1 == 0x30 == "0"`,
    # replacing the trailing slash with `"0"` gives the smallest string
    # that sorts (byte-wise) just past every label starting with `parent`,
    # so a SQL query can use it as a bound parameter instead of concatenating strings per row.
    if not parent.endswith("/"):
        raise ValueError(f"`parent` must end with a slash, got {str(parent)!r}.")
    return parent[:-1] + "0"


def format_local_executable(executable: StrPath) -> str:
    """Format a relative path to a local executable for execution in a shell.

    A path without a leading `./` or `../` gets a `./` prefix,
    so that a shell runs the file at that path instead of searching `PATH` for its name.

    Raises
    ------
    PathError
        If `executable` is an absolute path.
    """
    executable = coerce_path(executable)
    if executable.isabs():
        raise PathError(f"`executable` must not be an absolute path, got {str(executable)!r}.")
    relative = executable if executable.startswith(("./", "../")) else "." / executable
    return shlex.quote(relative)
