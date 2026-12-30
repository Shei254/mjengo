# mjengo

A software factory for [Claude Code](https://code.claude.com). Label an issue `factory`, run `/factory run`, and a
team of agents takes it through **intake → spec → build → gate → review → full run → approval** to a pull request
that every check and reviewer agrees on, or comes to you with one question when they don't. It merges that pull request
by itself if you let it, except for the parts of your project you hold back. One PR per issue; up to `concurrency` jobs at once, each in its own git worktree.

- **Intake** (Opus) decides whether the issue is worth building and at what scope.
- **Researcher** (Sonnet) runs only when one of the others lacks a fact from outside the project, such as what an API returns. It
  gets the question, never your code, and answers with an official source ([docs/research.md](docs/research.md)).
- **Spec-writer** (Opus) writes testable acceptance criteria and the list of files the job will change.
- **Builder** (Sonnet) writes the code test-first and opens the draft PR.
- **Gate** (a script) runs the tests the change touches. A red build never reaches a reviewer.
- **Reviewers** (code, security, UX, UI; chosen by the issue's risk) run in parallel.
- **Full run** (a script) runs every suite once the reviews pass, on the branch merged with the latest base.
- **Approver** (Opus) approves, or escalates to you. An approved job waits for your `/factory merge`, unless [auto-merge](#who-merges) is on.

Everything that differs between projects (the base branch, labels, check commands, which files a test covers,
what the agents should read first) is read from the project's `.factory/config.json`. Nothing in the plugin names a
language, a build tool or a host. [docs/config.md](docs/config.md) lists every setting.

It is derived from the [software factory of zazencodes](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2)
and adapted from two projects that run it; see [NOTICE](NOTICE). GPL-3.0.

## Status

**0.12.0 is a preview, for Linux (WSL included).** Read what it built, before you merge it or, with auto-merge, soon after. [CHANGELOG.md](CHANGELOG.md) says what
changed since 0.1.0, and [mjengo-pilot](https://github.com/Shei254/mjengo-pilot) shows the jobs that tested it.

| | |
| --- | --- |
| In it | GitHub Issues or markdown files as the ticket tracker; pull requests on GitHub, or a merge into the local base; checks on this machine or on ssh hosts; reviews that look at screenshots; [research](docs/research.md) of outside facts (one pilot job so far, asked for by intake) |
| Experimental, off | the [opencode workers](docs/workers.md) and the [retro](docs/retro.md), which proposes fixes for what keeps costing jobs a round. The workers have built one small job in the pilot; `/factory init` asks about them, and no is the default. The retro has built none and isn't offered |
| Not in it | macOS, GitHub merge queues, code hosts other than GitHub |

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

`/factory init`, once per repository, reads the repository (package.json and workspaces, pom.xml and gradle files, Makefile, pyproject, go.mod, Cargo.toml, CI workflows, AGENTS.md or CLAUDE.md, an older factory/ folder), proposes an answer for every setting with its evidence, asks you to confirm or change each (who merges and what always waits for you are among them, and whether cheaper models in opencode may build parts of a job), writes `.factory/config.json`, adds the `.gitignore` lines, creates the issue labels if you agree, offers to put open issues in the queue and to have Claude label the tickets it writes from then on, and ends by running each check command once on the base branch. By hand, the same is:

1. Copy [examples/config.json](examples/config.json) to `.factory/config.json` in your project, and fill in
   `base_branch` and the `checks` (see [docs/config.md](docs/config.md)). Commit it on the base branch.
2. Add these lines to the project's `.gitignore`:
   ```
   .factory/jobs/
   .factory/worktrees/
   ```
3. With GitHub Issues, create the labels: `factory-init labels` makes `factory`, `factory:needs-info` and
   `factory:needs-human` (or the names your config gives). With markdown issues there is nothing to create; add issues with
   `factory-issue create` (docs/config.md, "Trackers and code hosts").
4. Put the label on the issues to build. `factory-init tickets` lists the ones that may carry it and why the others may not, and
   `factory-init ticket-rule --write` adds the rule that has Claude label new tickets to your AGENTS.md or CLAUDE.md.

In a project that is already set up, `/factory init tickets` does only this last step.

## Run it

```
/factory run          every open issue labeled "factory", concurrency at a time
/factory run 42       one issue
/factory merge 42     merge an approved job: catch up with the base, run every suite, merge exactly that commit
/factory ok 42        approve issue 42's text again, after someone who can't label issues changed it
/factory <anything>   ask about a job, give feedback on an escalated one, or describe a new feature
```

The plugin names its skill `factory`; Claude Code may list it as `/mjengo:factory`.

### Who merges

`/factory init` asks, and suggests auto-merge: the factory merges what every suite, every reviewer, the approver and every check on the pull
request pass. These still wait for your `/factory merge <n>`, enforced by a script and not by an agent's judgement:

- a change to a path in `merge.held_paths`. Init proposes migrations, sign-in, money and deploy files; add what costs most when it is wrong
- every job while CI on the base branch is red
- a job whose checks on the pull request were cancelled or never finished

Without auto-merge, which is also what a config that doesn't mention it means, every job waits for you. [docs/config.md](docs/config.md) has the settings.

### Watch it

`factory-dashboard` serves a page on http://127.0.0.1:8010 (`dashboard.port` changes the port). It shows what needs you, where
each job stands, and what is up next. A job's own page tells what happened in it, who worked when and what it cost.

![The dashboard: a job to merge, a job whose three questions are answered on the page, and each job as a row of eight steps from intake to merge](docs/dashboard.png)

When a job has a question, you answer it there: each has its choices, the one the agent recommends and why, and a box for your own words. If a Claude
session is running the factory, it picks the answers up by itself. Otherwise they wait for your next `/factory run`. When your answers change nothing, the job is
ready to merge without another build. The merge itself stays a command that you type: `/factory merge <n>`.

The Tests view shows what runs and waits, by machine (tests that your own scripts start elsewhere need `dashboard.remote_runs`), marks a run that is slow against its own history or may hang, and lists the
slowest checks and test files.

![The Tests view: a run past its usual time marked slow, the worker tasks that wait and what for, and the slowest checks](docs/dashboard-tests.png)

The Causes view shows why jobs lost rounds and what came back in a second job. When a full run fails, the factory runs the failed suite again, and then on the base, so a
flaky test or a broken base costs a job no round ([docs/causes.md](docs/causes.md)).

On a public repository anyone can open an issue, so the `factory` label approves its text only as it stood when you added the
label. If someone who can't label issues edits it or comments on their own issue later, the factory waits until you have read it.

A job's state is plain files under `.factory/jobs/<job-id>/` (the issue, intake's decision, the spec, the build notes,
each round's gate and reviews, the approver's decision), so you can read, resume or restart anything by hand.

## What is in the box

| Path | |
| --- | --- |
| `skills/factory/SKILL.md` | the orchestrator: every step, in order |
| `agents/` | intake, spec-writer, builder, foreman (with the worker add-on), reviewer-code, reviewer-security, reviewer-ux, reviewer-ui, approver |
| `bin/` | `factory-job` (the only writer of job state), `factory-init` (what `/factory init` runs), `factory-gate`, `factory-route`, `factory-round-checks`, `factory-full-checks`, `factory-task-check`, `factory-task` (the worker add-on's queue), `factory-retro` (the retro add-on's proposals, guard and log), `factory-issue`, `factory-wait` (how an agent waits for a run in the background), `factory-metrics`, `factory-causes` (why jobs lose rounds), `factory-dashboard` |
| `hooks/hooks.json` | the builder's stop hook: it can't stop on a red build |
| `lib/` | the shared Python modules: settings, the checks seam, the ticket tracker and code-host seams |
| `GLOSSARY.md` | the words this project uses, and where they differ from the companion's software-factory vocabulary |
| `docs/adr/` | why it is built this way |
| `docs/companions.md` | the optional companion plugin |
| `docs/causes.md`, `docs/self-improvement.md` | whose failure a red run is and what comes back; the research behind it |
| `docs/workers.md` | the worker add-on (experimental): queue, ranking, guards, the opencode prompt |
| `docs/retro.md` | the retro add-on (experimental) |
| `workers/`, `examples/opencode-agents.json`, `examples/ranking.json`, `examples/start-workers.sh` | the worker playbook and brief template, the prompt, and the opencode config, ranking and start script `/factory init` fills in |

## Develop it

```
python3 -m pytest -q
```

No app is needed: the tests build throwaway git repositories. CI runs the same on every push.
