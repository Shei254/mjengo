# Changelog

## 0.2.0 (2026-12-25)

A preview for Linux, WSL included. Its pilot, five jobs in a public repository set up with `/factory init`, is in
[mjengo-pilot](https://github.com/Shei254/mjengo-pilot).

**Before you update**

- An approved job no longer merges by itself. It waits at `awaiting-merge` for `/factory merge <n>`. To keep the old way, set
  `"merge": {"auto": true}` in `.factory/config.json`.
- An issue starts only when a person who can label issues added the `factory` label. One labeled by an issue template, an app or a
  workflow waits for `/factory ok <n>`.
- The `ready-for-agent` label on a spec's tickets is no longer required. To keep it, set `"labels": {"ticket_ready": "ready-for-agent"}`.
- `claude-account` in `workers.sources` is refused: the second-account worker is gone.
- `factory-init label` is now `factory-init labels`.

**Added**

- `/factory merge <n>` merges an approved job, or an escalated one whose branch the approver had read (ADR 0021).
- A merge on GitHub waits for the pull request's required checks (`merge.checks_minutes`). A red one goes back to the builder.
- The `factory` label approves an issue's text as it stood. What someone who can't label issues changes later waits for
  `/factory ok <n>` (ADR 0022).
- Prices for Claude Opus 5.6 and Sonnet 5.6, and the higher price of long prompts.

**Fixed**

- `/factory init` creates all three labels, and a missing one is made when a job first needs it.
- Without `flock`, as on macOS, `/factory init` stops and says so instead of failing every check.
- A model without a price makes a job's cost unknown, not $0.00. The Sonnet 5.5 price for cache reads is corrected.
- Looking at a job from another Claude login, or after its transcripts are gone, no longer turns its cost into $0.00.

**Changed**

- The opencode workers and the retro are marked experimental, and `/factory init` no longer asks about them.

**Removed**

- The second Claude account's worker, with `factory-task claude-wait`, `factory-task-git` and the `claude` harness.

## 0.1.0 (2026-12-23)

The first version. Its [release notes](https://github.com/Shei254/mjengo/releases/tag/v0.1.0) list its known problems.
