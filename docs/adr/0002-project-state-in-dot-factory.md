# 2. A project's settings and state live in `.factory/`

Status: accepted

## Context

The factory this was adapted from kept its settings in `factory/config.json`, its state in `factory/jobs/` and its worktrees in `.worktrees/`, all found from the script's own path. Inside a plugin the scripts live elsewhere.

## Decision

The plugin never writes outside the project except to the plugin's own cache. The project holds `.factory/config.json` (committed), `.factory/jobs/` and `.factory/worktrees/` (gitignored by the project). Scripts find the project with `git rev-parse` (the parent of the common git dir, so a job's worktree resolves to the main checkout) and the plugin's files through `${CLAUDE_PLUGIN_ROOT}`. Whatever varies between projects is a key in the config, with a default; docs/config.md lists them.

## Consequences

No script names a project, a tool or a port. A mistake in the config stops every script with a message naming the key, rather than failing in the middle of a job.
