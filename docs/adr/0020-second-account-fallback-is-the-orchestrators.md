# 20. The second account's tasks have a timer the orchestrator owns

Status: accepted

## Context

A second Claude account's worker is a session the user runs by hand (ADR 0010, 0018). It can be off, or out of usage. A job must
not hang on it. The foreman can't spawn agents; only the orchestrator can start a builder.

## Decision

- The foreman answers `CLAUDE <task-id>` when only the second account's tasks are left, and the orchestrator runs
  `factory-task claude-wait`: it prints `BACK <id> <state>` when a worker handed the task back, or `UNCLAIMED <id>` when nobody claimed it
  for `workers.fallback_minutes`. UNCLAIMED takes the task in the same locked step, so a late worker can't claim it while the builder builds it.
- The timer runs from when the task could first be claimed and starts again whenever a worker holds it and loses it.
- `factory-task fallback` (the foreman's own timer) leaves the second account's tasks alone when that source is listed.
- The worker's session is limited by a settings file the plugin ships (`dontAsk`; no push, no GitHub, no network tools, no process
  killing, no edit of the queue's files). The plugin never starts the session or touches the account.

## Consequences

A job waits at most the timer for a missing worker. A worker that comes back after the timer finds the task gone and takes the next one.
