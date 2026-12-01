# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The `Scheduler` turns PENDING jobs into RUNNING jobs as the builder requests them."""

import itertools
import logging
from collections.abc import Iterator

import attrs

from ..enums import FileState, Need, StepState
from ..exceptions import ConsistencyError
from ..graph.file import REGULAR_OUTPUT_WHERE
from ..graph.sqlite3 import DBSession
from ..graph.step import STEP_DISPATCH_WHERE, Step, unavailable_input_sql
from ..graph.workflow import Workflow
from ..hash import FileHash
from ..path import dir_range_upper
from ..utils import parse_resources
from .job import Job, RunJob, ValidateDynamicJob, append_joblog_record

__all__ = ("Scheduler",)

logger = logging.getLogger(__name__)


# The named resources that steps may reserve, as given on the command line.
# Populated once in Scheduler.initialize() and read by RESOURCE_UNAVAILABLE.
INIT_AVAILABLE_RESOURCE = """
CREATE TEMPORARY TABLE IF NOT EXISTS available_resource
(name TEXT PRIMARY KEY, units INTEGER NOT NULL)
"""


EMPTY_AVAILABLE_RESOURCE = """
DELETE FROM available_resource
"""


INSERT_AVAILABLE_RESOURCE = """
INSERT INTO available_resource VALUES (?, ?)
"""


# The exact paths that `stepup build` was asked to produce.
# Populated once in Scheduler.initialize(), since Workflow.targets is immutable
# for the lifetime of the director process.
INIT_TARGET_PATH = """
CREATE TEMPORARY TABLE IF NOT EXISTS target_path (path TEXT PRIMARY KEY)
"""


EMPTY_TARGET_PATH = """
DELETE FROM target_path
"""


INSERT_TARGET_PATH = """
INSERT INTO target_path VALUES (?)
"""


# The directories that `stepup build` was asked to produce everything under,
# each with the upper bound of its prefix range (see path.dir_range_upper).
# Populated once in Scheduler.initialize(), mirroring target_path.
INIT_TARGET_DIR = """
CREATE TEMPORARY TABLE IF NOT EXISTS target_dir
(path TEXT PRIMARY KEY, upper TEXT NOT NULL)
"""


EMPTY_TARGET_DIR = """
DELETE FROM target_dir
"""


INSERT_TARGET_DIR = """
INSERT INTO target_dir VALUES (?, ?)
"""


INIT_SAFE_UPDATE = """
CREATE TEMPORARY TABLE IF NOT EXISTS safe_update
(i INTEGER PRIMARY KEY, safe INTEGER, safe_nh INTEGER)
"""


EMPTY_SAFE_UPDATE = """
DELETE FROM safe_update
"""


# Compute the new _safe and _safe_ignoring_hold values
# for every (recursive) product of a _check_safe-flagged step,
# AND for the flagged step itself.
#
# A product node can be reached through more than one flagged ancestor at once
# (e.g. Step.detach()/reattach() flags a whole subtree
# via RECURSIVE_CHECK_WITH_PRODUCTS in step.py),
# so duplicate rows for the same node id are possible
# and are resolved with MIN(safe)/MIN(safe_nh):
# the value derived through a longer (more ancestor-inclusive) chain
# is always <= the value from a shorter chain,
# so MIN always recovers the correct, fully-chained answer rather than an arbitrary one.
#
# `trace` carries four values per node:
# `safe`/`safe_nh` are that node's own new _safe/_safe_ignoring_hold (what gets written out)
# and depend only on its ancestors' states, never its own,
# since a step's own state must not affect its own _safe
# (e.g. `step_dispatch`'s partial index checks _safe against PENDING steps,
# so folding this step's own state into _safe would make every PENDING step look
# permanently unsafe).
# `chain`/`chain_nh` are `safe`/`safe_nh` with this node's own state additionally folded in,
# i.e. exactly what its products need as their incoming ancestor-safety.
# Computing the "_nh" ("no hold") twin costs nothing extra beyond the additional arithmetic:
# it walks the exact same rows as `safe`/`chain`, just without ever consulting `_holding`,
# so no new traversal, join, or index is needed for it.
# `chain` costs nothing extra either:
# the join that looks up a node's own state (`sp`) is already needed to identify the node
# itself, so all four values fall out of the same row
# instead of requiring a second downward pass.
FILL_SAFE_UPDATE = f"""
INSERT INTO safe_update(i, safe, safe_nh)
WITH RECURSIVE trace(i, safe, chain, safe_nh, chain_nh) AS (
    -- Seed directly at each _check_safe-flagged step,
    -- using its creator's already-computed _safe/_safe_ignoring_hold and state
    -- (a root creator has no `step` row and is treated as trivially safe via COALESCE).
    -- creator_step._holding = 0 additionally excludes,
    -- for the `safe`/`chain` (hold-respecting) pair only,
    -- a step whose creator has one or more open `hold()` calls,
    -- so its descendant steps stay unsafe until the matching `release()` brings the counter
    -- back to zero.
    -- The `safe_nh`/`chain_nh` pair mirrors this exactly but never consults `_holding` at all,
    -- i.e. what `_safe` would be if nothing were ever held.
    SELECT
        s.node,
        COALESCE(
            creator_step._safe AND
                creator_step.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value}) AND
                creator_step._holding = 0,
            1
        ),
        COALESCE(
            creator_step._safe AND
                creator_step.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value}) AND
                creator_step._holding = 0,
            1
        ) AND s.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value})
            AND s._holding = 0,
        COALESCE(
            creator_step._safe_ignoring_hold AND
                creator_step.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value}),
            1
        ),
        COALESCE(
            creator_step._safe_ignoring_hold AND
                creator_step.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value}),
            1
        ) AND s.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value})
    FROM step AS s
    JOIN node AS cnode ON cnode.i = s.node
    LEFT JOIN step AS creator_step ON creator_step.node = cnode.creator
    WHERE s._check_safe

    UNION ALL

    -- Follow (recursive) products:
    -- a product's own new safe/safe_nh is simply the chain/chain_nh inherited from its creator.
    -- Both are refreshed in the same row to also fold in the product's own state
    -- (and, for chain only, its own _holding),
    -- ready for use by *its* products in the next iteration.
    SELECT
        sp.node,
        trace.chain,
        trace.chain AND sp.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value})
            AND sp._holding = 0,
        trace.chain_nh,
        trace.chain_nh AND sp.state IN ({StepState.RUNNING.value}, {StepState.SUCCEEDED.value})
    FROM trace
    JOIN node AS product ON product.creator = trace.i
    JOIN step AS sp ON sp.node = product.i
)
SELECT i, MIN(safe), MIN(safe_nh) FROM trace GROUP BY i
"""


APPLY_SAFE_UPDATE = """
UPDATE step SET
    _safe = (SELECT safe FROM safe_update WHERE safe_update.i = step.node),
    _safe_ignoring_hold = (SELECT safe_nh FROM safe_update WHERE safe_update.i = step.node)
WHERE step.node IN (SELECT i FROM safe_update)
"""


INIT_CHECK_AFTER = """
CREATE TEMPORARY TABLE IF NOT EXISTS check_after(i INTEGER PRIMARY KEY)
"""


# Seed set for PROPAGATE_CHECK_AFTER; see its comment.
INIT_CHANGED_AFTER = """
CREATE TEMPORARY TABLE IF NOT EXISTS changed_after(i INTEGER PRIMARY KEY)
"""


EMPTY_CHECK_AFTER = """
DELETE FROM check_after
"""


# Don't bother updating _check_after for detached steps.
SEED_CHECK_AFTER = """
INSERT INTO check_after(i) SELECT step.node FROM step JOIN node ON step.node = node.i
WHERE NOT node.detached AND step._check_after
"""


# Compute the new _implied_need and _tail_time for each step in check_after,
# and apply them directly in the same statement
# (which avoids a round trip through a separate, materialized update_after table).
# RETURNING reports exactly the node ids that were written,
# which the caller feeds into PROPAGATE_CHECK_AFTER as the "changed" seed set,
# narrowing propagation to steps whose value actually changed.
#
# The CASE/EXISTS term elevates a step to at least TARGET
# when one of its outputs is a target.
# What counts as an output is the shared REGULAR_OUTPUT_WHERE predicate (file.py),
# which also skips detached rows,
# matching Workflow.reconcile_targets()'s deliberate skipping of them.
# Without targets, target_path (always created and populated in Scheduler.initialize())
# is empty, so the EXISTS never matches and the term contributes Need.OPTIONAL
# (the enum minimum), which results in a no-op inside MAX.
# All probes in the EXISTS are indexed, so this costs little on untargeted builds.
#
# The second WHEN arm elevates a step whose *declared* need is DEFAULT
# (step.need, not _implied_need)
# when one of its attached, non-volatile outputs falls under a directory target
# (label in [target_dir.path, target_dir.upper)).
# The step.need = DEFAULT guard keeps directory targets from sweeping OPTIONAL steps into
# the build, unlike exact targets.
# Without directory targets,
# target_dir (always created and populated in Scheduler.initialize()) is empty,
# so this term is also a no-op.
UPDATE_CHECK_AFTER = f"""
WITH cte AS (
    SELECT
        check_after.i AS i,
        step._implied_need AS old_implied_need,
        MAX(
            step.need,
            CASE WHEN EXISTS (
                SELECT 1 FROM dependency AS depo
                JOIN node AS onode ON onode.i = depo.sink
                JOIN file AS ofile ON ofile.node = depo.sink
                WHERE depo.source = check_after.i
                  AND {REGULAR_OUTPUT_WHERE}
                  AND onode.label IN (SELECT path FROM target_path)
            ) THEN {Need.TARGET.value}
            WHEN step.need = {Need.DEFAULT.value} AND EXISTS (
                SELECT 1 FROM dependency AS depo
                JOIN node AS onode ON onode.i = depo.sink
                JOIN file AS ofile ON ofile.node = depo.sink
                WHERE depo.source = check_after.i
                  AND {REGULAR_OUTPUT_WHERE}
                  AND EXISTS (
                      SELECT 1 FROM target_dir
                      WHERE onode.label >= target_dir.path
                        AND onode.label < target_dir.upper
                  )
            ) THEN {Need.TARGET.value} ELSE {Need.OPTIONAL.value} END,
            COALESCE(
                MAX(sink_step._implied_need),
                {Need.OPTIONAL.value}
            )
        ) AS new_implied_need,
        step._tail_time AS old_tail_time,
        (
            step.duration
            + COALESCE(MAX(sink_step._tail_time), 0)
        ) AS new_tail_time
    FROM check_after
    JOIN step ON step.node = check_after.i
    LEFT JOIN dependency AS dep1 ON dep1.source = check_after.i
    LEFT JOIN dependency AS dep2 ON dep2.source = dep1.sink
    LEFT JOIN node AS sink_node ON (
        sink_node.i = dep2.sink
        AND NOT sink_node.detached
    )
    LEFT JOIN step AS sink_step ON (
        sink_step.node = sink_node.i
    )
    GROUP BY check_after.i
)
UPDATE step SET
    _implied_need = upd.new_implied_need,
    _tail_time = upd.new_tail_time
FROM (
    SELECT i, new_implied_need, new_tail_time
    FROM cte
    WHERE :first OR (new_implied_need != old_implied_need OR new_tail_time != old_tail_time)
) AS upd
WHERE step.node = upd.i
RETURNING step.node
"""


EMPTY_CHANGED_AFTER = """
DELETE FROM changed_after
"""


INSERT_CHANGED_AFTER = """
INSERT INTO changed_after(i) VALUES (?)
"""


COUNT_CHECK_AFTER = """
SELECT COUNT(*) FROM check_after
"""


# Propagate the updates to all (recursive) sources of the updated steps.
#
# changed_after holds the step ids whose _implied_need/_tail_time actually changed in this
# iteration (populated by the caller from UPDATE_CHECK_AFTER's RETURNING output).
# It is the seed set that narrows propagation to steps whose value actually changed,
# which keeps iteration counts down on real graphs.
#
# The two nested `IN` subqueries (rather than a plain JOIN chain starting from `changed_after`)
# make the planner drive from `dependency`'s `dependency_sink_source` index
# seeded by `changed_after`, instead of a full scan of `dependency` or `step`.
# A plain JOIN here lets the planner pick either of those as the driving table,
# an O(n_dependencies) or O(n_steps) cost regardless of how few steps changed.
PROPAGATE_CHECK_AFTER = """
INSERT INTO check_after(i)
SELECT DISTINCT source_step.node
FROM dependency AS dep2
JOIN step AS source_step ON source_step.node = dep2.source
JOIN node AS source_node ON source_step.node = source_node.i
WHERE NOT source_node.detached
  AND dep2.sink IN (
      SELECT dep1.source FROM dependency AS dep1
      WHERE dep1.sink IN (SELECT i FROM changed_after)
  )
"""


# Recompute step._ready for every _check_ready-flagged step. See Scheduler._update_meta_ready.
RECOMPUTE_READY = f"""
UPDATE step SET
    _ready = NOT EXISTS ({unavailable_input_sql("step.node")}),
    _check_ready = 0
WHERE _check_ready
"""


# Whether a step has at least one required resource that is currently undefined
# or over-committed (i.e. cannot be run right now).
# Named resources are only relevant to actual execution,
# never to hash-checking. (See SELECT_NEXT_STEP.)
# Not shared with pending.py's similarly-shaped resource check:
# that one runs after the builder has stopped
# and therefore omits the currently-RUNNING subtraction,
# so the two have different semantics despite the surface resemblance.
RESOURCE_UNAVAILABLE = f"""
SELECT 1 FROM step_resource AS req
LEFT JOIN available_resource AS avail ON avail.name = req.name
WHERE req.node = node.i
  AND (
      avail.name IS NULL
      OR (
          avail.units
          - COALESCE((
              SELECT SUM(r2.units)
              FROM step_resource AS r2
              JOIN step AS s2 ON s2.node = r2.node
              WHERE r2.name = req.name
                AND s2.state = {StepState.RUNNING.value}
          ), 0)
      ) < req.units
  )
"""


# Select the single highest-priority PENDING step ready for dispatch:
# a hash-checkable step (no resource check needed) if one exists,
# otherwise a step ready to execute (subject to resource availability).
# Checkable steps always take priority over runnable ones
# because checking is cheap and unlocks more work early,
# regardless of relative _tail_time, hence `_has_hash DESC` leads the ORDER BY.
#
# This walks the step_dispatch partial index
# (defined in STEP_SCHEMA, with STEP_DISPATCH_WHERE as its WHERE clause)
# in priority order and stops at the first eligible row,
# instead of materializing and sorting the whole PENDING candidate set on every dispatch.
# That is only possible because step._has_hash and step._ready are
# materialized, trigger-maintained columns
# (see STEP_SCHEMA and Scheduler._update_meta_ready/RECOMPUTE_READY),
# so this query needs no correlated UNAVAILABLE_INPUT/step_hash EXISTS check per candidate row.
#
# `INDEXED BY` is required:
# SQLite's planner does not pick step_dispatch voluntarily, even after ANALYZE
# (measured separately).
# It pins the plan and fails loudly (query error) if the index is ever missing,
# which is acceptable since the index is part of the schema executed on every database open.
# Do not add node.label or node.i to the ORDER BY:
# any term outside the index forces a temp B-tree sort of all matching rows,
# defeating this query's purpose.
# The tie-break is therefore the index's implicit `step.node ASC` primary-key suffix,
# which is deterministic but does not order by label.
# (Claimed verified using SQlite 3.51.2.)
#
# step._implied_need > ? (Workflow.need_threshold, bound by _get_next_step())
# sits outside STEP_DISPATCH_WHERE,
# which must stay static and textually match step_dispatch's WHERE clause.
# A per-build runtime value cannot appear there.
# Without targets the threshold is OPTIONAL,
# which this term already implies via STEP_DISPATCH_WHERE, so it then rejects nothing;
# with targets it is DEFAULT, making DEFAULT-need steps optional-in-effect.
SELECT_NEXT_STEP = f"""
SELECT node.i, node.label, step._has_hash
FROM step INDEXED BY step_dispatch
JOIN node ON node.i = step.node
WHERE
    {STEP_DISPATCH_WHERE} AND
    step._implied_need > ? AND
    NOT node.detached AND
    (step._has_hash OR NOT EXISTS ({RESOURCE_UNAVAILABLE}))
ORDER BY
    step._has_hash DESC,
    (step._implied_need = {Need.PLAN.value}) DESC,
    step._tail_time / (1 + step.defer_count) DESC
LIMIT 1
"""


# Select the input hashes and metadata for a given step.
SELECT_INPUTS = """
SELECT
    node.label,
    node.detached,
    file.state,
    EXISTS (SELECT 1 FROM dynamic_dep WHERE dynamic_dep.i = dep.i),
    file.hash
FROM node JOIN dependency AS dep ON node.i = dep.source
JOIN file ON file.node = node.i
WHERE dep.sink = ?
"""


# Write the durations measured during a build phase.
# Only a change of more than 10% is written,
# so ordinary run-to-run noise does not dirty a row on every build.
# The threshold is relative to the stored duration, which is never zero:
# a step that has never run keeps the schema default of one second.
UPDATE_DURATION = """
UPDATE step SET duration = :duration
WHERE node = :node AND ABS(duration - :duration) > 0.1 * duration
"""


@attrs.define
class Scheduler:
    """Turn PENDING jobs into RUNNING jobs as the builder requests them."""

    workflow: Workflow = attrs.field()
    """The workflow that the scheduler is responsible for."""

    db: DBSession = attrs.field(kw_only=True)
    """The workflow database session, i.e. the same object as `workflow.db`.

    It is used directly as an async context manager,
    which acquires exclusive access to the database for the duration of a transaction.
    """

    use_duration: bool = attrs.field(kw_only=True, default=False)
    """Whether to use the duration of steps to optimize the execution order."""

    draining: bool = attrs.field(init=False, default=False)
    """Whether the scheduling of new jobs is temporarily paused, e.g. after a user interrupt."""

    seq_counter: Iterator[int] = attrs.field(init=False, factory=itertools.count)
    """Source of the sequence numbers in `start_seqs` and `stop_seqs`.

    Every start and stop of a run takes the next number,
    so the numbers order these events exactly as they happened.
    A clock cannot guarantee this on every platform:
    on Windows with Python 3.12 and older, `time.monotonic_ns()` advances in steps of 15.6 ms,
    so a step dispatched right after another one stopped could get the same reading.
    """

    start_seqs: dict[int, int] = attrs.field(init=False, factory=dict)
    """Step node id -> sequence number of the moment its command started executing.

    In-memory only (not persisted): used by `ran_concurrently()` to compare
    against a producer's `stop_seqs` entry.
    Populated by `record_run_started()`, pruned by `record_run_stopped()`.
    """

    stop_seqs: dict[int, int] = attrs.field(init=False, factory=dict)
    """Step node id -> sequence number of the moment it reached SUCCEEDED.

    In-memory only, populated and pruned by `record_run_stopped()`.
    See `start_seqs`.
    """

    new_durations: dict[int, float] = attrs.field(init=False, factory=dict)
    """Step node id -> most recently measured duration of a job that ran its command.

    In-memory only.
    Populated by `record_job_completed()`,
    written and cleared by `build_completed()` at the end of a build phase.
    """

    jobs: dict[int, Step] = attrs.field(init=False, factory=dict)
    """`Job.job_i` -> `Step`, for every job that has been created but not yet completed.

    Populated by `_derive_job()`, pruned by `record_job_completed()`.
    Used by `get_job_step()` to resolve RPC calls made by a step's child process
    back to the `Step` that made them.
    """

    job_counter: int = attrs.field(init=False, default=0)
    """Counter used to assign a unique `job_i` to each `Job` created by `_derive_job()`."""

    run_counter: int = attrs.field(init=False, default=0)
    """Number of jobs in the current build phase that executed a step's command.

    Counted by `record_run_started()`,
    so jobs that only skip a step or validate its dynamic inputs are not included.
    """

    write_joblog: bool = attrs.field(kw_only=True, default=False)
    """Whether to record `--joblog` events."""

    #
    # Initialization
    #

    async def initialize(self, available_resources: str | None):
        """Create and fill the temporary tables that dispatch relies on.

        Must be called once before any job is popped.
        The tables live in the database connection, not in the database file,
        so they are gone after a reconnect.

        Parameters
        ----------
        available_resources
            The resources that steps may reserve,
            as an unparsed specification such as `"cpu:4,gpu:1"`,
            or `None` when no resources are defined.
        """
        async with self.db:
            self.db.execute(INIT_AVAILABLE_RESOURCE)
            self.db.execute(EMPTY_AVAILABLE_RESOURCE)
            if available_resources is not None:
                self.db.executemany(
                    INSERT_AVAILABLE_RESOURCE, parse_resources(available_resources).items()
                )
            # check_after, changed_after, and safe_update are hot-path temp tables used by
            # _update_meta_after()/_update_meta_safe().
            # Creating them once here, instead of on every call,
            # avoids repeated schema-cookie bumps
            # (which invalidate SQLite's prepared-statement cache) on the dispatch hot path.
            self.db.execute(INIT_CHECK_AFTER)
            self.db.execute(INIT_CHANGED_AFTER)
            self.db.execute(INIT_SAFE_UPDATE)
            self.db.execute(INIT_TARGET_PATH)
            self.db.execute(EMPTY_TARGET_PATH)
            self.db.executemany(
                INSERT_TARGET_PATH, ((str(path),) for path in sorted(self.workflow.targets))
            )
            self.db.execute(INIT_TARGET_DIR)
            self.db.execute(EMPTY_TARGET_DIR)
            self.db.executemany(
                INSERT_TARGET_DIR,
                (
                    (str(path), dir_range_upper(str(path)))
                    for path in sorted(self.workflow.target_dirs)
                ),
            )

    #
    # Dispatch
    #

    async def pop_next_job(self) -> Job | None:
        """Derive a job for the highest-priority step ready for dispatch.

        The step is moved out of PENDING before this returns,
        so the same step is never handed out twice.

        Returns
        -------
        job
            The job to be carried out by the executor,
            or `None` when no step is eligible or the scheduler is draining.
        """
        if self.draining:
            logger.debug("Scheduler is draining, not popping any jobs")
            return None

        # We're taking a rather long lock here,
        # but this is needed because subsequent changes to the database are correlated.
        # Allowing database changes in between
        # would result in potential race conditions and inconsistencies.
        async with self.db:
            # A) Perform metadata updates for all steps whose changes have not been propagated
            #    into the metadata columns yet.

            # The metadata checks are flagged by _check_* columns in the step table,
            # which are set to True when something relevant in the step has changed.
            self._update_meta_safe()
            self._update_meta_after()
            self._update_meta_ready()

            # B) Identify the highest-priority PENDING step that is ready for dispatch:
            #    a checkable step (stored hash, no resource check needed) if one exists,
            #    otherwise a runnable step (subject to resources).
            result = self._get_next_step()
            if result is None:
                logger.debug("No runnable steps found")
                return None
            step, state = result
            job = self._derive_job(step)
            step.set_state(state)
            logger.debug("Derived %s job: %s", state.name.lower(), job)
            logger.info("Pop %s", job.name)
            return job

    def _get_next_step(self) -> tuple[Step, StepState] | None:
        """Fetch the single best PENDING step to dispatch, if any.

        Returns
        -------
        step_and_state
            The step and the state to move it to:
            `CHECKING` when it was selected through the hash-checkable path,
            `RUNNING` when it was selected through the runnable path.
            `None` if no PENDING step is currently eligible.
        """
        row = self.db.execute(SELECT_NEXT_STEP, (self.workflow.need_threshold.value,)).fetchone()
        if row is None:
            return None
        i, label, has_hash = row
        state = StepState.CHECKING if has_hash else StepState.RUNNING
        return Step(self.workflow, i, label), state

    def _derive_job(self, step: Step) -> RunJob | ValidateDynamicJob:
        """Derive a `Job` instance for a step that is ready to be queued."""
        dynamic_inputs_ready = True
        inp_hashes = {}
        cur = self.db.execute(SELECT_INPUTS, (step.i,))
        for path, detached, fs_value, is_dynamic, hash_value in cur:
            # All exception cases handled in this loop should have been ruled out before the step
            # was selected for dispatch (see RECOMPUTE_READY and SELECT_NEXT_STEP).
            # We keep them here as sanity checks, because they indicate a serious internal error.
            file_state = FileState(fs_value)

            # Pre-flight sanity check
            if file_state == FileState.VOLATILE:
                # Volatile files should never be selected for queueing,
                # as they are not even allowed as inputs.
                raise ConsistencyError(
                    f"Step {step} has a volatile input {path}, but is selected for queueing"
                )

            # Amended or not, just process ready inputs.
            if not detached and file_state in (FileState.BUILT, FileState.CONFIRMED):
                # Input is ready, collect its hash and look no further.
                inp_hashes[path] = FileHash.from_json(hash_value)
                continue

            # Sanity checks
            if is_dynamic:
                if not detached and file_state in (FileState.PLANNED, FileState.OUTDATED):
                    # Attached dynamic inputs with state PLANNED or OUTDATED are not ready,
                    # so the step should never have been selected for queueing.
                    raise ConsistencyError(
                        f"Step {step} has a dynamic input {path} that is not ready yet, "
                        f"but is in an unexpected state {file_state}"
                    )
            else:
                # An initial input is not ready,
                # so the step should never have been selected for queueing.
                raise ConsistencyError(
                    f"Step {step} has an initial input {path} that is not ready yet, "
                    f"but is in an unexpected state {file_state}"
                )

            # If we reach this code path, the current input is dynamic and
            # (1) is detached or (2) has state MISSING.
            # In this case, we request to validate dynamic inputs first.
            # This means that dynamic inputs will be discarded and rederived
            # if any of the initial or available dynamic inputs have changed.
            dynamic_inputs_ready = False

        # Get the current step hash, which is used to determine whether the step can be skipped.
        step_hash = step.get_hash()
        # Get a list of environment variables used, as these are needed to compute the new hash.
        env_deps = list(step.env_deps())

        self.job_counter += 1
        job_i = self.job_counter
        self.jobs[job_i] = step
        if dynamic_inputs_ready or step_hash is None:
            # All (dynamic) inputs are ready, or the job is not skippable.
            # When there is a hash, this will check if any inputs have changed since the last run,
            # and skip the job if not.
            # In all other cases, the job will be executed without skipping,
            # and the step hash will be updated after completion.
            job = RunJob(step, inp_hashes, env_deps, step_hash, job_i=job_i)
        else:
            # If the initial inputs are ready, but the dynamic inputs are not,
            # and there is a step hash, we need to validate the dynamic inputs first.
            # When those dynamic inputs are unavailable and the initial inputs have changed,
            # they may no longer be needed at all.
            job = ValidateDynamicJob(step, inp_hashes, env_deps, step_hash, job_i=job_i)
        if self.write_joblog:
            append_joblog_record("CREATED", job_i, job.name)
        return job

    #
    # Metadata updates
    #

    def _update_meta_safe(self):
        """Update the "safe" metadata fields where needed."""
        if not self._any_flagged("_check_safe"):
            return
        # safe_update is created once in Scheduler.initialize().
        self.db.execute(EMPTY_SAFE_UPDATE)
        self.db.execute(FILL_SAFE_UPDATE)
        cur = self.db.execute(APPLY_SAFE_UPDATE)
        logger.debug("Updated %d _safe metadata field(s) for steps", cur.rowcount)
        self._clear_flag("_check_safe")

    def _update_meta_after(self):
        """Update the "after" metadata fields where needed.

        Every flagged step is recomputed in the first iteration.
        Skipping the ones that also have a flagged (indirect) sink,
        on the grounds that propagation from that sink will reach them anyway,
        is not sound: propagation stops at the first step whose values do not change,
        so a flagged step two or more hops upstream can be missed entirely.
        It would then keep a stale `_implied_need` for good,
        because `_check_after` is cleared for all steps at the end of this method.
        """
        if not self._any_flagged("_check_after"):
            return
        # Not using executescript to preserve atomicity of the transaction.
        # check_after and changed_after are created once in Scheduler.initialize().
        self.db.execute(EMPTY_CHECK_AFTER)
        self.db.execute(SEED_CHECK_AFTER)
        ncheck = self.db.execute(COUNT_CHECK_AFTER).fetchone()[0]
        first = True
        while ncheck > 0:
            logger.debug("Found %d sources to update (first=%s)", ncheck, first)
            # The first iteration is different:
            # we need to propagate at least once,
            # regardless of whether the metadata fields of the initial _check_after steps changed.
            cur = self.db.execute(UPDATE_CHECK_AFTER, {"first": first})
            changed_ids = cur.fetchall()
            self.db.execute(EMPTY_CHECK_AFTER)
            self.db.execute(EMPTY_CHANGED_AFTER)
            self.db.executemany(INSERT_CHANGED_AFTER, changed_ids)
            cur = self.db.execute(PROPAGATE_CHECK_AFTER)
            ncheck = cur.rowcount
            first = False
        logger.debug("Finished updating 'after' metadata fields")
        self._clear_flag("_check_after")

    def _update_meta_ready(self):
        """Update the `_ready` metadata field where needed.

        Unlike `_update_meta_safe` and `_update_meta_after`,
        this clears its `_check_ready` flag inside RECOMPUTE_READY,
        because recomputing the field is a single UPDATE on the same rows.
        """
        if not self._any_flagged("_check_ready"):
            return
        cur = self.db.execute(RECOMPUTE_READY)
        logger.debug("Updated %d _ready metadata field(s) for steps", cur.rowcount)

    def _any_flagged(self, column: str) -> bool:
        """Whether at least one step has the given `_check_*` column set."""
        sql = f"SELECT EXISTS(SELECT 1 FROM step WHERE {column})"
        return bool(self.db.execute(sql).fetchone()[0])

    def _clear_flag(self, column: str):
        """Clear the given `_check_*` column for all steps that have it set."""
        cur = self.db.execute(f"UPDATE step SET {column} = 0 WHERE {column}")
        logger.debug("Updated %d %s metadata field(s) for steps", cur.rowcount, column)

    #
    # Job and timing bookkeeping
    #

    def get_job_step(self, job_i: int) -> Step:
        """Resolve an RPC call's `job_i` argument to the `Step` it belongs to."""
        step = self.jobs.get(job_i)
        if step is None:
            raise ValueError(f"No job found for job_i={job_i}.")
        return step

    def record_run_started(self, step_i: int) -> None:
        """Record that a step's command is about to be executed.

        Parameters
        ----------
        step_i
            The node id of the step whose command is about to run.
        """
        self.run_counter += 1
        self.start_seqs[step_i] = next(self.seq_counter)

    def record_run_stopped(self, step_i: int, *, succeeded: bool) -> None:
        """Update start/stop-time bookkeeping after a step reaches a terminal state.

        Parameters
        ----------
        step_i
            The node id of the step that just completed.
        succeeded
            Whether the step reached SUCCEEDED (`True`) or PENDING/FAILED (`False`).
        """
        self.start_seqs.pop(step_i, None)
        if succeeded:
            # Record stops when there can be BUILT outputs to be used by other steps.
            # Only these may be approved by a post-hoc amend(inp=...) call in another step.
            self.stop_seqs[step_i] = next(self.seq_counter)
        if len(self.start_seqs) == 0:
            # If there are no more start_seqs, clear the dict to avoid holding old entries forever.
            self.stop_seqs.clear()
        else:
            # Clean up stop_seqs older than the oldest start_seq,
            # since these will never be relevant for ran_concurrently() anymore.
            oldest_start = min(self.start_seqs.values())
            for other_step_i, stop_seq in list(self.stop_seqs.items()):
                if stop_seq < oldest_start:
                    del self.stop_seqs[other_step_i]

    def record_job_completed(self, job: Job) -> None:
        """Retire a completed job: drop its id -> step mapping and record its duration."""
        del self.jobs[job.job_i]
        if self.use_duration and job.runs_command:
            # A job that skipped a step or validated its dynamic inputs
            # measures the time of that check, not of the step's command,
            # so it must not replace the duration that the tail times are derived from.
            self.new_durations[job.step.i] = job.duration()
        if self.write_joblog:
            append_joblog_record("COMPLETED", job.job_i, job.name)
        logger.info("Done %s", job.name)

    def ran_concurrently(self, producer_i: int, consumer_i: int) -> bool:
        """Whether a consumer step started running before the producer step stopped.

        Parameters
        ----------
        producer_i
            Node id of the step that (re)built the file
            that the amended consumer step uses as a dynamic input.
        consumer_i
            Node id of the amended step that uses the file as a dynamic input.

        Returns
        -------
        overlapped
            `True` when the producer's `stop_seqs` entry and the consumer's `start_seqs`
            entry both exist and the consumer started before the producer stopped,
            i.e. the consumer's execution window overlapped the producer's.
            `False` when either entry is missing.
        """
        stop_seq = self.stop_seqs.get(producer_i)
        start_seq = self.start_seqs.get(consumer_i)
        return stop_seq is not None and start_seq is not None and start_seq < stop_seq

    #
    # Build phase completion
    #

    async def build_completed(self):
        """Wrap up a build phase: reset counters, flush durations and refresh tail times.

        The tail times are refreshed here as well as during dispatch,
        so that `stepup browse` shows the values of the settled graph after the build.

        Must be called after `initialize()`, whose temporary tables it relies on,
        and only when the builder has stopped, so no step is running.
        """
        self.job_counter = 0
        self.run_counter = 0
        if len(self.new_durations) > 0:
            async with self.db:
                self.db.executemany(
                    UPDATE_DURATION,
                    [
                        {"node": node, "duration": duration}
                        for node, duration in self.new_durations.items()
                    ],
                )
            self.new_durations.clear()
        async with self.db:
            self._update_meta_after()
        # Also clear the sequence numbers used to detect unfresh inputs (see ran_concurrently).
        # This is safe to do here because the builder is guaranteed to have no RUNNING steps.
        self.start_seqs.clear()
        self.stop_seqs.clear()
