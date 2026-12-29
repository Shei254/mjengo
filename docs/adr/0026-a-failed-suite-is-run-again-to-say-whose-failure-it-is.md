# 26. A failed suite is run again to say whose failure it is

Status: accepted

## Context

Every failed full run started another round. In RuleTap's first nine merged jobs, nine full or merge runs failed, and by the build notes eight of them were not
the change's fault: flaky tests, a loaded server, a test that fails at certain hours. The foreman used those rounds to report that no code had to change.
`--fresh` existed, but using it was up to an agent, and an agent's "it was only load" is also the easiest excuse for a real bug.

## Decision

- **Runs decide, not words.** When a suite of a full or merge run fails, the script runs it again on the same code, and when it fails again, on the base in a
  worktree of its own. That gives one of four verdicts: `intermittent`, `broken` (on the base too), `job`, or `timeout` (out of time twice).
- **A failing test in a file the job changed is always the job's**, without another run: a job can add a flaky test itself.
- **Only the job's own failure costs it a round.** An intermittent failure counts as passed after one passing rerun, and the approver is told which test it was. A
  broken base or two timeouts pause the job: it keeps its stage and round, gives up its place, and nothing merges. It goes on when the base moves, or when a person says so.
- **Reruns come after every suite has ended, one at a time**, because a second run beside the others would fail of the same load. They ignore kept results, and
  set `MJENGO_FRESH=1` for a project's script that keeps results of its own.
- `checks.full.rerun: false` turns it off.

## Considered Options

- **An AI judge reads the logs.** A second opinion, but still an opinion.
- **Two passing reruns in a row.** Safer against rare bugs, but another half hour each time on a suite like RuleTap's.
- **Run only the failed test file again.** Much faster, but it hides failures that only show under load.

## Consequences

A rare real bug, such as a race the job put in application code, can pass the second time and merge. The approver sees the failure, and the same test failing in another
job shows up as a repeated cause (ADR 0027).

A real failure takes up to two more runs of that suite before the job goes back.

The rule about changed files needs the failing test's name in the suite's output. Where it isn't there, the verdict comes from the runs alone and says that no test was named.
