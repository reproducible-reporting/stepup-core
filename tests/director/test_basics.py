# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Test a few StepUp basic scenarios."""

import os
import re

import pytest

from stepup.core.enums import Need
from stepup.core.exceptions import RPCError
from stepup.core.path import Path
from stepup.core.rpc.client import SocketAsyncRPCClient


async def test_unknown_instruction(client: SocketAsyncRPCClient):
    with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("done")
    with pytest.raises(RPCError):
        await client("instruction_that_does_not_exist")


async def test_missing_argument(client: SocketAsyncRPCClient):
    with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("done")
    with pytest.raises(RPCError):
        await client("declare_static")


async def test_wrong_type(client: SocketAsyncRPCClient):
    with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("done")
    with pytest.raises(RPCError):
        await client("declare_static", 5)


FROM_SCRATCH_GRAPH = """\
root:
             product   file:plan.py
             product   step:./plan.py

file:plan.py
               state = CONFIRMED
             creator   root:
                sink   step:./plan.py

step:./plan.py
               state = SUCCEEDED
                need = PLAN
           using_env = STEPUP_PATH_FILTER [dynamic]
             creator   root:
              source   file:plan.py

"""


def _check_graph(path, expected):
    with open(path, encoding="utf-8") as fh:
        cur = fh.read()
        cur = re.sub(r" {10}(inp_|out_| {4})digest = ([ 0-9a-f]{71}|same)\n", "", cur)
        assert cur == expected


async def test_from_scratch(client: SocketAsyncRPCClient, path_tmp: Path):
    with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("done")
    await client("wait_for_idle")
    prefix_graph = path_tmp / "graph"
    await client("write_graph", prefix_graph)
    _check_graph(prefix_graph + ".txt", FROM_SCRATCH_GRAPH)


STATIC_GRAPH = """\
root:
             product   file:plan.py
             product   step:./plan.py

file:plan.py
               state = CONFIRMED
             creator   root:
                sink   step:./plan.py

step:./plan.py
               state = SUCCEEDED
                need = PLAN
           using_env = STEPUP_PATH_FILTER [dynamic]
             creator   root:
              source   file:plan.py
             product   file:foo

file:foo
               state = CONFIRMED
             creator   step:./plan.py

"""


def _get_job_i() -> int:
    """Read the job_i of the currently running boot step, written by `BUILD_UNTIL_DONE`."""
    with open("STARTED.txt", encoding="utf-8") as fh:
        return int(fh.read())


async def test_static(client: SocketAsyncRPCClient, path_tmp: Path):
    try:
        with open("foo", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("bar")
        result = await client("declare_static", _get_job_i(), [], ["foo"], [])
        assert result is None
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")
    prefix_graph = path_tmp / "graph"
    await client("write_graph", prefix_graph)
    _check_graph(prefix_graph + ".txt", STATIC_GRAPH)


COPY_GRAPH = """\
root:
             product   file:plan.py
             product   step:./plan.py

file:plan.py
               state = CONFIRMED
             creator   root:
                sink   step:./plan.py

step:./plan.py
               state = SUCCEEDED
                need = PLAN
           using_env = STEPUP_PATH_FILTER [dynamic]
             creator   root:
              source   file:plan.py
             product   file:original.txt
             product   step:cp -v original.txt copy.txt

step:cp -v original.txt copy.txt
               state = SUCCEEDED
                need = DEFAULT
             creator   step:./plan.py
              source   file:original.txt
             product   file:copy.txt
                sink   file:copy.txt

file:original.txt
               state = CONFIRMED
             creator   step:./plan.py
                sink   step:cp -v original.txt copy.txt

file:copy.txt
               state = BUILT
             creator   step:cp -v original.txt copy.txt
              source   step:cp -v original.txt copy.txt

"""


async def test_copy(client: SocketAsyncRPCClient, path_tmp: Path):
    try:
        with open("original.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("Hello world!")
        job_i = _get_job_i()
        await client(
            "define_step",
            job_i,
            "cp -v original.txt copy.txt",
            ["original.txt"],
            {},
            ["copy.txt"],
            [],
            ".",
            Need.DEFAULT.value,
            {},
            True,
        )
        result = await client("declare_static", job_i, [], ["original.txt"], [])
        assert result is None
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")
    prefix_graph = path_tmp / "graph"
    await client("write_graph", prefix_graph)
    _check_graph(prefix_graph + ".txt", COPY_GRAPH)


async def test_static_registers_tree_before_file(client: SocketAsyncRPCClient, path_tmp: Path):
    """One `declare_static` RPC must register a tree before a file it contains.

    This is the canonical same-creator case: `DirectorHandler.declare_static` groups directories
    before files within a single call, so the tree is always registered first and
    hands the file over to itself, regardless of argument order.

    A consuming step is added for `sub/data.txt` so it has a sink: `Workflow.delete_detached()`
    detaches an unused static-tree file at the end of every build (see
    `test_static_tree_clean` in `test_workflow.py`), which would otherwise sweep away
    the very node this test means to inspect, hand-over or not.
    """
    try:
        job_i = _get_job_i()
        os.mkdir("sub")
        with open("sub/data.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("hello")
        result = await client("declare_static", job_i, ["sub/"], ["sub/data.txt"], [])
        assert result is None
        await client(
            "define_step",
            job_i,
            "cat sub/data.txt",
            ["sub/data.txt"],
            {},
            [],
            [],
            ".",
            Need.DEFAULT.value,
            {},
            True,
        )
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")
    prefix_graph = path_tmp / "graph"
    await client("write_graph", prefix_graph)
    with open(prefix_graph + ".txt", encoding="utf-8") as fh:
        graph = fh.read()
    # The tree is the file's owner: a node is created, with the tree as its creator.
    assert "file:sub/data.txt\n" in graph
    assert "             creator   st:sub/\n" in graph


async def test_amend_blocks_until_static_tree_match_confirmed(client: SocketAsyncRPCClient):
    """`amend()` naming a fresh static-tree match must block until it is hashed and
    confirmed, then report the step as runnable with the file CONFIRMED."""
    try:
        job_i = _get_job_i()
        os.mkdir("sub")
        with open("sub/data.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("hello")
        await client("declare_static", job_i, ["sub/"], [], [])
        carry_on = await client("amend_step", job_i, ["sub/data.txt"], [], [], [])
        assert carry_on is True
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")


async def test_amend_reports_missing_static_tree_match(client: SocketAsyncRPCClient):
    """`amend()` naming a static-tree match that does not exist on disk must not block
    forever, and must report the step as not runnable (carry_on=False)."""
    try:
        job_i = _get_job_i()
        os.mkdir("sub")
        await client("declare_static", job_i, ["sub/"], [], [])
        carry_on = await client("amend_step", job_i, ["sub/ghost.txt"], [], [], [])
        assert carry_on is False
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")


async def test_hold_release_rpc_smoke(client: SocketAsyncRPCClient):
    """`hold_dispatch`/`release_dispatch` round-trip: steps declared while holding still run."""
    try:
        job_i = _get_job_i()
        await client("hold_dispatch", job_i)
        await client(
            "define_step",
            job_i,
            "touch a.txt",
            [],
            {},
            ["a.txt"],
            [],
            ".",
            Need.DEFAULT.value,
            {},
            True,
        )
        await client(
            "define_step",
            job_i,
            "touch b.txt",
            [],
            {},
            ["b.txt"],
            [],
            ".",
            Need.DEFAULT.value,
            {},
            True,
        )
        await client("release_dispatch", job_i)
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")
    assert Path("a.txt").is_file()
    assert Path("b.txt").is_file()


async def test_hold_nested_rpc_smoke(client: SocketAsyncRPCClient):
    """A second `hold()` without an intervening `release()` is a re-entrant nested hold, not
    an error: it takes two matching `release()` calls to round-trip cleanly. See
    `test_hold_release_rpc_smoke` for the non-nested case, and the `hold_nested` example for
    proof that steps stay held until the outermost `release()`.
    """
    try:
        job_i = _get_job_i()
        await client("hold_dispatch", job_i)
        await client("hold_dispatch", job_i)
        await client("release_dispatch", job_i)
        await client("release_dispatch", job_i)
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")


async def test_release_without_hold_raises_consistency_error(client: SocketAsyncRPCClient):
    """`release()` with no matching `hold()` raises rather than corrupting scheduler state.

    `hold()` in `stepup.core.api` always pairs the calls, so this points at a bug in StepUp.
    The director's `ConsistencyError` is therefore not a `UsageError`,
    and the client wraps it in an `RPCError` that carries the director-side traceback.
    """
    try:
        job_i = _get_job_i()
        with pytest.raises(RPCError, match=r"ConsistencyError: Step .* is not holding"):
            await client("release_dispatch", job_i)
    finally:
        with open("DONE.txt", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("done")
    await client("wait_for_idle")
