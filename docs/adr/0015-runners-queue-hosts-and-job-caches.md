# 15. Runners: a content-keyed cache, a machine-wide queue, hosts with slots, caches per job

Status: accepted

## Context

Checks are the slow part of a job, and a machine runs several projects' factories and many agents at once. Three things went
wrong without a shared policy: the same content was tested over and over (the builder, the gate, the full run), two heavy runs
started together and starved each other, and a job's build wrote into caches shared with the user and other jobs.

## Decision

- `run_check` (ADR 0003) is the one interface: a named check kind (unit, typecheck, lint, e2e or a targeted command) on a
  worktree's exact content returns an exit code, a log and an artifacts folder. The runner is `checks.runner`: local or remote.
- A content key (a hash of the command and every tracked and untracked-not-ignored file, as the worktree is) caches results
  per project. A green result is never run again. A red one is kept too, because the same content fails the same way, until
  a fresh run is asked for (`--fresh`, `MJENGO_FRESH=1`) or the ignored files it can depend on (installed dependencies,
  generated code, build output) change, which the key itself can't see. Runs that never reached the tests (queue gave up, host down, timeout) are not kept. This
  extends ADR 0004 from whole suites to single commands, and replaces its "a red result is never kept".
- Local runs of the heavy and e2e kinds take their turn in a machine-wide flock queue (`test-queue`, shipped in `bin/`; it gives up with
  exit 75). An installed script of that name with the same lock file is used in preference, so factory runs and
  other sessions share one queue whichever script they call.
- A run waits for its turn, in the queue or for a host's slot, up to `checks.wait_minutes`, 12 hours by default. One that never gets it is no verdict (exit 75
  from the check scripts, the gate, the full run and the merge): the job keeps its stage and its round. Until 0.5.0 a run gave up after 30 minutes
  and that counted as a failure, so a busy machine used up rounds and stopped jobs whose code was fine. The long limit is only there so that a run that
  hangs in the queue is heard of in the end.
- Remote hosts are listed once per machine (`~/.config/mjengo/hosts.json`) with slots per kind (light, heavy, e2e). One
  scheduler per machine (ADR 0011) places runs: a slot is an flock the kernel drops when its holder dies, so there is no
  state to go stale. Files are sent with rsync over ssh as they are (tracked plus untracked-not-ignored), the command runs in a
  per-run folder, the log streams back, artifacts are fetched, the folder is removed. The command is tied to the connection
  (no terminal: a host-side wrapper kills its session when the connection's input ends; `CI=1`, `NO_COLOR=1`) and runs under a per-slot flock on the host, so a run whose local side died neither lingers nor overlaps the
  next run of its slot; stale run folders are swept. ssh and rsync get argument lists; the
  only shell text is the configured command, quoted for the one remote line that carries it. Unreachable hosts are skipped and
  reported.
- Per-job build environments are declared per ecosystem in `worktree.isolate` (maven, npm/pnpm/yarn, gradle) and set up when
  the worktree is created; init proposes them from what it detects. They replace linking the main checkout's dependency
  folders for node, extend ADR 0007, and are removed when the job ends.

## Consequences

A rerun after an unrelated failure costs nothing and a red result is not silently retried; `--fresh` is the way to retry.
Remote hosts must have the project's tools, rsync, GNU timeout and flock. A host's runs are only as isolated as its own working
folders: two runs never share a folder.
