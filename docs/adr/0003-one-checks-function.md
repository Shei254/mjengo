# 3. Checks run through one function

Status: accepted

## Context

A round's tests and the full suites are shell commands. one project ran them on a remote server through its own tool, another ran them locally behind a machine-wide queue, and other projects will want neither. The environment decides the placement: two dev servers that must not overlap are scheduled, local test runs take turns through the system-wide queue when several factories run.

## Decision

Every check goes through `run_check` in `lib/checks.py`: a command, a working directory, a time limit, a runner name, and back come an exit code, the output and the seconds. M1 had the local runner only. Milestone M3 (ADR 0015) replaced the body with runners: local through the machine-wide test queue, or remote on hosts from a machine-wide hosts file with one scheduler shared by every project's factory. `checks.runner` names the runner and any other value is refused with a message; callers kept their call.

## Consequences

The seam is real and used by the round, full and dry checks. Placement and queueing are the runner's business, never the factory's.
