# `.factory/config.json`

The project's settings, committed in the project. Every key is optional: what the file leaves out takes the default
below. Objects merge with the defaults key by key; lists and scalars replace them. A key the plugin doesn't know is
ignored. A file that is not valid JSON, or a value that can't work (a `merge_method` of `rebase-ish`, a tracker the
plugin doesn't have yet), stops every script with a message naming the key.

State is not configured: jobs live in `.factory/jobs/` and worktrees in `.factory/worktrees/`, both for the project to
gitignore. The scripts find the project by `git rev-parse` from the current directory (a job's worktree counts) and the
plugin's own files through `${CLAUDE_PLUGIN_ROOT}`. The environment variables `FACTORY_REPO` (the project's main
checkout) and `FACTORY_JOBS` (the dashboard only) override the first.

| Key | Default | Meaning |
| --- | --- | --- |
| `base_branch` | `"main"` | The branch every job starts from, catches up with and merges into. |
| `merge_method` | `"merge"` | `merge`, `squash` or `rebase`: how the PR is merged. |
| `concurrency` | `2` | Jobs in a working stage at once. A `queued`, `needs-info`, `needs-human` or finished job holds no place. |
| `max_rounds` | `3` | Build rounds per job; feedback after an escalation gives a new budget. |
| `max_tickets` | `5` | Open tickets a spec (a parent issue) may hold. |
| `tracker` | `{"type": "github"}` | Where issues and PRs live. Only `github` exists (ADR 0008); `/factory init` can record `markdown`, which the scripts refuse until M4. |
| `labels` | `{"queue": "factory", "needs_info": "factory:needs-info", "needs_human": "factory:needs-human"}` | The issue labels the factory reads and sets. |
| `routing` | `{"low": {"code": "haiku"}, "medium": {"code": "sonnet"}, "high": {"code": "sonnet"}}` | Intake's risk → the reviewers that always run, each with its model. |
| `surface_reviewers` | `{"ui": {"ux": "sonnet", "ui": "sonnet"}, "security": {"security": "opus"}}` | Intake's surfaces → the extra reviewers. Set `"ui": null` for a project with no screens (a null removes a surface). A reviewer `x` is the agent `reviewer-x`. |
| `protected_paths` | `[".factory/config.json"]` | Globs (`*` also matches `/`; a trailing `/` means everything under it). The gate fails a branch that modifies or deletes an existing file that matches. Add your check scripts. |
| `context_files` | `["AGENTS.md", "CLAUDE.md"]` | Files every agent reads first, when they exist: the project's instructions, glossary, decision records. |
| `agent_notes` | `{}` | Extra binding rules for one agent, by name: `intake`, `spec-writer`, `builder`, `reviewer-code`, `reviewer-security`, `reviewer-ux`, `reviewer-ui`, `approver`. A string each. This is where a project says what it is for, where its security hot spots are, what must always go to a human, how to look at a screen. |
| `worktree.link` | `[]` | Globs from the main checkout (for example `node_modules`, `apps/*/node_modules`) linked into each new worktree so a build there doesn't install them again. `factory-job unlink <job>` removes the links, and only them. |
| `worktree.setup` | `null` | The command the builder runs once in a fresh worktree (round 1). When null, the context files say. |
| `worktree.rules` | `[]` | Strings: the project's rules for keeping a worktree build out of shared caches (ADR 0007). Binding for the builder. |
| `queue.ignore_files` | `[]` | Globs of files a spec's `## Files` list may name without making jobs wait for each other (a changelog, a glossary). |
| `checks.runner` | `"local"` | Where checks run. Only `local` exists: bash, in the job's worktree, on this machine (ADR 0003). `/factory init` can record `remote` (with `hosts`), which the scripts refuse until M3. |
| `checks.round.targets` | `[]` | The tests a change touches. A list of `{"name", "match": [globs], "command", "timeout_minutes"?}`. A target runs when a changed file matches; `{files}` in the command is the matching changed files that still exist, quoted. Changed files no target matches are listed as covered only by the full run. With no targets, the full suites stand in. |
| `checks.round.timeout_minutes` | `90` | Per command, unless the target says. |
| `checks.round.parallel` | `false` | Run the matching targets side by side. |
| `checks.full.commands` | `[]` | Every suite: a list of `{"name", "command", "timeout_minutes"?}`. All run even when one fails. Results are kept by content (ADR 0004). |
| `checks.full.timeout_minutes` | `180` | Per command, unless the suite says. |
| `checks.full.parallel` | `false` | Run the suites side by side. |
| `hosts` | `[]` | ssh host names of remote dev servers. Recorded by `/factory init`; runners that use them arrive in M3. |
| `screens` | `{"command": null, "reference": null, "sizes": [1280, 360]}` | The project's screenshot command, an optional reference design (a folder or file the builder compares screens with), and the widths to save. Used from M5; `/factory init` records them. |
| `workers.sources` | `["claude"]` | Who builds. Only Claude exists until the add-ons (ADR 0010); with Claude alone, a queued job writes its `plan.md` while it waits. |
| `sync.max_attempts` | `3` | How many times a merge's catch-up runs again because the base moved meanwhile, before the job goes to a human. |
| `repeats.patterns` | `[]` | Extra regular expressions that match a line naming a failing test, with a named group `id` (or `file` and `name`), so "the same test failed twice" works for the project's test tool. Gradle, Vitest/Jest, Playwright, pytest and Go are built in. |
| `repeats.transient` | `[]` | Extra regular expressions for lines that mean the run never reached the tests (a host down, a queue timeout). Such a run never counts as the same failure. |
| `ports.base`, `ports.step` | `6100`, `10` | Agents that start a dev server get `base + step·n` (n is the job's number), one more for the UX reviewer, two for the UI reviewer. |
| `dashboard.port` | `8010` | `factory-dashboard`'s port. |
| `prices_usd_per_mtok` | the Claude 5.5 prices | Per model: `input`, `output`, `cache_write_5m`, `cache_write_1h`, `cache_read`, in dollars per million tokens. A model with no price counts as free and is listed in the job's `unpriced_models`. |

## The spec's `## Files` section

`spec.md` ends with a `## Files` section: one backtick-quoted path per bullet, for every file the job changes, adds or
deletes. `factory-job advance <job> build` compares it with the spec of every job at build, gate, review, approve or
merging, and refuses when they share a path (not one of `queue.ignore_files`); the job goes to `queued` until that
job ends. A spec without the section names no files and never waits. A job also holds the files it has really changed: the
check uses the union of its spec's list and `git diff` of its branch against the merge base with the base branch, run
in its worktree (committed, uncommitted and new files), so a builder that strays beyond its spec still holds those
files. With Claude as the only worker source, a queued job's plan (`plan.md`: the approach, the order of the changes,
the tests) is written while it waits, so it builds the moment its files are free.

## Example

`examples/config.json` in the plugin is a small, complete one. A project with a Gradle back end and a pnpm front end
might set:

```json
{
  "base_branch": "master",
  "checks": {
    "round": {
      "targets": [
        {"name": "back end", "match": ["backend/**"], "command": "cd backend && ./gradlew test"},
        {"name": "front end", "match": ["frontend/src/**"],
         "command": "cd frontend && pnpm typecheck && pnpm vitest related --run --passWithNoTests {files}"}
      ]
    },
    "full": {"commands": [
      {"name": "back end", "command": "cd backend && ./gradlew test"},
      {"name": "front end", "command": "cd frontend && pnpm typecheck && pnpm test"}
    ]}
  },
  "worktree": {"link": ["frontend/node_modules"]}
}
```
