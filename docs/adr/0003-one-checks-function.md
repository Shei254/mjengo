# 3. Checks run through one function

Status: accepted

## Context

A round's tests and the full suites are shell commands. RuleTap ran them on a remote server through its own tool, wheels_and_rides ran them locally behind a machine-wide queue, and other projects will want neither. The environment decides the placement: two dev servers that must not overlap are scheduled, local test runs take turns through the system-wide queue when several factories run.

## Decision

Every check goes through `run_check` in `lib/checks.py`: a command, a working directory, a time limit, a runner name, and back come an exit code, the output and the seconds. M1 has the local runner only: the command runs in the job's worktree with bash. `checks.runner` names the runner and any other value is refused with a message. Milestone M3 replaces the body with runners (local through the test queue, remote hosts from a machine-wide hosts file with one scheduler shared by every project's factory); callers keep their call.

## Consequences

The seam is real and used by the round and full checks, and no stub pretends a remote runner works. Placement and queueing are the runner's business, never the factory's.
