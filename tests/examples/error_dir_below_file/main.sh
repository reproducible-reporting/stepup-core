#!/usr/bin/env -S bash -x
source ../example.rc

# The test harness exports STEPUP_DEBUG=1 for every example,
# which turns the `PathError` of `amend()` into an `RPCError` with the traceback of the director.
unset STEPUP_DEBUG

# The regular file `sub` exists where the steps need a directory.
# With --keep-going, each of these steps fails on its own, while the director carries on.
sb -j 1 -w -k & # > current_stdout.txt &
PID=$!

# Get the graph after completion of the pending steps.
stepup wait
stepup graph current_graph
stepup join

# Wait for background processes, if any.
set +e; wait $PID; RETURNCODE=$?; set -e
[[ "${RETURNCODE}" -eq "${RETURN_CODE_FAILED}" ]] || exit 1

# Check files that are expected to be present and/or missing.
[[ -f plan.py ]] || exit 1
[[ -f sub ]] || exit 1
grep -q "Could not create the directory sub: Not a directory: sub" .stepup/fail.log
grep -q "Could not create the directory sub/work: Not a directory: sub" .stepup/fail.log
[[ $(grep -c "Could not create the directory sub/deeper: Not a directory: sub" \
    .stepup/fail.log) -eq 2 ]] || exit 1
grep -q "PathError" .stepup/fail.log
grep -q "RPCError" .stepup/fail.log && exit 1
exit 0
