# mjengo

A software factory for [Claude Code](https://code.claude.com). Label an issue `factory`, run `/factory run`, and a
team of agents takes it through **intake → spec → build → gate → review → full run → approval** to a pull request
that every check and reviewer agrees on, ready for you to merge, or comes to you with one question when they don't. It can
merge by itself too, once you turn that on. One PR per issue; up to `concurrency` jobs at once, each in its own git worktree.

- **Intake** (Opus) decides whether the issue is worth building and at what scope.
- **Spec-writer** (Opus) writes testable acceptance criteria and the list of files the job will change.
- **Builder** (Sonnet) writes the code test-first and opens the draft PR.
- **Gate** (a script) runs the tests the change touches. A red build never reaches a reviewer.
- **Reviewers** (code, security, UX, UI; chosen by the issue's risk) run in parallel.
- **Full run** (a script) runs every suite once the reviews pass, on the branch merged with the latest base.
- **Approver** (Opus) approves, or escalates to you. An approved job waits for your `/factory merge`, unless `merge.auto` is on.

Everything that differs between projects (the base branch, labels, check commands, which files a test covers,
what the agents should read first) is read from the project's `.factory/config.json`. Nothing in the plugin names a
language, a build tool or a host. [docs/config.md](docs/config.md) lists every setting.

It is derived from the [software factory of zazencodes](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2)
and adapted from two projects that run it; see [NOTICE](NOTICE). GPL-3.0.

## Status

> **Preview, for Linux (WSL included).** `0.1.0` has known problems, fixed in the coming `0.2.0`:
> - An approved pull request is merged with no person looking, and no setting turns that off.
> - It does not wait for the repository's required GitHub checks before it merges.
> - `/factory init` creates only the `factory` label. Create `factory:needs-info` and `factory:needs-human` yourself
>   ([below](#set-a-project-up)), or the first job that needs them fails.
> - The issue's text is read when the job starts, so on a public repository its author can change it after you label it.
> - Checks fail on macOS, which has no `flock`.
> - Costs show as $0.00 for the Claude 5.6 models.

Milestones M0 (this skeleton), M1 (the core), M1b (waiting jobs judged by real changes), M2 (`/factory init`) and M3
(runners) and M4 (trackers: GitHub Issues or markdown files, and a local merge when there is no GitHub remote) and M4b (companion skills) are done. and M5 (looking at screens: the builder saves the screens a spec names, paired with a reference design, and the UI review runs only when the project has a screenshot command) are done. M6 (add-ons, all off unless the settings turn them on) is done: the opencode worker add-on (a task queue with a ledger, model ranking and hang and repeat guards, the foreman agent, the worker prompt; `workers.sources` lists `opencode`, [docs/workers.md](docs/workers.md)), the second Claude account's worker with its settings file and a fallback to the main session's builder when nobody claims a task, and the retro that improves the worker texts after each merge and undoes itself when the numbers get worse (`retro.enabled`, [docs/retro.md](docs/retro.md)). The opencode and second-account workers are an add-on that has not yet been run in a real project. Today:
GitHub Issues or markdown files as the ticket tracker; checks run on this machine behind a machine-wide queue, or on ssh hosts shared by every
project's factory; the same content is never tested twice; each job can have its own build caches
([docs/config.md](docs/config.md), "Runners").

## Requirements

- Linux, WSL included. The checks run behind `flock` (util-linux); macOS has none and is not supported yet.
- Claude Code with plugin support (`bin/` on the Bash PATH needs a recent version), run from the project's root.
- `git` 2.34 or newer, `python3` 3.10 or newer (standard library only), and `bash`.
- The [GitHub CLI](https://cli.github.com) `gh`, signed in with write access to the project's repository, and a
  GitHub remote called `origin`. Sub-issues (a spec with tickets) use GitHub's sub-issue and blocked-by fields.
- A project whose checks can run from the command line, and a `.factory/config.json` that says how.

## Install

```
/plugin marketplace add Shei254/mjengo
/plugin install mjengo
```

On Claude Code 2.1.275 or later it is one step: `/plugin install mjengo --marketplace Shei254/mjengo`.

These commands are the way to install it. A project can turn the plugin on in its `.claude/settings.json`, but that
does not install it, and Claude Code may not prompt you to.

## Companion skills

mjengo works alone. It can also use the [mattpocock/skills](https://github.com/mattpocock/skills) plugin (MIT) when it is
installed: the builder then uses its TDD and bug-diagnosis skills and the code reviewer its review and design skills. `/factory init` offers to install it and asks first. It
is a dependency, never copied; what it adds, how to install it and the commit mjengo was tested with are in
[docs/companions.md](docs/companions.md).

## Set a project up

`/factory init`, once per repository, reads the repository (package.json and workspaces, pom.xml and gradle files, Makefile, pyproject, go.mod, Cargo.toml, CI workflows, AGENTS.md or CLAUDE.md, an older factory/ folder), proposes an answer for every setting with its evidence, asks you to confirm or change each, writes `.factory/config.json`, adds the `.gitignore` lines, creates the issue labels if you agree, and ends by running each check command once on the base branch. By hand, the same is:

1. Copy [examples/config.json](examples/config.json) to `.factory/config.json` in your project, and fill in
   `base_branch` and the `checks` (see [docs/config.md](docs/config.md)). Commit it.
2. Add these lines to the project's `.gitignore`:
   ```
   .factory/jobs/
   .factory/worktrees/
   ```
3. With GitHub Issues, create the labels: `factory-init labels` makes `factory`, `factory:needs-info` and
   `factory:needs-human` (or the names your config gives). With markdown issues there is nothing to create; add issues with
   `factory-issue create` (docs/config.md, "Trackers and code hosts").

## Run it

```
/factory run          every open issue labeled "factory", concurrency at a time
/factory run 42       one issue
/factory merge 42     merge an approved job: catch up with the base, run every suite, merge exactly that commit
/factory ok 42        approve issue 42's text again, after someone who can't label issues changed it
/factory <anything>   ask about a job, give feedback on an escalated one, or describe a new feature
```

The plugin names its skill `factory`; Claude Code may list it as `/mjengo:factory`. Watch it with
`factory-dashboard` (read-only, on port 8010 unless `dashboard.port` says otherwise).

On a public repository anyone can open an issue, so the `factory` label approves its text only as it stood when you added the
label. If someone who can't label issues edits it or comments on their own issue later, the factory waits until you have read it.

A job's state is plain files under `.factory/jobs/<job-id>/` (the issue, intake's decision, the spec, the build notes,
each round's gate and reviews, the approver's decision), so you can read, resume or restart anything by hand.

## What is in the box

| Path | |
| --- | --- |
| `skills/factory/SKILL.md` | the orchestrator: every step, in order |
| `agents/` | intake, spec-writer, builder, foreman (with the worker add-on), reviewer-code, reviewer-security, reviewer-ux, reviewer-ui, approver |
| `bin/` | `factory-job` (the only writer of job state), `factory-init` (what `/factory init` runs), `factory-gate`, `factory-route`, `factory-round-checks`, `factory-full-checks`, `factory-task-check`, `factory-task` (the worker add-on's queue), `factory-retro` (the retro add-on's inputs, guard and log), `factory-issue`, `factory-metrics`, `factory-dashboard` |
| `hooks/hooks.json` | the builder's stop hook: it can't stop on a red build |
| `lib/` | the shared Python modules: settings, the checks seam, the ticket tracker and code-host seams |
| `GLOSSARY.md` | the words this project uses, and where they differ from the companion's software-factory vocabulary |
| `docs/adr/` | why it is built this way |
| `docs/companions.md` | the optional companion plugin |
| `docs/workers.md` | the worker add-ons: queue, ranking, guards, the opencode prompt, the second Claude account |
| `docs/retro.md` | the retro add-on |
| `workers/`, `examples/opencode-agents.json`, `examples/ranking.json` | the worker playbook and brief template, the prompt, an opencode config and a ranking to copy |

## Develop it

```
python3 -m pytest -q
```

No app is needed: the tests build throwaway git repositories. CI runs the same on every push.
