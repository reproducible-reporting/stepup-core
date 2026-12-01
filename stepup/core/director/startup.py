# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Startup sequence after opening the database and configuring internal data structures."""

import logging

from ..enums import FileState, HashUpdateCause, StepState
from ..graph.workflow import Workflow
from ..hash import fmt_env_value, fmt_file_hash_diff
from ..nglob import NamedGlob
from ..path import parent_dir
from .builder import Builder
from .hash_queue import gather_hashes
from .reporter import ReporterClient

__all__ = ("rescan_env_vars", "resume_from_db", "update_startup_i")


logger = logging.getLogger(__name__)


async def update_startup_i(workflow: Workflow, reporter: ReporterClient, *, offline: bool) -> int:
    """Give a new start of the director, or a recheck, the next value of `STEPUP_STARTUP_I`.

    This takes its own transaction, so it must not be called inside one.
    Rerunning the steps that track the variable is left to `rescan_env_vars`.

    Parameters
    ----------
    workflow
        The workflow whose counter is updated, see `Workflow.assign_startup_i`.
    reporter
        Where the offline message is reported.
    offline
        When `True`, the value stays the same, and a message tells the user so.
        Without that message, an offline start or recheck
        could not be told apart from one with nothing to do.

    Returns
    -------
    startup_i
        The value of `STEPUP_STARTUP_I` from now on.
    """
    async with workflow.db:
        startup_i = workflow.assign_startup_i(increment=not offline)
    if offline:
        await reporter("DIRECTOR", f"Working offline, STEPUP_STARTUP_I stays at {startup_i}")
    return startup_i


async def resume_from_db(workflow: Workflow, reporter: ReporterClient, builder: Builder):
    """Initialize internal datastructures by loading relevant parts from the database."""
    await reset_interrupted_steps(workflow, reporter)
    await watch_known_dirs(workflow, reporter)
    await rescan_env_vars(workflow, reporter)
    await rescan_files(workflow, reporter, builder)

    # Check for added / removed files that match nglobs used by some steps.
    # File content changes are not relevant for this check.
    await rescan_nglobs(workflow, reporter)

    logger.info("Startup sequence completed")


async def reset_interrupted_steps(workflow: Workflow, reporter: ReporterClient):
    """Make steps pending if they are RUNNING, CHECKING, or FAILED."""
    db = workflow.db
    # RUNNING/CHECKING are uncommon, but can happen if the director crashes.
    async with db:
        # Steps that were running are considered failed.
        db.execute(
            "UPDATE step SET state = ? WHERE state = ?",
            (StepState.FAILED.value, StepState.RUNNING.value),
        )
        # Steps that were being hash-checked go back to pending directly
        # (no output was produced, so no FAILED intermediate is needed).
        db.execute(
            "UPDATE step SET state = ? WHERE state = ?",
            (StepState.PENDING.value, StepState.CHECKING.value),
        )
        # Interrupted hash jobs (related to `UNCONFIRMED` files) don't need to be handled here.
        # See `rescan_files()` for how they are resolved.
        failed_steps = workflow.steps(StepState.FAILED)

    # Make all failed steps pending again, as they can be retried.
    if len(failed_steps) > 0:
        await reporter("STARTUP", "Making failed steps pending")
        async with db:
            for step in failed_steps:
                workflow.mark_step_pending(step)


async def watch_known_dirs(workflow: Workflow, reporter: ReporterClient):
    """Hand the watcher every directory in which a relevant file may appear or disappear."""
    if workflow.dir_queue is None:
        return

    sql = (
        "SELECT label FROM node JOIN file ON node.i = file.node WHERE kind = 'file' AND "
        f"file.state != {FileState.VOLATILE.value}"
    )
    async with workflow.db:
        rows = workflow.db.execute(sql).fetchall()
        nglobs = [ng for _nglob_i, ng, _step in workflow.nglob_registrations()]

    # None of these directories is created here:
    # a directory is only created when a step is about to write into it.
    # A file node is watched through the same parent as when it was declared,
    # so a directory node is watched as itself. See `parent_dir` and `Workflow._declare_file`.
    dirs = {parent_dir(path) for (path,) in rows}
    for path in dirs:
        workflow.watch_dir(path)
    for ng in nglobs:
        dirs |= workflow.watch_nglob_dirs(ng)

    if len(dirs) > 0:
        noun = "directory" if len(dirs) == 1 else "directories"
        await reporter("STARTUP", f"Watching {len(dirs)} {noun}")


async def rescan_env_vars(workflow: Workflow, reporter: ReporterClient):
    """Check for changes in environment variables used by steps.

    A step that uses a changed variable is marked pending,
    and the new value is stored, so that the change is reported only once.
    """
    async with workflow.db:
        env_var_uses = workflow.env_var_uses()

    # One step may use several changed variables, so it is collected only once.
    steps_to_rerun = {}
    changed_values = []
    reported_names = set()
    for step, name, old_value in env_var_uses:
        new_value = workflow.getenv(name)
        if new_value == old_value:
            continue
        steps_to_rerun[step.i] = step
        changed_values.append((step, name, new_value))
        if name not in reported_names:
            reported_names.add(name)
            old_fmt = fmt_env_value(old_value)
            new_fmt = fmt_env_value(new_value)
            await reporter("UPDATED", f"{name} {old_fmt} ➜ {new_fmt}")

    # The new values are stored in the same transaction that marks the steps pending.
    # An interrupted build then still reruns these steps after the next start,
    # because their pending state is stored as well.
    if len(steps_to_rerun) > 0:
        async with workflow.db:
            for step, name, new_value in changed_values:
                step.set_env_value(name, new_value)
            for step in steps_to_rerun.values():
                workflow.mark_step_pending(step)


async def rescan_files(workflow: Workflow, reporter: ReporterClient, builder: Builder):
    """Check all relevant files in the workflow for changes.

    Which files are checked, and how detached ones are treated,
    is decided by `Workflow.get_all_observable_file_hashes`.

    This also settles a stray `UNCONFIRMED` row,
    left behind by a director killed while the hash job for that file was queued or in flight.
    The scan moves it to `CONFIRMED` or `MISSING`,
    so `reset_interrupted_steps()` does not have to rerun the step that declared it.
    """
    async with workflow.db:
        # The paths come out sorted, which is what puts the UPDATED and DELETED lines
        # reported below in a fixed order.
        old_hashes = workflow.get_all_observable_file_hashes()
    if len(old_hashes) == 0:
        return

    await reporter("STARTUP", f"Checking {len(old_hashes)} file(s) for changes")
    new_hashes = await gather_hashes(
        builder.hash_queue, builder.executor, reporter, list(old_hashes.items()), builder.njob
    )

    # The whole scan is applied in one transaction, rather than one per file.
    # No build phase is active here, so nothing contends for the lock while it is held.
    async with workflow.db:
        workflow.update_file_hashes(new_hashes, cause=HashUpdateCause.OBSERVED)

    # Keyed on the hash difference rather than on the update's outcome,
    # because what is reported here is the diff itself,
    # which does not exist when digest, size and mode all match:
    # `fmt_file_hash_diff` returns `None` in that case.
    for path, new_file_hash in new_hashes.items():
        old_file_hash = old_hashes[path]
        if old_file_hash != new_file_hash:
            if new_file_hash.is_unknown:
                await reporter("DELETED", path)
            else:
                await reporter(
                    "UPDATED", path + " " + fmt_file_hash_diff(old_file_hash, new_file_hash)
                )


async def rescan_nglobs(workflow: Workflow, reporter: ReporterClient) -> None:
    """Look for new and deleted matches in nglobs registered by steps, and process them.

    This is fully self-contained:
    for each nglob, the paths it matched last time (persisted in the `nglob` table)
    are compared to a fresh scan of the file system,
    without consulting the workflow's file states at all.
    Steps whose nglob matches changed are marked pending and their new matches are persisted.
    """
    async with workflow.db:
        registrations = list(workflow.nglob_registrations())
    if len(registrations) == 0:
        return

    # Compare the old matches (persisted from the previous run) to a fresh glob scan.
    await reporter("STARTUP", f"Checking {len(registrations)} nglob(s) for new or deleted matches")
    changed_nglobs = []
    all_deleted = set()
    all_added = set()
    for nglob_i, old_ng, step in registrations:
        old_paths = set(old_ng.files())
        # A fresh instance is built from scratch (rather than reusing or deep-copying `old_ng`)
        # because `NamedGlob.glob()` only ever adds matches: it has no mechanism to prune
        # paths that no longer exist, so it cannot detect deletions on its own.
        new_ng = NamedGlob(old_ng.pattern, old_ng.subs)
        new_ng.glob()
        new_paths = set(new_ng.files())
        deleted = old_paths - new_paths
        added = new_paths - old_paths
        if deleted or added:
            changed_nglobs.append((nglob_i, step, new_ng))
        all_deleted.update(deleted)
        all_added.update(added)

    for path in sorted(all_deleted):
        await reporter("DELETED", path)
    for path in sorted(all_added):
        await reporter("UPDATED", path)

    # A fresh scan is already the correct new state,
    # so there is no need to recompute it through Workflow.process_nglob_changes.
    if len(changed_nglobs) > 0:
        async with workflow.db:
            for nglob_i, step, new_ng in changed_nglobs:
                workflow.persist_nglob_matches(nglob_i, step, new_ng)
