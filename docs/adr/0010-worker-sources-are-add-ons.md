# 10. Extra coding workers are add-ons, not the core

Status: accepted

## Context

The reference factory adds a task queue, a foreman agent and opencode workers on free models, plus a second Claude account for harder tasks, a ledger and a retro. They depend on a task tool and on the user's own accounts.

## Decision

The core has one builder agent and no worker queue. Worker sources (opencode, a second Claude account), the foreman, the ledger, the hang and repeat guards and the retro arrive in milestone M6 as add-ons that plug in between the spec and the gate; the job state machine does not change.

## Consequences

The core runs on a machine with nothing but Claude Code, git, gh and python.

## Update, 0.2.0

The second Claude account's worker is gone, with its settings file, its prompt and its timer (ADR 0020 described the timer).
No project had run it, and Claude Code's documentation says plan limits assume ordinary, individual usage, so a published plugin
shouldn't carry instructions for a second account without asking Anthropic first. Git keeps the code. The opencode workers and the retro stay, marked experimental, and `/factory init` doesn't offer them.

## Update, 0.2.2

`/factory init` asks about the opencode workers now, with no as the default. Until then nobody met the add-on without reading its docs,
and setting it up meant copying four files by hand. The question says what it costs and where the code goes, because a provider that
trains on it can't be told to forget it. mjengo keeps its own dated notes on that and calls a model it doesn't know "unknown". It
still never starts a worker. The retro stays out of the questions.
