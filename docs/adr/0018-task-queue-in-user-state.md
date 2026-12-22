# 18. The worker task queue lives in the user's state, behind one lock

Status: accepted

## Context

ADR 0010 makes worker sources add-ons. They need a queue that several worker sessions, started by hand and sharing
nothing but the machine, can claim from without taking one task twice, and that notices a worker that died. The
queue must work for a project that never asked for it as little as possible: nothing changes unless the settings list
a worker source.

## Decision

- The queue is plain files under `~/.local/state/mjengo/tasks` (`$MJENGO_STATE`), next to the host scheduler's, not in the
  project: workers of different projects share one machine and one account's rate limits, and a task's state must
  survive a job's worktree being deleted. Each task knows its project; `factory-task` only offers a project's own tasks.
- Every change takes one `flock` on `queue.lock` and rewrites a task whole by renaming a temporary file, so a crash leaves a
  task as it was. The lock is the kernel's: it is dropped when the process ends.
- A claim is a lease with a random token that every later call must show. A lease that runs out, or a claim over its
  time limit, is taken back by whoever next touches the queue; there is no daemon. The old holder finds out from the
  next call (`STOP`, exit 3).
- Order and holds are computed, not stored: tasks of one job that allow overlapping paths run in the order they were
  added; a task whose files another job holds names that job and waits until it ends. Both are read from the task
  files at every claim, so they can't go stale.
- The ledger is an append-only file of attempts and verdicts. Ranking slots, a failing model's lost slots, a resting
  worker and a rate-limited model are all derived from it; nothing else keeps that state.
- The same normalised failure twice in a row, hangs included, blocks a task for the foreman. Retrying a task that
  fails identically only spends the free models' quota.
- Everything that comes from outside (a task name, a title, a path, a worker name, a brief) is checked or cleaned
  before it reaches a file name or a path, and a brief is never run.
- The plugin never starts a worker. The user pastes a prompt into their own session (docs/workers.md).

## Consequences

Two workers can race and exactly one wins. A task is never lost to a crash, only delayed by a lease. A user who turns
the add-on off leaves files in `~/.local/state/mjengo/tasks` that nothing reads. The queue is as trustworthy as the
user account's file permissions; it isn't a boundary between users.
