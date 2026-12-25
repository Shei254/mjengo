# 21. A person merges by default, and a merge waits for the host's required checks

Status: accepted

## Context

The factory's first promise was a pull request that merges itself. Someone who has just installed it has no reason yet to trust
it with their main branch, and until 0.2.0 no setting turned that off. It also merged right after the push, so on a repository
with required checks GitHub refused every merge and every job ended with a human.

## Decision

- `merge.auto` says who merges, and is off unless the project turns it on. `/factory init` asks.
- Off, an approved job goes to its own stage, `awaiting-merge`. It gives up its place, so other work goes on, and keeps its
  files, so nothing is built on top of what is about to change.
- `/factory merge <n>` is the person's merge. It is the same path as the automatic one: catch up, every suite, merge bound to
  the tested commit. It is the only merge a project without a code host has, and it also takes an escalated job when the
  approver had read the branch. Merging on GitHub works too, without the last run.
- Every merge on GitHub waits for the checks the repository requires, by asking GitHub whether the PR may merge. A red one is
  the builder's, like a failing suite. A required review, a cancelled check or `merge.checks_minutes` running out is a person's.

## Considered Options

- **Automatic by default, with a setting to turn it off.** It keeps the headline, but the first surprise costs a main branch.
- **GitHub's own auto-merge** (`gh pr merge --auto`). It must be allowed in the repository's settings, and it merges whatever
  the base has become by then, not the commit the suites passed on.
- **The name `ready`** for the stage. A worker task that can be claimed and a PR that is not a draft are both already "ready".

## Consequences

A job may wait days for its person, and jobs that share its files wait with it. A merge queue isn't supported: GitHub takes the
merge, the job goes to a human, and `factory-job queue` finishes it once the PR has landed.
