# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Application programming interface to the director.

To keep things simple, it is assumed that one Python process communicates with only one director.

All path arguments accept either a `str` or any `os.PathLike` object (such as a `pathlib.Path`).
`pathlib` normalizes away leading `./` and trailing `/` affixes at construction time.
For arguments where these affixes are significant
(the `dst` of `copy`, local executables, and the path variants of `getenv`),
pass a `str` or a `path.Path` to preserve them.

Relative paths passed to this API are relative to the current working directory
of the calling process, just like paths passed to `open()`.
The environment variables `HERE` and `ROOT` are never read by this API,
because they are out of date in a process that changed its working directory.
Where a path argument or `getenv()` refers to them,
their values are computed with [`get_here()`][stepup.core.path.get_here]
and [`get_root()`][stepup.core.path.get_root] instead,
for the directory to which the path is relative,
and they are not recorded as environment dependencies of the step.
See [`HERE` and `ROOT`](../advanced_topics/here_and_root.md) for more details.

Local variables holding a path use a prefix to state which form the path is in:

- `su_`: after environment variable substitution and normalization,
  still relative to the current working directory.
- `tr_`: after translation to the working directory of the director,
  which is the only form sent over RPC.

A path without such a prefix is in neither form yet:
it is the argument as given by the caller.
"""

import contextlib
import functools
import inspect
import json
import keyword
import logging
import math
import os
import re
import shlex
import string
import sys
import tomllib
from collections.abc import Callable, Generator, Iterable, Iterator
from runpy import run_path
from types import ModuleType, SimpleNamespace
from typing import Any

import attrs

from .cattrs import get_yaml_converter, json_converter
from .constants import (
    DEFAULT_RENDER_JINJA_MODE,
    DIRECTOR_LOG_DESCRIPTION,
    DIRECTOR_SOCKET_SENTINEL,
    LOADNS_EXTENSIONS,
    RENDER_JINJA_MODES,
    RESERVED_ENV_VARS,
)
from .enums import Need
from .exceptions import (
    AmendWhileHoldingError,
    EnvVarError,
    InputNotFoundError,
    PathError,
    StepUpError,
)
from .nglob import NamedGlob, has_any_wildcards, has_trailing_recursive_wildcard
from .path import (
    Path,
    StrPath,
    anchor_path,
    apply_affixes,
    check_dest_not_input,
    check_extension,
    coerce_path,
    coerce_paths,
    coerce_str,
    format_local_executable,
    get_affixes,
    get_here,
    get_root,
    get_stepup_root,
    is_path_type,
    make_path_out,
    translate,
    translate_back,
)
from .rpc.client import NO_RPC_TIMEOUT, BaseSyncRPCClient, DummySyncRPCClient, SocketSyncRPCClient
from .stepinfo import StepInfo
from .tracebacks import install_excepthook
from .utils import as_list, extract_env_overrides, parse_resources

__all__ = (
    "AmendTracker",
    "CommandArg",
    "amend",
    "call",
    "copy",
    "dumpns",
    "get_amended_info",
    "get_info",
    "get_job_i",
    "get_rpc_client",
    "getenv",
    "glob",
    "graph",
    "hold",
    "is_offline",
    "loadns",
    "plan",
    "render_jinja",
    "run",
    "script",
    "shq",
    "static",
    "step",
    "subs_env_vars",
    "track_amend",
)

logger = logging.getLogger(__name__)


# Variables whose values are computed for the current working directory,
# instead of being read from the environment, where they may be out of date.
_COMPUTED_ENV_VARS = {"HERE": get_here, "ROOT": get_root}

CommandArg = StrPath | Callable[..., StrPath]
"""The type of the `command` argument of `step()`, `run()` and `plan()`.

It is either a path-like object holding the command text,
or a callable that builds the command text from the step's own paths.
"""


#
# Basic API
#


def static(*paths: StrPath | Iterable[StrPath] | NamedGlob) -> list[Path]:
    """Declare static paths.

    Parameters
    ----------
    *paths
        One or more paths to declare as static, relative to the current working directory.
        Arguments may also be iterables of strings, or a `NamedGlob` instance
        (as returned by `glob()`).
        Each string can be one of:

        1. A literal path, containing no glob wildcards:
           it must refer to an existing file or directory.
           A file is declared immediately as a static path,
           unless it already belongs to a static tree registered by the same step,
           in which case this is a no-op and the tree remains the file's owner.
           A directory is registered as a static tree;
           files within it are lazily declared static the first time they are used as step inputs.
        2. A glob pattern with anonymous (`*`, `?`, `[abc]`) or named (`${*name}`) wildcards:
           it is expanded locally,
           and every match is classified the same way a literal path is, by what it is on disk.
           Zero matches is not an error.
           The pattern is registered with the calling step,
           so the step becomes pending when the set of matches changes,
           the same way `glob()` matches are tracked.
           A recursive `**` wildcard is accepted, except as the final path component,
           see `Raises` below.
           `static()` takes no keyword arguments,
           so a named wildcard always uses its default sub-pattern `*`;
           use `static(glob(pattern, **subs))` when the captures
           or a constrained sub-pattern are needed.

        A `NamedGlob` argument contributes its matches (`ng.files()`)
        the same way a pattern's matches do, without registering its pattern again:
        `glob()` already did that when it produced the object.

        Within a single `static()` call,
        directory arguments and matches are always registered before file arguments and matches,
        regardless of the order in which they were given.
        This still matters for `static("data/", "other/file.txt")`,
        where `data/` must exist as a tree before `other/file.txt` is checked against it,
        and for `static("data/", "data/sub/")`,
        where the parent tree must be registered before a nested one.
        It does not decide the outcome of mixing a tree with a file it contains:
        a single call declaring both is a no-op in either argument order,
        the same as declaring them in two separate calls in either order.

    Returns
    -------
    paths
        A sorted list of the files declared and the static tree roots registered by this call,
        tree roots with a trailing slash.
        Relative to the current working directory.

    Raises
    ------
    PathError
        When a literal path does not exist,
        or when a pattern ends with a recursive `**` wildcard
        (use `static("dir/")` to declare the directory as a static tree instead,
        and `glob()` when a recursive list of files is needed).
    StepUpError
        When a pattern is malformed, e.g. a named wildcard `${*}` without a name.
    EnvVarError
        When an environment variable in a path is undefined,
        or when a path contains an invalid variable identifier.
    GraphError
        When a directory overlaps with an existing static tree of another creator,
        when it already contains a file declared by another step,
        or when a file is declared inside another step's static tree.

    Notes
    -----
    Environment variables in `paths` are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.

    A glob metacharacter (`*`, `?`, `[`) in a literal argument is significant:
    a file named `table[1].csv` cannot be declared by spelling it out,
    since the argument is read as a pattern.
    Use `glob.escape()` from the standard library (`glob.escape("table[1].csv")`)
    to declare such a file by name.

    A pattern's matches are re-scanned on every run,
    so a zero-match pattern is not an error:
    it registers the pattern anyway,
    which is what lets a later run detect a newly created match.

    Declaring a static file or a static tree that the same step already declared is a silent no-op,
    so overlapping patterns and `static(glob(pattern))` compose within one plan instead of raising.
    This also covers a file inside a static tree the same step registered,
    in either declaration order: the tree remains the file's owner.
    The one exception is a step *output* inside the step's own static tree,
    which still raises, since an output is not a static declaration.

    Named wildcards (`${*name}`) are accepted,
    but their captured substrings are not part of the return value,
    and every named wildcard uses the default sub-pattern `*`
    because `static()` takes no keyword arguments.
    Use `glob()` to get either.
    """
    # Flatten the arguments and substitute environment variables in one pass.
    # A single `subs_env_vars()` context is used,
    # so the referenced environment variables are amended in one call.
    su_lit_paths = []
    su_pattern_matches = []
    su_match_paths = []
    with subs_env_vars() as subs_env:
        for arg in _iter_static_args(paths):
            if isinstance(arg, NamedGlob):
                # glob() already registered this pattern with the calling step
                # and its matches come from a file system scan,
                # so they need neither registration nor substitution here.
                su_match_paths.extend(arg.files())
                continue
            su_arg = subs_env(arg)
            if _is_glob_pattern(su_arg):
                ng = NamedGlob(su_arg)
                ng.glob()
                su_pattern_matches.append((su_arg, ng.files()))
                su_match_paths.extend(ng.files())
            else:
                su_lit_paths.append(su_arg)

    # Literal arguments must exist;
    # a match is guaranteed to exist by the scan that produced it,
    # so it is only classified, never checked.
    su_lit_files, su_lit_dirs = _check_inp_paths(su_lit_paths, "paths")
    su_match_files = []
    su_match_dirs = []
    for su_path in su_match_paths:
        (su_match_dirs if su_path.is_dir() else su_match_files).append(su_path)

    # Translate to the director's working directory.
    # Trailing separators are preserved for the patterns and their matches,
    # because the director re-globs the pattern on a later run and compares against these matches,
    # where a directory carries a trailing separator (see NamedGlob.glob).
    # The tree paths are sorted so a parent is registered before a child it contains.
    tr_trees = sorted({translate(su_path) for su_path in su_lit_dirs + su_match_dirs})
    tr_files = sorted({translate(su_path) for su_path in su_lit_files + su_match_files})
    tr_patterns = [
        (
            _keep_affixes(su_pattern, translate),
            sorted(_keep_affixes(su_path, translate) for su_path in su_matches),
        )
        for su_pattern, su_matches in su_pattern_matches
    ]

    # A pattern without matches must still reach the director,
    # so it can make this step pending when a match appears later.
    if len(tr_trees) + len(tr_files) + len(tr_patterns) > 0:
        get_rpc_client().call.declare_static(get_job_i(), tr_trees, tr_files, tr_patterns)

    # Report what this call covers, relative to the current working directory.
    return sorted(
        {Path(su_path) / "" for su_path in su_lit_dirs + su_match_dirs}
        | {Path(su_path) for su_path in su_lit_files + su_match_files}
    )


def glob(pattern: StrPath, **subs: str) -> NamedGlob:
    """Match a glob pattern against the file system, without declaring anything.

    `glob()` is a pure query:
    it scans the file system,
    registers the pattern with the calling step so the step becomes pending
    when the match set changes,
    and returns the matches.
    It creates no graph node and owns nothing it matches.

    Every match must already be justified some other way:
    inside a static tree declared with `static()`, or declared static by another plan.
    Use `static()` instead of `glob()` when the matches still need to be declared.

    Parameters
    ----------
    pattern
        A glob pattern relative to the current working directory.
        The pattern may contain anonymous wildcards (`*`, `**`) and named wildcards (`${*name}`).
    **subs
        Override the sub-pattern matched by each named wildcard.
        By default every named wildcard matches `*`.

    Returns
    -------
    ng
        A `NamedGlob` instance with all matched paths.
        Iteration yields `NamedGlobMatch` objects when named wildcards are present,
        or `Path` objects when only anonymous wildcards are used.
        Use `ng.matches()` or `ng.files()` to force either mode.
        Use `ng.single()` to assert and return exactly one matched path.
        Evaluates to `True` in a boolean context when at least one match exists.

    Raises
    ------
    StepUpError
        When the pattern is malformed, e.g. a named wildcard `${*}` without a name.
    GraphError
        When a match is a file that some step builds,
        or when a match lies under the `.stepup` directory.

    Notes
    -----
    Environment variables in `pattern` are substituted before matching,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.

    A wildcard-free `pattern` is a convenient existence probe:
    `glob()` never raises for a zero-match pattern,
    so `if glob("data.txt"):` tests whether the file exists without declaring it.
    Declare it only once the probe succeeds:

    ```python
    if glob("data.txt"):
        static("data.txt")
        ...
    ```

    A match that is not (yet) justified by a `static()` declaration is not rejected here:
    the plan that would declare it may not have run yet.
    It is instead checked once at the end of the build phase (if not other errors occurred),
    and reported as a warning if it is still unjustified by then.
    """
    # Substitute environment variables.
    with subs_env_vars() as subs_env:
        su_pattern = subs_env(pattern)
    tr_pattern = _keep_affixes(su_pattern, translate)

    # Collect all matches.
    ng = NamedGlob(su_pattern, subs)
    ng.glob()

    # `ng.files()` is sorted and deduplicated, which keeps the payload deterministic.
    # Directory matches keep their trailing separator,
    # which is how the director tells them apart from file matches
    # without a second, redundant list.
    tr_paths = [_keep_affixes(path, translate) for path in ng.files()]

    # The director records the pattern with the calling step and validates the matches:
    # a match that is a known build product, or lies under `.stepup`, raises.
    get_rpc_client().call.register_glob(get_job_i(), tr_pattern, subs, tr_paths)
    return ng


def step(
    command: CommandArg,
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
    workdir: StrPath = ".",
    shell: bool = False,
    env_overrides: dict[str, str] | None = None,
    need: Need = Need.DEFAULT,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Add a step to the build graph.

    Parameters
    ----------
    command
        Command to execute (in the given working directory).
        The command is sent to the director verbatim:
        no placeholder or environment-variable substitution is performed on it.
        Use [`shq()`][stepup.core.api.shq] to embed `inp`, `out` or `vol` paths,
        e.g. `step(f"cat {shq(inp)} > {shq(out)}", inp=inp, out=out)`.
        A callable may be given instead of the command text,
        to build the command from the step's own paths
        without first assigning those paths to a variable.
        It may declare any subset of the parameters `inp`, `out` and `vol`,
        which receive the corresponding path lists
        after environment variable substitution and normalization,
        and it must return the command,
        e.g. `step(lambda out: f"./gen.py {shq(out)}", out=["a.txt", "b.txt"])`.
        The callable is invoked once, while the step is being defined.
    inp
        File(s) required by the step.
        Relative paths are assumed to be relative to `workdir`.
        Directory inputs are not supported.
    env
        Environment variable(s) to which the step is sensitive.
        If they change, or when they are (un)defined, the step digest will change,
        such that the step cannot be skipped.
    recheck
        When `True`, the step runs at every start of StepUp,
        and in watch mode also after `stepup rebuild --recheck`, except with `offline`,
        so it can look at something that StepUp does not see, such as a remote server.
        This is equivalent to depending on the environment variable `STEPUP_STARTUP_I`,
        see [its reference](../reference/configuration.md#environment-variables-in-step-execution)
        and the [External Data](../advanced_topics/external_data.md) tutorial.
        Such a step cannot also depend on `STEPUP_BUILD_OFFLINE`,
        as explained in [Working Offline](../advanced_topics/external_data.md#working-offline).
    out
        File(s) created by the step.
        Relative paths are assumed to be relative to `workdir`.
        Directory outputs are not supported.
    vol
        Volatile file(s) created by the step.
        Relative paths are assumed to be relative to `workdir`.
        Directory outputs are not supported.
    workdir
        The directory where the command must be executed.
        The path is normalized before further processing.
        If this is a relative path, it is relative to the current working directory.
        (The default is the current directory.)
        It does not need to exist yet: StepUp creates it right before running the command,
        and removes it again when the step leaves the workflow and the directory is empty.
    shell
        When `True`, the command is passed to a POSIX shell,
        which is explained under `command` of [`run()`][stepup.core.api.run].
        When `False`, StepUp selects how to run the command from its form.
    env_overrides
        Step-specific environment variable overrides for the child process,
        e.g. `{"OMP_NUM_THREADS": "4"}`.
        These overrides (the variable **values** for the child process)
        are distinct from `env` (the variable **names** the step is sensitive to):
        a variable may not appear in both; otherwise a `StepUpError` is raised.
        [`run()`][stepup.core.api.run] and [`plan()`][stepup.core.api.plan]
        populate this automatically from leading `VAR=value` assignments in `command`;
        direct callers of `step()` must pass this argument explicitly.
    need
        The level of necessity for the step.
        Three values are allowed:

        - `Need.OPTIONAL` = only execute the step if some of its outputs are (indirectly) needed
          by a non-optional step.
        - `Need.DEFAULT` = execute the step unless the user specifies targets.
        - `Need.PLAN` = always execute the step because it is part of the plan.
    resources
        Named resources required to run this step, e.g. `{"gpu": 1}`.
        One may also provide the resources as a string, e.g. `"gpu:1,memgb:4"`.
        The step will not be scheduled until the required units are available,
        taking into account the units already held by other running steps.
        Resources not listed in `--resources` / `STEPUP_BUILD_RESOURCES`
        are treated as unavailable.
        The required units must be strictly positive and default to 1 when not given,
        e.g. `"gpu"` is equivalent to `"gpu:1"`.
    duration
        An initial estimate of the step's wall time in seconds,
        used by the scheduler (when `--duration` is enabled)
        to prioritize execution order before any measurement is available.
        Once the step has run, the scheduler overwrites this with the measured duration.
        When not given, a new step starts with a default estimate of `1.0`;
        a recycled step keeps its previously measured (or given) duration.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.
        It is equal to the result of [`get_info()`][stepup.core.api.get_info]
        when called inside the step.
        Hence, the `inp`, `out` and `vol` paths are normalized, without duplicates,
        and relative to `workdir`.
        Like the argument `workdir`, a relative `workdir` of the result
        is relative to the current directory.

    Raises
    ------
    PathError
        When `inp`, `out` or `vol` contain a directory.
    StepUpError
        When `command` is empty,
        when a command callable declares an unsupported parameter,
        when an env override collides with an `env` dependency or a reserved variable name,
        when `resources` is not a `dict`, a `str` or `None`,
        when a resource quantity is not a strictly positive integer,
        or when `duration` is not a finite non-negative number.

    Notes
    -----
    Environment variables in `inp`, `out`, `vol`, and `workdir` are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.

    Relative paths in `inp`, `out`, and `vol` are relative to the working directory of the new step.
    The same holds for `${HERE}` and `${ROOT}` in these paths,
    so they have the same meaning as in the command of the step.
    In `workdir`, they refer to the current working directory.
    """
    # Pre-process the arguments for the Director process.
    # The command is resolved after the environment variable substitution below,
    # because a callable command is built from the substituted paths.
    inp_paths = coerce_paths(inp)
    env_deps = set(as_list(env))
    if recheck:
        # Added before the validation of `env_overrides`, so that a collision is detected too.
        env_deps.add("STEPUP_STARTUP_I")
    out_paths = coerce_paths(out)
    vol_paths = coerce_paths(vol)

    # Validate the duration.
    # `bool` is a subclass of `int`, so it is excluded explicitly to catch callers confusing
    # this keyword-only argument with a `bool` flag such as `shell`.
    # `inf` is rejected too: an infinite duration estimate cannot be a genuine measurement
    # and almost certainly indicates a caller bug, e.g. an unguarded division.
    if duration is not None and (
        isinstance(duration, bool)
        or not isinstance(duration, int | float)
        or math.isnan(duration)
        or math.isinf(duration)
        or duration < 0
    ):
        raise StepUpError(f"`duration` must be a finite non-negative number, got {duration!r}.")

    # Validate the environment overrides against the env dependencies and reserved names.
    if env_overrides is not None:
        overlap = env_deps & set(env_overrides)
        if overlap:
            raise StepUpError(
                "`env` and `env_overrides` must not share a variable, "
                f"got {', '.join(sorted(overlap))}."
            )
        reserved = set(env_overrides) & RESERVED_ENV_VARS
        if reserved:
            raise StepUpError(
                "`env_overrides` must not override a variable set by StepUp, "
                f"got {', '.join(sorted(reserved))}."
            )

    with subs_env_vars() as subs_env:
        su_workdir = subs_env(workdir)
        su_inp_paths = [subs_env(inp_path, su_workdir) for inp_path in inp_paths]
        su_out_paths = [subs_env(out_path, su_workdir) for out_path in out_paths]
        su_vol_paths = [subs_env(vol_path, su_workdir) for vol_path in vol_paths]

    # Build the command text from the substituted paths when a callable is given.
    command = _resolve_command(command, su_inp_paths, su_out_paths, su_vol_paths)

    # Validate the command
    if len(command.strip()) == 0:
        raise StepUpError(f"`command` must not be empty, got {command!r}.")

    _check_no_directories(su_inp_paths, "inp", su_workdir)
    _check_no_directories(su_out_paths, "out", su_workdir)
    _check_no_directories(su_vol_paths, "vol", su_workdir)
    tr_inp_paths = [translate(inp_path, su_workdir) for inp_path in su_inp_paths]
    tr_out_paths = [translate(out_path, su_workdir) for out_path in su_out_paths]
    tr_vol_paths = [translate(vol_path, su_workdir) for vol_path in su_vol_paths]
    tr_workdir = translate(su_workdir)

    # Interpret the resources string, if needed.
    if resources is None:
        resources = {}
    elif isinstance(resources, str):
        resources = parse_resources(resources)
    elif not isinstance(resources, dict):
        raise StepUpError(f"`resources` must be a dict, a string or None, got {resources!r}.")
    # At this stage, we do not allow non-positive quantities of resources.
    # `bool` is a subclass of `int` and is excluded explicitly, for the same reason as
    # the `duration` check above.
    for resource, quantity in resources.items():
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise StepUpError(
                f"`resources[{resource!r}]` must be a strictly positive integer, got {quantity!r}."
            )

    # Warn when a planning step is registered from a non-planning creator.
    if need == Need.PLAN:
        creator_need_name = os.environ.get("STEPUP_STEP_NEED")
        if creator_need_name is not None and creator_need_name != Need.PLAN.name:
            print(
                f"WARNING: planning step '{command}' is registered from a non-planning step"
                f" (creator need={creator_need_name}). This is likely a workflow authoring error.",
                file=sys.stderr,
            )

    # Finally create the step.
    # Any inputs matching a static tree are declared UNCONFIRMED
    # and hashed/confirmed by the director in the background;
    # a step consuming one simply does not become runnable until that resolves
    # (see scheduler.py).
    # The step info sorts the paths and removes duplicates.
    tr_info = _make_tr_info(command, tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths)
    get_rpc_client().call.define_step(
        get_job_i(),
        command,
        tr_info.inp,
        tr_info.env,
        tr_info.out,
        tr_info.vol,
        tr_workdir,
        need.value,
        resources,
        shell,
        env_overrides,
        duration,
    )
    return _localize_step_info(tr_info, tr_workdir)


def call(
    executable: StrPath,
    function: str,
    /,
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
    workdir: StrPath = ".",
    args_file: StrPath | None = None,
    optional: bool = False,
    planning: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
    **kwargs: Any,
) -> StepInfo:
    """Register a step that calls a named function in an executable.

    Parameters
    ----------
    executable
        Path to the script or binary to invoke.
        Must contain a path separator (e.g. `./script.py` or `sub/script.py`)
        and must not be an absolute path.
        Positional-only, so that a same-named keyword argument
        can be forwarded to the called function.
    function
        Name of the function to invoke (first positional CLI argument).
        Positional-only, for the same reason as `executable`.
    inp
        Files declared as inputs to this step. Normalized to `list[str]`.
        Also forwarded to the function as `inp`.
    env, recheck
        See [`step()`][stepup.core.api.step] for more information.
        They are not forwarded to the function.
    out
        Files declared as outputs of this step. Normalized to `list[str]`.
        Also forwarded to the function as `out`.
    vol, workdir
        See [`step()`][stepup.core.api.step] for more information.
        They are not forwarded to the function.
    args_file
        Full filename for the serialized arguments.
        Relative paths are assumed to be relative to `workdir`.
        When given, arguments are written to this file (format inferred from extension)
        and passed via `--inp=<args_file>`;
        when absent, a JSON string is embedded directly in the command.
    optional
        When `True`, the step is only executed when needed by other steps.
        Mutually exclusive with `planning`.
    planning
        When `True`, the step is scheduled as a planner (`Need.PLAN`).
        Use this when the called function registers further steps.
        Mutually exclusive with `optional`.
    resources, duration
        See [`step()`][stepup.core.api.step] for more information.
        They are not forwarded to the function.
    **kwargs
        Additional keyword arguments forwarded to the function.
        Must be serializable to JSON by the `cattrs` JSON converter.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.

    Raises
    ------
    PathError
        When `executable` does not contain a path separator or is absolute,
        or when the extension of `args_file` is not `.json`, `.yaml` or `.yml`.
    StepUpError
        When `optional` and `planning` are both `True`,
        when `function` is not a valid Python function name,
        or when the inline JSON string exceeds 128 KiB (use `args_file` instead).
    """
    # Validate mutually exclusive flags.
    if optional and planning:
        raise StepUpError("`optional` and `planning` are mutually exclusive.")

    # Normalize the executable, keeping the affixes that mark it as a local executable.
    executable = _keep_affixes(executable, Path.normpath)

    # Perform environment variable substitutions before building the command.
    # This is somewhat redundant with the substitutions performed in `step()`.
    with subs_env_vars() as subs_env:
        su_workdir = subs_env(workdir)
        su_inp_paths = [subs_env(inp_path, su_workdir) for inp_path in coerce_paths(inp)]
        su_out_paths = [subs_env(out_path, su_workdir) for out_path in coerce_paths(out)]
        su_args_file = subs_env(args_file, su_workdir)

    # Validate executable path format.
    if "/" not in executable:
        raise PathError(
            "`executable` must contain a path separator, e.g. './script.py', "
            f"got {str(executable)!r}."
        )

    # Validate the executable is not absolute.
    if executable.isabs():
        raise PathError(f"`executable` must not be an absolute path, got {str(executable)!r}.")

    # Validate the function name.
    # A valid Python identifier that is not a reserved keyword
    # can never contain shell metacharacters,
    # so it is safe to interpolate unquoted into the command below.
    if not (function.isidentifier() and not keyword.iskeyword(function)):
        raise StepUpError(f"`function` must be a valid Python function name, got {function!r}.")

    # Build the forwarded kwargs dict (inp and out are included when not empty).
    forwarded = kwargs.copy()
    if len(su_inp_paths) > 0:
        forwarded["inp"] = su_inp_paths
    if len(su_out_paths) > 0:
        forwarded["out"] = su_out_paths

    # Build command and step inputs depending on args_file mode.
    if su_args_file is None:
        unstructured = json_converter.unstructure(forwarded)
        json_str = json.dumps(unstructured)
        size = len(json_str.encode())
        if size > 128 * 1024:
            raise StepUpError(
                f"The forwarded arguments must not exceed 128 KiB as JSON, got {size} bytes. "
                "Pass `args_file` to use a file instead."
            )
        command = f"{shlex.quote(executable)} {function} {shlex.quote(json_str)}"
        step_inp = [executable, *su_inp_paths]
    else:
        # The step reads args_file relative to its workdir,
        # whereas the planner writes it relative to its own working directory.
        _dumpns((su_workdir / su_args_file).normpath(), forwarded, "args_file")
        command = f"{shlex.quote(executable)} {function} --inp={shlex.quote(su_args_file)}"
        step_inp = [executable, *su_inp_paths, su_args_file]

    # Map optional/planning flags to Need enum.
    if optional:
        need = Need.OPTIONAL
    elif planning:
        need = Need.PLAN
    else:
        need = Need.DEFAULT

    # Register and return the step.
    return step(
        command,
        inp=step_inp,
        out=su_out_paths,
        vol=vol,
        env=env,
        recheck=recheck,
        workdir=su_workdir,
        need=need,
        resources=resources,
        duration=duration,
    )


class _CaseSensitiveTemplate(string.Template):
    """A case-sensitive `Template` class suitable for StepUp paths.

    - Accepts named wildcards `${*foo}`.
    - Accepts upper- and lowercase variables.
    """

    flags = re.NOFLAG
    idpattern = r"(?a:[*]?[_a-zA-Z][_a-zA-Z0-9]*)"


@attrs.define
class EnvSubstitutor:
    """Substitute environment variables in paths, recording the variables used.

    Calling an instance substitutes and normalizes a path,
    keeping its leading `./` and trailing `/`.
    Instances are created by [`subs_env_vars()`][stepup.core.api.subs_env_vars],
    which amends the recorded variables when its context closes.
    """

    used_env: set[str] = attrs.field(factory=set)
    """The names of the environment variables substituted so far."""

    def _substitute(self, path: StrPath, workdir: StrPath) -> Path:
        """Substitute the environment variables in a path, without normalizing it."""
        template = _CaseSensitiveTemplate(coerce_str(path))
        if not template.is_valid():
            raise EnvVarError("The path contains invalid shell variable identifiers.")
        mapping = {}
        for name in template.get_identifiers():
            if name.startswith("*"):
                mapping[name] = f"${{{name}}}"
            elif name in _COMPUTED_ENV_VARS:
                mapping[name] = str(_COMPUTED_ENV_VARS[name](workdir))
            else:
                value = os.getenv(name)
                if value is None:
                    raise EnvVarError(f"Undefined shell variable: {name}")
                mapping[name] = value
                self.used_env.add(name)
        return Path(path if len(mapping) == 0 else template.substitute(mapping))

    def __call__(self, path: StrPath | None, workdir: StrPath = ".") -> Path | None:
        """Substitute the environment variables in a path and normalize the result.

        The leading `./` and trailing `/` of the substituted path are restored
        after the normalization, because a trailing slash marks a directory in StepUp.
        They are taken from the substituted path,
        so an affix introduced by an environment variable is preserved too,
        e.g. `${DATA_DIR}` holding `data/`.

        Parameters
        ----------
        path
            The path to substitute, or `None`.
        workdir
            The directory to which `path` is relative,
            itself relative to the current working directory.
            `${HERE}` and `${ROOT}` are computed for this directory,
            with [`get_here()`][stepup.core.path.get_here]
            and [`get_root()`][stepup.core.path.get_root].

        Returns
        -------
        su_path
            The substituted and normalized path with its affixes,
            or `None` when `path` is `None`.

        Raises
        ------
        EnvVarError
            When the path contains invalid shell variable identifiers,
            or references an environment variable that is not defined.
        """
        if path is None:
            return None
        return _keep_affixes(self._substitute(path, workdir), Path.normpath)


@contextlib.contextmanager
def subs_env_vars() -> Generator[EnvSubstitutor]:
    """Substitute environment variables in paths and record which variables are used.

    The context manager yields an [`EnvSubstitutor`][stepup.core.api.EnvSubstitutor],
    which takes a path or string with variables and returns the substituted form.
    All used variables are recorded and sent to the director with `amend(env=...)`.
    For example:

    ```python
    with subs_env_vars() as subs_env:
        su_path_inp = subs_env(path_inp)
        su_path_out = subs_env(path_out)
    ```

    This is intended for authors of StepUp extensions,
    who need it in custom API functions that accept paths with environment variables.

    Raises
    ------
    EnvVarError
        When a path contains invalid shell variable identifiers,
        or references an environment variable that is not defined.
    """
    subs_env = EnvSubstitutor()
    yield subs_env
    if len(subs_env.used_env) > 0:
        amend(env=subs_env.used_env)


@attrs.define(eq=False)
class AmendTracker:
    """The dependencies amended in a [`track_amend()`][stepup.core.api.track_amend] block.

    Relative paths in `inp`, `out` and `vol` are relative to `workdir`,
    also when the process changes its working directory inside or after the block.
    The sets `inp`, `env`, `out` and `vol` may be modified in place,
    e.g. to add a dependency that need not be amended,
    and relative paths added to them must be relative to `workdir` as well.

    Two trackers are equal only when they are the same object.
    Use `get_info()` to compare their contents.
    """

    inp: set[Path] = attrs.field(factory=set)
    """Input paths."""

    env: set[str] = attrs.field(factory=set)
    """Names of environment variables."""

    out: set[Path] = attrs.field(factory=set)
    """Output paths."""

    vol: set[Path] = attrs.field(factory=set)
    """Volatile output paths."""

    _abs_workdir: Path | None = attrs.field(
        default=None, converter=attrs.converters.optional(coerce_path)
    )
    """The working directory at the start of the block, anchored with `anchor_path()`.

    `None` stands for the physical `STEPUP_ROOT`, which is only resolved when needed.
    """

    def _get_abs_workdir(self) -> Path:
        return _get_tr_anchor() if self._abs_workdir is None else self._abs_workdir

    @property
    def workdir(self) -> Path:
        """The working directory at the start of the block, relative to the current directory."""
        return self._get_abs_workdir().relpath(anchor_path("."))

    def get_info(self) -> StepInfo:
        """Return the recorded dependencies as a step info without a command.

        Returns
        -------
        step_info
            A `StepInfo` with `command` set to `None`, sorted fields and normalized paths,
            and the same `workdir` as the tracker.
        """
        return StepInfo(
            None,
            [coerce_path(p).normpath() for p in self.inp],
            self.env,
            [coerce_path(p).normpath() for p in self.out],
            [coerce_path(p).normpath() for p in self.vol],
            self._get_abs_workdir(),
        )

    def _record(
        self,
        tr_inp_paths: Iterable[Path],
        env_deps: Iterable[str],
        tr_out_paths: Iterable[Path],
        tr_vol_paths: Iterable[Path],
    ) -> None:
        """Add amended dependencies, whose relative paths are relative to `STEPUP_ROOT`."""
        info = _make_tr_info(None, tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths)
        info = info.rebase(self.workdir)
        self.inp.update(info.inp)
        self.env.update(info.env)
        self.out.update(info.out)
        self.vol.update(info.vol)


# The dependencies that this process has amended so far, relative to `STEPUP_ROOT`.
# `amend()` sends only what is not in here yet.
_AMEND_HISTORY = AmendTracker()

# The trackers of the open `track_amend()` blocks, innermost last.
_AMEND_TRACKERS: list[AmendTracker] = []


@contextlib.contextmanager
def track_amend() -> Generator[AmendTracker]:
    """Record the dependencies amended by the code in a `with` block.

    The context manager yields an [`AmendTracker`][stepup.core.api.AmendTracker],
    which records the arguments of every successful [`amend()`][stepup.core.api.amend] call
    made in the current process while the block is open,
    including the calls made by other API functions.
    For example:

    ```python
    with track_amend() as tracker:
        run_user_code()
    dump_step_info("deps.json", tracker.get_info())
    ```

    Every call is recorded with its complete arguments,
    also the parts that were amended before the block or declared when the step was defined.
    A call that raises an exception records nothing.
    Blocks may be nested, in which case every open tracker records the call.
    Calls to `amend()` in other processes, e.g. in a subprocess, are not recorded.

    Returns
    -------
    tracker
        The tracker, whose `get_info()` may be called inside or after the block.
        Its relative paths are relative to the working directory at the start of the block.
    """
    tracker = AmendTracker(abs_workdir=anchor_path("."))
    _AMEND_TRACKERS.append(tracker)
    try:
        yield tracker
    finally:
        _AMEND_TRACKERS.remove(tracker)


def get_amended_info() -> StepInfo:
    """Get the dependencies amended by the current process.

    The scope of this function is the current process,
    whereas [`get_info()`][stepup.core.api.get_info] returns the dependencies
    declared when the current step was defined.
    When a step amends dependencies only in its own process,
    its declared and amended dependencies are therefore:

    ```python
    info = get_info().merge(get_amended_info())
    ```

    Returns
    -------
    step_info
        A `StepInfo` without a command, holding the dependencies of all successful
        [`amend()`][stepup.core.api.amend] calls made so far in the current process,
        including the calls made by other API functions.
        A dependency that was amended several times appears once.
        `workdir` is the current directory, i.e. `.`, and relative paths are relative to it.
        The result is correct regardless of earlier changes of the working directory.

    Notes
    -----
    Calls to `amend()` in other processes, such as subprocesses of the step, are not included.
    Such a process can call `get_amended_info()` itself and report the result,
    which can then be combined with the others using
    [`StepInfo.merge()`][stepup.core.stepinfo.StepInfo.merge].
    """
    return _AMEND_HISTORY.get_info().rebase(".")


class _HoldState:
    """How many `hold()` blocks the current process is nested inside of.

    Incremented and decremented by `hold()`.
    `amend()` only checks `holding > 0`, so re-entrant nesting is transparent to it.
    """

    holding = 0


_HOLD_STATE = _HoldState()


def amend(
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
) -> None:
    """Declare dynamic inputs, outputs, and environment dependencies from within a running step.

    Parameters
    ----------
    inp
        Files required by the step.
        Relative paths are relative to the current working directory.
        Directory inputs are not supported.
    env
        Environment variables to which the step is sensitive.
        If they change, or when they are (un)defined, the step digest will change,
        such that the step cannot be skipped.
    recheck
        When `True`, the step runs at every start of StepUp and at every recheck,
        except with `offline`.
        See [`step()`][stepup.core.api.step] for more information.
        This allows a step to ask for a recheck from the inside,
        after it has found out that it looks at something that StepUp does not see.
    out
        Files created by the step.
        Relative paths are relative to the current working directory.
        Directory outputs are not supported.
    vol
        Volatile files created by the step.
        Relative paths are relative to the current working directory.
        Directory outputs are not supported.

    Raises
    ------
    PathError
        When `inp`, `out` or `vol` contain a directory.
    InputNotFoundError
        When dynamic inputs are not yet available.
        Let this exception propagate; do not catch it.
        The director defers the step until the missing inputs become available.
        This call blocks until any dynamic input matching an unconfirmed file is hashed,
        so it may take a while for large files.
    AmendWhileHoldingError
        When `inp` is non-empty and this is called anywhere in the calling step's execution
        while a `with hold():` block of that same step is still open.
        This holds even for an input that would have resolved instantly and harmlessly:
        the check does not look at whether the input is actually available,
        only at whether the calling step is holding.
        `env`, `recheck`, `out`, and `vol` are never involved in this check:
        unlike `inp`, none of them can depend on a held-back step's output,
        so an `env`/`recheck`/`out`/`vol`-only amend can never deadlock and is always allowed,
        even while holding.
        Move the code that calls `amend(inp=...)` before entering the `with hold():` block instead.

    Notes
    -----
    Environment variables in `inp`, `out`, and `vol` are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.

    Calling `amend(inp=...)` before reading additional input files is recommended, but not required:
    it is also safe to call `amend()` afterward.
    A file that is missing, or that was built too recently to be trusted
    (e.g. still being written by its producer step while it was read),
    causes the step to be deferred rather than to fail outright.
    Calling `amend()` early remains preferable where practical,
    since it avoids the wasted work of a deferred step.

    For additional output files, `amend(out=...)` or `amend(vol=...)` is required before writing.
    These will raise an exception
    if dynamic outputs collide with files declared elsewhere in the workflow,
    preventing accidental overwrites of other steps' files.

    Repeated calls are safe: dynamic dependencies known from prior calls are silently skipped,
    and so is information that the step's plan already declared for it.
    Each argument is matched against its own kind only:
    amending an `out` path that the step declared as `vol`, or vice versa, is still a collision.
    A successful call is recorded by every open [`track_amend()`][stepup.core.api.track_amend]
    block with its complete arguments, including the parts that were skipped.
    """
    # Pre-process the arguments for the Director process.
    inp_paths = coerce_paths(inp)
    env_deps = set(as_list(env))
    if recheck:
        env_deps.add("STEPUP_STARTUP_I")
    out_paths = coerce_paths(out)
    vol_paths = coerce_paths(vol)
    if all(len(collection) == 0 for collection in [inp_paths, env_deps, out_paths, vol_paths]):
        # Nothing is actually being amended:
        # e.g. `launch/`/`render_jinja.py` call `amend(inp=get_local_import_paths())`
        # unconditionally after a Python step runs, and that list can be empty.
        # Such a no-op call must not trip the hold() guard below,
        # or an unrelated held step could fail through no fault of its own code.
        return
    if _HOLD_STATE.holding > 0 and len(inp_paths) > 0:
        # Only `inp` can deadlock a hold():
        # the director can only defer an amend() over unavailable/unfresh *inputs*
        # (see `Workflow.amend_step`),
        # and the input's producer could be a step held back by this same `hold()` block.
        # `env`, `out`, and `vol` are never checked against another step's output,
        # so they can never trigger that deferral and are safe to amend while holding,
        # e.g. internal callers such as `getenv()` (env-only) and `dumpns()` (out-only).
        raise AmendWhileHoldingError(
            "amend() cannot be called with `inp` while this step has an open hold() block. "
            "Call the amend-triggering code before entering the `with hold():` block."
        )
    with subs_env_vars() as subs_env:
        su_inp_paths = {subs_env(inp_path) for inp_path in inp_paths}
        su_out_paths = {subs_env(out_path) for out_path in out_paths}
        su_vol_paths = {subs_env(vol_path) for vol_path in vol_paths}
    # The checks use the substituted paths, not the translated ones below,
    # because they look at the file system relative to the current working directory.
    _check_no_directories(su_inp_paths, "inp")
    _check_no_directories(su_out_paths, "out")
    _check_no_directories(su_vol_paths, "vol")
    tr_inp_paths = {translate(inp_path) for inp_path in su_inp_paths}
    tr_out_paths = {translate(out_path) for out_path in su_out_paths}
    tr_vol_paths = {translate(vol_path) for vol_path in su_vol_paths}

    # Send only what this process has not amended before.
    new_inp_paths = tr_inp_paths - _AMEND_HISTORY.inp
    new_env_deps = env_deps - _AMEND_HISTORY.env
    new_out_paths = tr_out_paths - _AMEND_HISTORY.out
    new_vol_paths = tr_vol_paths - _AMEND_HISTORY.vol
    if any(len(c) > 0 for c in (new_inp_paths, new_env_deps, new_out_paths, new_vol_paths)):
        # This call may block while the director hashes any dynamic input
        # that still matches an unconfirmed static file,
        # which can exceed `STEPUP_SYNC_RPC_TIMEOUT` for a large file,
        # hence the disabled socket timeout.
        carry_on = get_rpc_client().call.amend_step(
            get_job_i(),
            new_inp_paths,
            sorted(new_env_deps),
            new_out_paths,
            new_vol_paths,
            _rpc_timeout=NO_RPC_TIMEOUT,
        )
        if carry_on is False:
            raise InputNotFoundError("Dynamic inputs are not available yet.")
        # Double-check that all inputs are indeed present.
        # Only the existence check matters here: the directories were already rejected above.
        _check_inp_paths(su_inp_paths, "inp")

    # The trackers get the complete arguments, also what was amended before.
    for tracker in (_AMEND_HISTORY, *_AMEND_TRACKERS):
        tracker._record(tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths)


@contextlib.contextmanager
def hold() -> Generator[None]:
    """Hold back steps declared within this block and schedule them after the block exits.

    Use this to wrap a batch of `run()`/`step()`/`plan()` calls (typically in a `plan.py`)
    so the whole batch becomes simultaneously eligible for dispatch once the block closes,
    instead of each step being dispatched as soon as it is declared.
    This lets the existing duration-based scheduling order the batch by cost,
    rather than by declaration order.

    `hold()` is re-entrant:
    nesting `with hold():` blocks
    (directly, or through a helper function called while already holding) is safe.
    Steps declared anywhere in the nested scopes stay held back
    until the **outermost** block exits, not the innermost one.

    No `amend(inp=...)` call may be made anywhere in the calling step's execution
    while any `hold()` block is open,
    not even one that would resolve instantly and harmlessly:
    it would risk a deadlock, since the step cannot release the hold without the dynamic input,
    and the input's producer cannot run until the hold is released.
    See `amend()`'s `AmendWhileHoldingError`.
    `amend(env=..., out=..., vol=...)` carries no such risk and remains allowed while holding,
    since none of those can depend on a held-back step's output.

    If the block raises, releasing the hold is still attempted,
    but a failure of that release call never replaces the original exception:
    it is logged instead,
    so the real cause of the failure is not masked by an unrelated RPC problem.
    `_HOLD_STATE.holding` is only decremented once `release()` is confirmed to have succeeded,
    so `amend()`'s guard correctly stays active if the release call could not be confirmed.
    """
    job_i = get_job_i()
    get_rpc_client().call.hold_dispatch(job_i)
    _HOLD_STATE.holding += 1
    try:
        yield
    finally:
        # Capture this before the nested try/except below:
        # once that except clause catches a release() failure,
        # sys.exc_info() would reflect that new exception
        # instead of one already propagating from `yield`.
        had_exception = sys.exc_info()[0] is not None
        try:
            get_rpc_client().call.release_dispatch(job_i)
        except Exception:
            if had_exception:
                logger.warning(
                    "release() failed while another exception was propagating from a "
                    "`with hold():` block; suppressing the release() failure to avoid "
                    "masking the original error.",
                    exc_info=True,
                )
            else:
                raise
        else:
            _HOLD_STATE.holding -= 1


def get_info() -> StepInfo:
    """Get the information of the current step.

    Returns
    -------
    step_info
        Holds relevant information of the current step, useful for defining follow-up steps.
        It is equal to the result of the [`step()`][stepup.core.api.step] call
        that defined the current step.
        Hence, the `inp`, `out` and `vol` paths are relative to `workdir`,
        also when the step has changed its current working directory.
        A relative `workdir` is relative to the current directory,
        so it is `.` in a step that did not change its working directory.
        It only holds the dependencies declared when the step was defined,
        not those amended later.
        Those amended by the current process are returned by
        [`get_amended_info()`][stepup.core.api.get_amended_info].

    Raises
    ------
    StepUpError
        When the current process is not a step, e.g. a script run by hand.
    """
    job_i = get_job_i()
    if job_i < 0:
        raise StepUpError("get_info() can only be called in a step of StepUp.")
    command, tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths, tr_workdir = (
        get_rpc_client().call.get_step_info(job_i)
    )
    tr_info = _make_tr_info(command, tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths)
    return _localize_step_info(tr_info, tr_workdir)


def _get_tr_anchor() -> Path:
    """Return the physical `STEPUP_ROOT`, to which the paths sent to the director are relative."""
    return anchor_path(".", get_stepup_root())


def _make_tr_info(
    command: str | None,
    tr_inp_paths: Iterable[Path],
    env_deps: Iterable[str],
    tr_out_paths: Iterable[Path],
    tr_vol_paths: Iterable[Path],
) -> StepInfo:
    """Hold paths in the form of the director in a step info anchored at the physical root."""
    return StepInfo(command, tr_inp_paths, env_deps, tr_out_paths, tr_vol_paths, _get_tr_anchor())


def _localize_step_info(tr_info: StepInfo, tr_workdir: Path) -> StepInfo:
    """Make the paths of a step info relative to the step's working directory.

    Parameters
    ----------
    tr_info
        Step information anchored at the physical `STEPUP_ROOT`,
        with paths in the form of the director.
    tr_workdir
        The working directory of the step, relative to `STEPUP_ROOT` unless absolute.

    Returns
    -------
    step_info
        A copy of `tr_info` with its paths relative to the working directory of the step,
        whose `workdir` is relative to the current directory unless absolute.
    """
    return tr_info.rebase(translate_back(tr_workdir))


def graph(prefix: StrPath) -> None:
    """Write the workflow graph files in text and dot formats.

    Parameters
    ----------
    prefix
        The common prefix of the files to write: `<prefix>.txt`, `<prefix>_provenance.dot`
        and `<prefix>_dependency.dot`.
        If relative, it is interpreted in the working directory of the director.
    """
    get_rpc_client().call.write_graph(coerce_path(prefix))


def shq(paths: StrPath | Iterable[StrPath]) -> str:
    """Shell-quote and join one or more paths for embedding in a command string.

    Parameters
    ----------
    paths
        A single path or an iterable of paths.

    Returns
    -------
    quoted
        The paths, shell-quoted and space-separated,
        ready to be embedded in a `command` passed to `step()`, `run()` or `plan()`.

    Notes
    -----
    The paths are written with `/` as their only separator, on every platform,
    also when they are given as a `pathlib.Path`, which has backslashes on Windows.
    Embed paths in a command with this function rather than with `str()` or an f-string,
    because the words of a command are split with the quoting rules of a POSIX shell,
    in which a backslash escapes the next character.

    Environment variables in `paths` are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.

    A subset of a path list can be quoted independently,
    e.g. `shq(inp[:3])` and `shq(inp[3:])` to spread `inp` over two different
    command-line options.
    """
    with subs_env_vars() as subs_env:
        su_paths = [subs_env(path) for path in coerce_paths(paths)]
    return shlex.join(su_paths)


#
# Composite functions, created with the functions above.
#


def run(
    command: CommandArg,
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
    workdir: StrPath = ".",
    shell: bool = False,
    optional: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Add a command to the build graph.

    Parameters
    ----------
    command
        The command to execute, optionally followed by arguments.
        The execution method is selected automatically at run time:

        - If `shell=True`: the command is passed to a POSIX shell, on every platform.
          Shell features like pipes and redirections are supported.
          The shell is `/bin/sh` on Linux and macOS,
          a shell that StepUp looks for on Windows
          (see [Installation](../installation.md#posix-shell-on-windows)),
          or the one that the environment variable `STEPUP_SHELL` names.
        - If `shell=False` and the command is exactly `cp -p SRC DST`:
          StepUp copies the file itself, as [`copy()`][stepup.core.api.copy] explains.
        - If `shell=False` and the first word ends in `.py`:
          the script is executed via a Python wrapper
          that auto-detects local imports.
          Shell features are not available in this mode.
        - If `shell=False` and the first word is a bare command name (no slashes)
          that matches a `console_scripts` entry point in the current Python environment:
          the entry point is called in-process via the forkserver when available,
          avoiding subprocess overhead.
          If the entry point belongs to a different Python environment,
          a warning is logged and the command falls back to direct subprocess execution.
        - Otherwise: the command is executed directly without a shell.
          This is faster and safer than the shell mode.

        When `shell=False`, the command may start with one or more `VAR=value` assignments,
        e.g. `OMP_NUM_THREADS=4 ./run.py`.
        These are stripped from the command
        and applied as step-specific environment variable overrides when the step runs
        (see `step()`'s `env_overrides`).
        With `shell=True`, assignments are left in the command for the shell to interpret.
        Putting the same variable in both the `VAR=value` prefix and `env` is invalid
        and only detected with `shell=False`.

        When the first word, after stripping any leading `VAR=value` assignments,
        contains a `/` and is not an absolute path (e.g. `./script.py`, `subdir/tool`),
        it is automatically added as an input dependency.
        Bare command names like `echo` or absolute paths like `/usr/bin/gcc` are not added.

        Python detection uses the `.py` file extension only,
        so it works even when the script does not yet exist (e.g. it is an output of another step).
        `shell=True` takes precedence and disables Python auto-detection.

        Use [`shq()`][stepup.core.api.shq] to embed `inp`, `out` or `vol` paths in the command,
        e.g. `run(f"./script.py {shq(inp)}", inp=inp)`.

        A callable may be given instead of the command text,
        to build the command from the step's own paths
        without first assigning those paths to a variable.
        It may declare any subset of the parameters `inp`, `out` and `vol`,
        which receive the corresponding path lists
        after environment variable substitution and normalization,
        and it must return the command,
        e.g. `run(lambda out: f"./gen.py {shq(out)}", out=["a.txt", "b.txt"])`.
        The callable is invoked once, while the step is being defined.
        The callable's `inp` holds only the paths passed to `run()`,
        not the local executable that is detected in the command and added as an input:
        that executable is derived from the command,
        which does not exist yet when the callable is called.
        This is also what one wants, since the executable already appears in the command itself.
        (The returned `step_info.inp` does include the executable.)
    inp, env, recheck, out, vol, workdir
        See [`step()`][stepup.core.api.step] for more information.
    shell
        When `True`, the command is passed to a POSIX shell, as explained under `command`.
    optional, resources, duration
        See [`step()`][stepup.core.api.step] for more information.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.
    """
    command, inp_paths, out_paths, vol_paths = _resolve_run_command(
        command, inp=inp, out=out, vol=vol, workdir=workdir
    )
    command, exe, env_overrides = _prepare_run_command(
        command, shell=shell, need_relative_exe=False
    )
    if exe is not None:
        inp_paths = [coerce_path(exe), *inp_paths]
    return step(
        command,
        inp=inp_paths,
        env=env,
        recheck=recheck,
        out=out_paths,
        vol=vol_paths,
        workdir=workdir,
        need=Need.OPTIONAL if optional else Need.DEFAULT,
        resources=resources,
        shell=shell,
        env_overrides=env_overrides,
        duration=duration,
    )


def plan(
    command: CommandArg,
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
    workdir: StrPath = ".",
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Run a planning script.

    The main difference with [`run()`][stepup.core.api.run]
    is that the step is flagged as a planner internally,
    which will give it higher priority than non-planner steps.
    This results in earlier knowledge of the workflow, which improves scheduling efficiency.

    Compared to the `run()` function, this function imposes `optional=False` and `shell=False`.

    Parameters
    ----------
    command
        The command to execute, optionally followed by arguments.
        The execution method is selected automatically at run time:

        - If the first word ends in `.py`:
          the script is executed via a Python wrapper
          that auto-detects local imports.
        - Otherwise the command is executed directly without a shell.
          This scenario is highly unlikely but supported just for completeness.

        Bare command names like `echo` or absolute paths like `/usr/bin/gcc` are not allowed.
        The command must always be a relative path to a local executable script.

        The command may start with one or more `VAR=value` assignments,
        e.g. `OMP_NUM_THREADS=4 ./plan.py`.
        These are stripped from the command
        and applied as step-specific environment variable overrides when the step runs
        (see `step()`'s `env_overrides`).
        Putting the same variable in both the `VAR=value` prefix and `env` is invalid
        and raises an error.

        Use [`shq()`][stepup.core.api.shq] to embed `inp`, `out` or `vol` paths in the command,
        e.g. `plan(f"./plan.py {shq(inp)}", inp=inp)`.

        A callable may be given instead of the command text,
        to build the command from the step's own paths
        without first assigning those paths to a variable.
        It may declare any subset of the parameters `inp`, `out` and `vol`,
        which receive the corresponding path lists
        after environment variable substitution and normalization,
        and it must return the command,
        e.g. `plan(lambda inp: f"./plan.py {shq(inp)}", inp=["config.toml"])`.
        The callable is invoked once, while the step is being defined.
        The callable's `inp` holds only the paths passed to `plan()`,
        not the local executable that is detected in the command and added as an input:
        that executable is derived from the command,
        which does not exist yet when the callable is called.
        This is also what one wants, since the executable already appears in the command itself.
        (The returned `step_info.inp` does include the executable.)
    inp, env, recheck, out, vol, workdir, resources, duration
        See [`step()`][stepup.core.api.step] for more information.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.
    """
    # Note that we do not use `run()` here because we need to set `need=Need.PLAN`.
    command, inp_paths, out_paths, vol_paths = _resolve_run_command(
        command, inp=inp, out=out, vol=vol, workdir=workdir
    )
    command, exe, env_overrides = _prepare_run_command(command, shell=False, need_relative_exe=True)
    inp_paths = [coerce_path(exe), *inp_paths]
    return step(
        command,
        inp=inp_paths,
        env=env,
        recheck=recheck,
        out=out_paths,
        vol=vol_paths,
        workdir=workdir,
        need=Need.PLAN,
        resources=resources,
        shell=False,
        env_overrides=env_overrides,
        duration=duration,
    )


def copy(
    src: StrPath,
    dst: StrPath,
    *,
    optional: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Add a step that copies a file.

    The step has the command `cp -p SRC DST`,
    which StepUp carries out itself instead of starting the program `cp`.
    This is faster, and it works on platforms without such a program.
    Like `cp -p`, the copy gets the contents, the permission bits and the timestamps of `src`,
    and also its owner and group when the user is allowed to set them.
    A step with exactly this command and without a shell is always treated this way,
    also when it was created with [`run()`][stepup.core.api.run]
    or [`step()`][stepup.core.api.step].

    Parameters
    ----------
    src
        The file to copy.
    dst
        Output destination: a directory with a trailing slash, or a file.
        When `dst` is a directory, the copy has the name of `src`.
        A `pathlib.Path` drops the trailing slash,
        so pass a directory as a `str` or a `path.Path`.
    optional, resources, duration
        See [`step()`][stepup.core.api.step] for more information.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.

    Raises
    ------
    PathError
        When the copy is `src` itself, e.g. when `dst` is the directory of `src`.

    Notes
    -----
    Environment variables in all path arguments are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.
    """
    with subs_env_vars() as subs_env:
        su_src = subs_env(src)
        su_dst = subs_env(dst)
    su_dst = make_path_out(su_src, su_dst, None, name="dst")
    return step(
        f"cp -p {shq(su_src)} {shq(su_dst)}",
        inp=su_src,
        out=su_dst,
        need=Need.OPTIONAL if optional else Need.DEFAULT,
        resources=resources,
        shell=False,
        duration=duration,
    )


def is_offline(*, do_amend: bool = False) -> bool:
    """Check whether StepUp runs in offline mode.

    This reads `STEPUP_BUILD_OFFLINE` from the environment of the step, which the director sets.
    An unset variable, or any value other than `1`, means online,
    so a console script also works when it is run by hand.
    [Working Offline](../advanced_topics/external_data.md#working-offline)
    explains when a step should declare the variable.

    Parameters
    ----------
    do_amend
        When `True`, amend the current step with a dependency on `STEPUP_BUILD_OFFLINE`,
        so that it runs again when StepUp goes offline or back online.
        Pass it only when the successful output of the step depends on the mode,
        e.g. when the step writes a placeholder offline.
        A step that runs at every start, e.g. with `recheck=True`,
        cannot declare this dependency.

    Returns
    -------
    offline
        `True` when StepUp runs in offline mode.

    Raises
    ------
    GraphError
        When `do_amend` is `True` in a step that runs at every start.
    """
    if do_amend:
        amend(env="STEPUP_BUILD_OFFLINE")
    return os.environ.get("STEPUP_BUILD_OFFLINE") == "1"


def getenv(
    name: str,
    default: StrPath | None = None,
    *,
    path: bool = False,
    back: bool = False,
    multi: bool = False,
) -> str | Path | list[Path]:
    """Get an environment variable and amend the current step with the variable name.

    Parameters
    ----------
    name
        The name of the environment variable, which is retrieved with `os.getenv`.
        The values of `HERE` and `ROOT` are computed
        with [`get_here()`][stepup.core.path.get_here]
        and [`get_root()`][stepup.core.path.get_root] instead.
    default
        The value to return when the environment variable is unset.
    path
        When `True`, the variable taken from the environment is assumed to be a path.
        A `Path` instance will be returned.
        Shell variables are substituted (once) in such paths.
    back
        When `True`, the path is translated back to the current working directory.
        If the path is relative, it is assumed to be relative to StepUp's working directory.
        It will be translated to become relative to the current working directory.
        This implies `path=True`.
    multi
        When `True`, the variable is a list of paths.
        The paths are split on `os.pathsep`, which is `:` on POSIX systems and `;` on Windows,
        and returned as a list of `Path` instances.
        This implies `path=True`.

    Returns
    -------
    value
        The value of the environment variable.
        When `path` is `True`, this is a `Path` instance.
        When `back` is `True`, this is a translated `Path` instance.
        When `multi` is `True`, this is a list of `Path` instances.
        Otherwise, the result is a string.
        All path variables are normalized.

    Raises
    ------
    EnvVarError
        When `path` or `back` is `True` (without `multi`),
        the environment variable is unset and no `default` is given.
        With `multi`, an unset variable without `default` yields an empty list instead.
    """
    path = path or back or multi
    if default is not None:
        default = coerce_str(default)
    compute = _COMPUTED_ENV_VARS.get(name)
    value = os.getenv(name, default) if compute is None else str(compute())
    # Do not amend environment variables set for the step by the executor.
    # See `stepup.core.director.executor.Executor._run_command`.
    if name not in RESERVED_ENV_VARS:
        amend(env=name)

    if multi:
        if value is None:
            return []
        su_items = []
        with subs_env_vars() as subs_env:
            for item in value.split(os.pathsep):
                item = item.strip()
                if len(item) > 0:
                    su_items.append(_translate_back_env_path(subs_env, item, back))
        return su_items
    if path:
        if value is None:
            raise EnvVarError(f"Undefined shell variable: {name}. Cannot create path.")
        with subs_env_vars() as subs_env:
            return _translate_back_env_path(subs_env, value, back)
    return value


def script(
    executable: StrPath,
    *,
    inp: StrPath | Iterable[StrPath] = (),
    env: str | Iterable[str] = (),
    recheck: bool = False,
    out: StrPath | Iterable[StrPath] = (),
    vol: StrPath | Iterable[StrPath] = (),
    workdir: StrPath = ".",
    step_info: StrPath | None = None,
    optional: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Run the executable with `plan` as its first argument, in the given working directory.

    !!! warning

        The script interface is deprecated in favor of the
        [Call](../getting_started/call.md) interface.
        See [the migration guide][sc] for a step-by-step walkthrough.

        [sc]: ../migration/from_3x_to_4x.md#optional-migration-from-script-to-call

    Parameters
    ----------
    executable
        The path of a local executable that will be called with the argument `plan`.
        The file must be executable.
        The path of the script is assumed to be relative to `workdir`.
    inp, env, recheck, out, vol, workdir
        See [`step()`][stepup.core.api.step] for more information.
    step_info
        When given, the steps generated in the plan part of the executable
        are written to this `step_info` file.
        (See [stepup.core.stepinfo][] module for the file format.)
        This filename is relative to the work directory.
    optional, resources, duration
        See [`step()`][stepup.core.api.step] for more information.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.

    Raises
    ------
    PathError
        When `step_info` does not have the extension `.json`.

    Notes
    -----
    - The arguments `inp`, `env`, `recheck`, `out` and `vol` are rarely needed for script steps.
      They only apply to the plan stage of the script, not the run stage.
    - The `inp` argument may be useful when the planning is configured by some input files.
    - The `optional` argument never applies to the plan stage,
      and is passed on to the run stage.
    """
    # Normalize the executable, keeping the affixes that mark it as a local executable.
    executable = _keep_affixes(executable, Path.normpath)

    # Start building the command and the step inputs.
    parts = [format_local_executable(executable), "plan"]
    out = coerce_paths(out)
    if step_info is not None:
        step_info = coerce_path(step_info)
        check_extension(step_info, ".json", "step_info")
        # Not `shq()`, which would substitute variables relative to the current directory,
        # whereas `step_info` is relative to `workdir`.
        parts.append(f"--step-info={shlex.quote(step_info)}")
        out.append(step_info)
    if optional:
        parts.append("--optional")
    inp = coerce_paths(inp)
    inp.append(executable)
    # Note that we do not use `run()` here because we need to set `need=Need.PLAN`.
    return step(
        " ".join(parts),
        inp=inp,
        env=env,
        recheck=recheck,
        out=out,
        vol=vol,
        workdir=workdir,
        need=Need.PLAN,
        resources=resources,
        duration=duration,
    )


def loadns(
    *paths_variables: StrPath, dir_out: StrPath | None = None, do_amend: bool = True
) -> SimpleNamespace:
    """Load variables from Python, JSON, TOML or YAML files and put them in a namespace.

    Parameters
    ----------
    paths_variables
        Paths of Python, JSON, TOML or YAML files containing variable definitions.
        They are loaded in the given order,
        so later variable definitions may override earlier ones.
        Environment variables in path names are substituted.
    dir_out
        The directory that `Path` variables are made relative to.
        If not given, the current working directory is used.
        This is only relevant for variables loaded from Python files.
        Such a file is executed with its parent directory as working directory,
        so a relative `Path` in it is interpreted relative to that parent directory.
    do_amend
        When `True`, the current step is amended with the files as input dependencies
        before they are read,
        so that the step is deferred until the files built by other steps are available.

    Returns
    -------
    variables
        A `SimpleNamespace` instance with the variables, which can be accessed as attributes.

    Raises
    ------
    PathError
        When a file in `paths_variables` does not have a `.json`, `.toml`, `.yaml`,
        `.yml` or `.py` extension.
        No file is amended or read in that case.
    """
    # Process arguments
    dir_out = Path.cwd() if dir_out is None else coerce_path(dir_out)
    with subs_env_vars() as subs_env:
        su_paths_variables = [subs_env(path_var) for path_var in paths_variables]
    extensions = [
        check_extension(path_var, LOADNS_EXTENSIONS, "paths_variables")
        for path_var in su_paths_variables
    ]
    # A file that another step still has to build raises InputNotFoundError here,
    # which defers the step instead of failing it on a missing file below.
    if do_amend:
        amend(inp=su_paths_variables)

    # Build a dictionary of variables
    variables = {}
    for path_var, extension in zip(su_paths_variables, extensions, strict=True):
        if extension == ".json":
            with open(path_var, encoding="utf-8") as fh:
                variables.update(json.load(fh))
        elif extension == ".toml":
            with open(path_var, "rb") as fh:
                variables.update(tomllib.load(fh))
        elif extension in (".yaml", ".yml"):
            with open(path_var, encoding="utf-8") as fh:
                variables.update(_import_yaml().safe_load(fh))
        else:
            dir_py = path_var.parent.normpath()
            fn_py = path_var.name
            with contextlib.chdir(dir_py):
                sys.path.insert(0, str(dir_py))
                try:
                    current = run_path(fn_py, run_name="<variables>")
                finally:
                    sys.path.remove(dir_py)
            for name, value in current.items():
                if name.startswith("_"):
                    continue
                if is_path_type(type(value)):
                    value = (dir_py / value).relpath(dir_out)
                variables[name] = value

    # Return as a namespace
    return SimpleNamespace(**variables)


def dumpns(path: StrPath, data: dict[str, Any] | SimpleNamespace, *, do_amend: bool = True) -> None:
    """Write variables to a JSON or YAML file.

    Parameters
    ----------
    path
        Destination file path. The format is inferred from the extension:
        `.json` for JSON, `.yaml` or `.yml` for YAML.
        Environment variables in the path are substituted.
    data
        A `dict` or `SimpleNamespace` of variables to write.
        `cattrs`-supported types (attrs classes, dataclasses) are unstructured automatically.
    do_amend
        When `True`, the step is amended with the output file before writing.

    Raises
    ------
    PathError
        When the file extension is not `.json`, `.yaml` or `.yml`.
        The step is not amended in that case.
    """
    with subs_env_vars() as subs_env:
        su_path = subs_env(path)
    _dumpns(su_path, data, "path", do_amend=do_amend)


def _dumpns(
    su_path: Path, data: dict[str, Any] | SimpleNamespace, name: str, *, do_amend: bool = True
) -> None:
    """Write variables to a JSON or YAML file whose path is already substituted.

    See [`dumpns()`][stepup.core.api.dumpns] for the parameters and exceptions.
    The argument `name` is the name of the argument that holds the path, used in the error message.
    """
    extension = check_extension(su_path, (".json", ".yaml", ".yml"), name)
    if do_amend:
        amend(out=su_path)
    if isinstance(data, SimpleNamespace):
        data = vars(data)
    if extension == ".json":
        unstructured = json_converter.unstructure(data)
        with open(su_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(unstructured, fh, indent=2)
            fh.write("\n")
    else:
        unstructured = get_yaml_converter().unstructure(data)
        with open(su_path, "w", encoding="utf-8", newline="\n") as fh:
            _import_yaml().dump(unstructured, fh)


def _import_yaml() -> ModuleType:
    """Import PyYAML on first use, for the reason given in `get_yaml_converter()`."""
    import yaml  # noqa: PLC0415

    return yaml


def render_jinja(
    *args: StrPath | dict[str, Any],
    mode: str = DEFAULT_RENDER_JINJA_MODE,
    optional: bool = False,
    resources: dict[str, int] | str | None = None,
    duration: float | None = None,
) -> StepInfo:
    """Render a template with Jinja2.

    Parameters
    ----------
    args
        The first argument is the path to the template file.
        The arguments between the template and the destination are optional,
        and each of them can be one of two types:

        - Paths to Python, JSON, TOML or YAML files with variable definitions.
          Variables defined in later files take precedence.
        - A dictionary with additional variables.
          These will be JSON-serialized and passed on the command-line to the Jinja renderer.
          Variables in dictionaries take precedence over variables from files.
          When multiple dictionaries are given, later ones take precedence.

        The very last argument is the output destination:
        a directory with a trailing slash, or a file.
        When it is a directory, the output has the name of the template.
    mode
        The style of the Jinja delimiters:

        - The default (`"auto"`) selects `"latex"` when the output file has the extension `.tex`,
          and `"plain"` otherwise.
        - The `"plain"` style uses the default Jinja delimiters with curly brackets: `{{ }}` etc.
        - The `"latex"` style replaces curly brackets by angle brackets: `<< >>` etc.
    optional, resources, duration
        See [`step()`][stepup.core.api.step] for more information.

    Returns
    -------
    step_info
        Holds relevant information of the step, useful for defining follow-up steps.

    Raises
    ------
    PathError
        When a file with variables does not have a `.json`, `.toml`, `.yaml`,
        `.yml` or `.py` extension,
        or when the output is the template or one of the files with variables.
    StepUpError
        When the first argument is not a path to a template,
        when the last argument is not a path to a destination,
        when any of the variable arguments is neither a path nor a dictionary,
        when a key of a dictionary is not a string,
        when a value of a dictionary cannot be serialized to JSON,
        or when `mode` is not one of `"auto"`, `"plain"` or `"latex"`.
    TypeError
        When fewer than two positional arguments are given.

    Notes
    -----
    Environment variables in the paths of the template, the variable files and the destination
    are substituted immediately,
    and the variables referenced are added to the calling step's `env_deps` list with `amend()`.
    These substitutions are based on the state of `os.environ` in the calling script,
    at the time this function is called, not when the step is executed.
    """
    # Parse the positional arguments
    if len(args) < 2:
        raise TypeError(
            "At least two positional arguments must be given: the template and the destination."
        )
    path_template = args[0]
    if not isinstance(path_template, (str, os.PathLike)):
        raise StepUpError(f"`template` must be a path, got {path_template!r}.")
    dest = args[-1]
    if not isinstance(dest, (str, os.PathLike)):
        raise StepUpError(f"`dest` must be a path, got {dest!r}.")
    variables = {}
    paths_variables = []
    for arg in args[1:-1]:
        if isinstance(arg, dict):
            for key in arg:
                if not isinstance(key, str):
                    raise StepUpError(f"The keys of `variables` must be strings, got {key!r}.")
            variables.update(arg)
        elif isinstance(arg, (str, os.PathLike)):
            paths_variables.append(arg)
        else:
            raise StepUpError(f"`variables` must be paths or dictionaries, got {arg!r}.")

    # Parse other arguments.
    if mode not in RENDER_JINJA_MODES:
        modes = ", ".join(repr(known) for known in RENDER_JINJA_MODES)
        raise StepUpError(f"`mode` must be one of {modes}, got {mode!r}.")
    with subs_env_vars() as subs_env:
        su_path_template = subs_env(path_template)
        su_paths_variables = [subs_env(path) for path in paths_variables]
        su_dest = subs_env(dest)
    for su_path_variables in su_paths_variables:
        check_extension(su_path_variables, LOADNS_EXTENSIONS, "variables")
    path_out = make_path_out(su_path_template, su_dest, None)
    check_dest_not_input(su_paths_variables, path_out)
    paths_inp = [su_path_template, *su_paths_variables]

    # Create the command
    parts = ["sc-render-jinja", shq(paths_inp), shq(path_out)]
    if mode != DEFAULT_RENDER_JINJA_MODE:
        parts.append(f"--mode={mode}")
    if len(variables) > 0:
        for value in variables.values():
            try:
                json.dumps(value)
            except (TypeError, ValueError) as exc:
                raise StepUpError(
                    f"The values of `variables` must be serializable to JSON, got {value!r}."
                ) from exc
        variables_json = json.dumps(variables)
        parts.append(f"--json={shlex.quote(variables_json)}")
    return step(
        " ".join(parts),
        inp=paths_inp,
        out=path_out,
        need=Need.OPTIONAL if optional else Need.DEFAULT,
        resources=resources,
        duration=duration,
    )


#
# Internal stuff
#


def _check_inp_paths(inp_paths: Iterable[Path], name: str) -> tuple[list[Path], list[Path]]:
    """Check that the input paths exist, splitting files from directories.

    A directory is reported as such, never rejected.
    Rejecting one is the job of `_check_no_directories()`,
    which describes it in terms of where it was given
    instead of merely as a path that is not a file.

    Parameters
    ----------
    inp_paths
        The input paths to check, relative to the current working directory.
    name
        The name of the argument that holds `inp_paths`, used in the error message.

    Returns
    -------
    file_paths, dir_paths
        The given paths, split by what they are on disk.

    Raises
    ------
    PathError
        When an input path does not exist.
    """
    file_paths = []
    dir_paths = []
    for inp_path in inp_paths:
        if not inp_path.exists():
            raise PathError(f"`{name}` must refer to existing paths, got {inp_path}.")
        (dir_paths if inp_path.is_dir() else file_paths).append(inp_path)
    return file_paths, dir_paths


def _iter_static_args(
    args: Iterable[StrPath | Iterable[StrPath] | NamedGlob],
) -> Iterator[StrPath | NamedGlob]:
    """Flatten one level of nesting in `static()`'s arguments, keeping `NamedGlob`s whole.

    `coerce_paths2` cannot be used here:
    iterating a `NamedGlob` yields `NamedGlobMatch` objects (not `os.PathLike`)
    when the pattern has named wildcards,
    so the flattening has to know about the type.
    """
    for arg in args:
        if isinstance(arg, (str, os.PathLike, NamedGlob)):
            yield arg
        else:
            yield from arg


def _keep_affixes(path: StrPath, transform: Callable[[Path], Path]) -> Path:
    """Apply `transform` to `path`, restoring its leading `./` and trailing `/`.

    Both `Path.normpath()` and `translate()` normalize these affixes away,
    while a trailing separator is what distinguishes a directory path or pattern in StepUp.
    """
    prefix, suffix = get_affixes(path)
    return apply_affixes(transform(coerce_path(path)), prefix, suffix)


def _translate_back_env_path(subs_env: EnvSubstitutor, path: StrPath, back: bool) -> Path:
    """Substitute and normalize an environment variable path, optionally translating it back.

    The leading `./` and trailing `/` are preserved throughout,
    since a path read from the environment may rely on them.
    """
    su_path = subs_env(path)
    return _keep_affixes(su_path, translate_back) if back else su_path


def _is_glob_pattern(su_arg: Path) -> bool:
    """Return whether a `static()` argument is a glob pattern rather than a literal path.

    Raises
    ------
    PathError
        When the argument ends with a recursive `**` wildcard.
    """
    if not has_any_wildcards(su_arg):
        return False
    if has_trailing_recursive_wildcard(su_arg):
        raise PathError(
            f"`paths` must not end with a recursive ** wildcard, got {su_arg}. "
            "Declare the directory as a static tree instead, e.g. static('src/'), "
            "which covers everything below it. "
            "Use glob() when you need the list of matching files."
        )
    return True


def _check_no_directories(paths: Iterable[Path], name: str, workdir: StrPath = "."):
    """Check that the paths are not directories.

    A path is rejected both when it is spelled as a directory (trailing separator)
    and when it currently is one on disk.
    The latter catches e.g. `run("...", inp="some/dir")` at the call site in `plan.py`,
    instead of much later, when the director fails to hash it.

    Parameters
    ----------
    paths
        The paths to check.
    name
        The name of the argument that holds `paths`, used in the error message.
    workdir
        The working directory that relative `paths` are interpreted in,
        itself relative to the current working directory.

    Raises
    ------
    PathError
        If one of the paths is a directory.
    """
    workdir = coerce_path(workdir)
    for path in paths:
        if path.endswith("/") or (workdir / path).is_dir():
            raise PathError(f"`{name}` must not contain a directory, got {path}.")


# The parameter names a command callable may declare.
# Extending this tuple later is backward compatible,
# since a callable only receives the parameters it declares.
_COMMAND_PARAM_NAMES = ("inp", "out", "vol")


def _command_text(command: StrPath) -> str:
    """Return a command as a string, converting only a path object to StepUp's spelling.

    A string is a command line, in which a backslash belongs to the command,
    e.g. as an escape sequence of `printf` or in a regular expression.
    Only a path object, such as a `pathlib.Path` of a script,
    has backslashes that are separators on Windows.
    """
    if isinstance(command, str) and not is_path_type(type(command)):
        return str(command)
    return coerce_str(command)


def _resolve_command(
    command: CommandArg,
    su_inp_paths: list[Path],
    su_out_paths: list[Path],
    su_vol_paths: list[Path],
) -> str:
    """Return the command text, calling `command` first when it is a callable.

    Parameters
    ----------
    command
        The `command` argument as given by the user.
        A string is returned unmodified, and a path object in StepUp's spelling.
        A callable is called with the subset of `inp`, `out` and `vol` that it declares.
    su_inp_paths, su_out_paths, su_vol_paths
        The step's input, output and volatile output paths,
        after environment variable substitution and normalization.

    Returns
    -------
    command
        The command text.

    Raises
    ------
    StepUpError
        When the callable declares a parameter that is not one of `inp`, `out` or `vol`,
        or declares `*args`, `**kwargs` or a positional-only parameter.
    """
    if not callable(command):
        return _command_text(command)
    # Copies are passed to the callable, so that in-place modifications (e.g. `inp.sort()`)
    # cannot affect the paths sent to the director.
    available = {
        "inp": list(su_inp_paths),
        "out": list(su_out_paths),
        "vol": list(su_vol_paths),
    }
    parameters = inspect.signature(command).parameters
    kwargs = {}
    for name, parameter in parameters.items():
        if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
            raise StepUpError(
                "A command callable must declare its parameters by name, "
                f"got the {parameter.kind.description} parameter {name!r}."
            )
        if name not in available:
            raise StepUpError(
                "A command callable must only declare the parameters "
                f"{', '.join(_COMMAND_PARAM_NAMES)}, got {name!r}."
            )
        kwargs[name] = available[name]
    return _command_text(command(**kwargs))


def _resolve_run_command(
    command: CommandArg,
    *,
    inp: StrPath | Iterable[StrPath],
    out: StrPath | Iterable[StrPath],
    vol: StrPath | Iterable[StrPath],
    workdir: StrPath,
) -> tuple[str, list[Path], list[Path], list[Path]]:
    """Resolve a `run()`/`plan()` command before the local executable is detected.

    `run()` and `plan()` cannot leave the resolution of a callable command to `step()`:
    they need the command **text**
    to detect the local executable that is added as an implicit input,
    and that executable is the first word of the command text.
    See the documentation of `run()` for the consequences for the callable.

    Parameters
    ----------
    command
        The `command` argument as given by the user.
    inp, out, vol, workdir
        The `inp`, `out`, `vol` and `workdir` arguments as given by the user.

    Returns
    -------
    command
        The command text.
    inp_paths, out_paths, vol_paths
        The path arguments, coerced to lists of `Path` instances.
        These are returned, instead of being coerced again by the caller,
        so that a single-use iterable (e.g. a generator expression) is consumed only once.
    """
    inp_paths = coerce_paths(inp)
    out_paths = coerce_paths(out)
    vol_paths = coerce_paths(vol)
    if callable(command):
        # The environment variable substitution is repeated in `step()` (on the same paths),
        # which is idempotent.
        # The repeated `amend(env=...)` is filtered out by `_AMEND_HISTORY`.
        with subs_env_vars() as subs_env:
            su_workdir = subs_env(workdir)
            su_inp_paths = [subs_env(inp_path, su_workdir) for inp_path in inp_paths]
            su_out_paths = [subs_env(out_path, su_workdir) for out_path in out_paths]
            su_vol_paths = [subs_env(vol_path, su_workdir) for vol_path in vol_paths]
        command = _resolve_command(command, su_inp_paths, su_out_paths, su_vol_paths)
    else:
        command = _command_text(command)
    return command, inp_paths, out_paths, vol_paths


def _prepare_run_command(
    command: StrPath, *, shell: bool, need_relative_exe: bool
) -> tuple[str, str | None, dict[str, str] | None]:
    """Pre-process a `run()`/`plan()` command string.

    Extracts leading `VAR=value` assignments (unless `shell`)
    and detects a local relative executable as the first word following any such assignments.

    Parameters
    ----------
    command
        The raw command string.
    shell
        When `True`, leading `VAR=value` assignments are left in the command for the shell
        to interpret, and no overrides are extracted.
        They are still skipped over when looking for the executable,
        so their values are not mistaken for it.
    need_relative_exe
        When `True`, require the first word of the command to be a local relative executable
        (it contains a path separator and is not absolute), raising a `PathError` otherwise.
        When `False`, a missing relative executable is silently ignored.

    Returns
    -------
    command
        The command string with any leading assignments removed (when not `shell`).
    exe
        The local relative executable to add as an input, or `None`.
    env_overrides
        The extracted environment overrides, or `None`.

    Raises
    ------
    StepUpError
        When the command cannot be split into words with `shlex` (e.g. unbalanced quotes).
    PathError
        When `need_relative_exe` is `True` and the first word is not a local relative executable.
    """
    command = _command_text(command)
    env_overrides, remaining = extract_env_overrides(command)
    if shell:
        # Leading assignments are left in the command for the shell to interpret.
        # They are only stripped off here to find the real first word for exe detection.
        env_overrides = None
    else:
        command = remaining
    try:
        parts = shlex.split(remaining)
    except ValueError as exc:
        raise StepUpError(
            f"`command` must be valid POSIX shell syntax, got {command!r} ({exc})."
        ) from exc
    exe = None
    first = parts[0] if len(parts) > 0 else ""
    if "/" in first and not (first.startswith("/") or Path(first).isabs()):
        exe = first
    elif need_relative_exe:
        raise PathError(
            "`command` must be a relative path to a local executable, "
            f"containing at least one slash, e.g. './plan.py', got {command!r}."
        )
    return command, exe, env_overrides


def _is_step_under_director() -> bool:
    """Whether this process is a step launched by a director.

    This only inspects the environment and never connects to the director,
    which makes it usable at import time and before a fork.
    """
    socket = os.getenv("STEPUP_DIRECTOR_SOCKET")
    return socket is not None and socket != DIRECTOR_SOCKET_SENTINEL


def _make_rpc_client(path: str | None) -> BaseSyncRPCClient:
    """Create a synchronous RPC client, or a dummy client when no director socket is known."""
    stepup_director_socket = os.getenv("STEPUP_DIRECTOR_SOCKET", path)
    if stepup_director_socket == DIRECTOR_SOCKET_SENTINEL:
        raise RuntimeError("The RPC client is being used within the director process.")
    if stepup_director_socket is None:
        return DummySyncRPCClient()
    return SocketSyncRPCClient(
        stepup_director_socket, server_log_description=DIRECTOR_LOG_DESCRIPTION
    )


@functools.cache
def _get_cached_rpc_client() -> BaseSyncRPCClient:
    """Create the RPC client of the current process, once."""
    return _make_rpc_client(None)


def get_rpc_client(path: str | None = None) -> BaseSyncRPCClient:
    """Return a synchronous RPC client.

    Without arguments, the client of the current process is returned.
    It is created upon the first call and reused by every later one,
    in line with the assumption that one process talks to at most one director.
    Because of this, importing this module does not connect to the director,
    and a process that forks children must not call this before forking:
    the children would inherit the parent's connection instead of opening their own.

    Parameters
    ----------
    path
        The path of the director's RPC socket, for a caller that knows it up front.
        It is only used when the `STEPUP_DIRECTOR_SOCKET` environment variable is unset.
        Without either, the result is a `DummySyncRPCClient`,
        which has no director to send the calls to.

    Returns
    -------
    rpc_client
        The RPC client of the current process when `path` is `None`,
        a newly created one otherwise.

    Raises
    ------
    RuntimeError
        When called within the director process, which must not call itself over RPC.
    """
    if path is None:
        return _get_cached_rpc_client()
    return _make_rpc_client(path)


if _is_step_under_director():
    # Only when this module is imported by a step running under a director.
    # A `python plan.py` by hand keeps stock Python behavior.
    # The forkserver path does not need this, as it prints the traceback itself,
    # but installing the hook there too is harmless: the exception never reaches it.
    install_excepthook()


def get_job_i() -> int:
    """Get the current job id from the `STEPUP_JOB_I` environment variable.

    Returns
    -------
    job_i
        The job id, or -1 when the variable is unset outside of a step.

    Raises
    ------
    RuntimeError
        When the variable is unset within a step running under a director.
    """
    job_i = os.getenv("STEPUP_JOB_I")
    if job_i is None:
        if _is_step_under_director():
            raise RuntimeError("The STEPUP_JOB_I environment variable is not defined.")
        return -1
    return int(job_i)
