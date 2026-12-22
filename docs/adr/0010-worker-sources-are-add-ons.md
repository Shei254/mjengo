# 10. Extra coding workers are add-ons, not the core

Status: accepted

## Context

The reference factory adds a task queue, a foreman agent and opencode workers on free models, plus a second Claude account for harder tasks, a ledger and a retro. They depend on a task tool and on the user's own accounts.

## Decision

The core has one builder agent and no worker queue. Worker sources (opencode, a second Claude account), the foreman, the ledger, the hang and repeat guards and the retro arrive in milestone M6 as add-ons that plug in between the spec and the gate; the job state machine does not change.

## Consequences

The core runs on a machine with nothing but Claude Code, git, gh and python.
