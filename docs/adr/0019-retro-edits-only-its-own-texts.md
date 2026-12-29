# 19. The retro edits the factory's worker texts, never its guardrails, and undoes itself

Status: accepted, to be replaced by ADR 0026. This is the retro that runs until that one is built

## Context

A factory that never learns repeats its mistakes: a brief that lacks a fact, a rule a model keeps breaking. A retro agent can
see those causes in a job's rounds and the worker ledger. But an agent that edits the rules it is judged by can loosen them, and
a change that helps one job may hurt the next ones.

## Decision

- The retro is an add-on, off unless `retro.enabled`. Off, it spawns nothing and writes nothing.
- It changes only the project's own copies of the worker texts and ranking (`.factory/workers/`) and its log (`.factory/retro/`).
  `factory-retro guard` enforces that from the diff, not from the agent's promise: code, tests, the config, protected paths, the
  plugin's scripts, agents and skill, and any change that raises a limit, adds a model or gives it more slots are refused and
  become drafts for the user.
- A change is a small PR (a local commit without a code host) through the project's checks. The retro never merges it.
- Every change is logged with the metric it should improve. After `retro.window` merged jobs the numbers decide: worse, and the
  retro reverts the change and never proposes that topic again; not worse, and it is kept.

## Consequences

The retro can't weaken the factory, only sharpen what workers are told. It may be slow to learn: it needs several jobs to judge a
change, and noise in the numbers can undo a good change (the 10% margin and the window are the damping). Improving the plugin's
own agents is left to the user, as drafts.
