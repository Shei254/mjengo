# `.factory/config.json`

The project's settings, committed in the project. Every key is optional: what the file leaves out takes the default
below. Objects merge with the defaults key by key; lists and scalars replace them. A key the plugin doesn't know is
ignored, except in `merge`, where it stops every script: a misspelled `held_paths` would hold nothing. A file that is not valid JSON, or a value that can't work (a `merge_method` of `rebase-ish`, a tracker the
plugin doesn't have), stops every script with a message naming the key.

State is not configured: jobs live in `.factory/jobs/` and worktrees in `.factory/worktrees/`, both for the project to
gitignore. The scripts find the project by `git rev-parse` from the current directory (a job's worktree counts) and the
plugin's own files through `${CLAUDE_PLUGIN_ROOT}`. The environment variables `FACTORY_REPO` (the project's main
checkout) and `FACTORY_JOBS` (the dashboard only) override the first.

| Key | Default | Meaning |
| --- | --- | --- |
| `base_branch` | `"main"` | The branch every job starts from, catches up with and merges into. |
| `merge_method` | `"merge"` | `merge`, `squash` or `rebase`: how the PR is merged. |
| `merge.auto` | `false` | Who merges an approved job. `false`: it waits at `awaiting-merge` for a person's `/factory merge <n>`. `true`: the factory merges it with nobody looking, except in the cases under "Auto-merge" below. `/factory init` suggests `true` and writes your answer. |
| `merge.held_paths` | `[]` | Globs, read as in `protected_paths`; a folder needs no slash here. With `merge.auto`, a job whose branch adds, changes, moves or deletes a file that matches still waits for a person. `.factory/config.json` always counts as one. |
| `merge.checks_minutes` | `60` | How long a merge waits for the PR's GitHub checks: the required ones when a person merges, every one when the factory does. A red one sends the job back to the builder. A review the repository requires, or a required check that doesn't finish in time, sends it to a human. |
| `concurrency` | `2` | Jobs in a working stage at once. A `queued`, `needs-info`, `needs-human`, `awaiting-merge` or finished job holds no place. |
| `max_rounds` | `3` | Build rounds per job; feedback after an escalation gives a new budget. |
| `max_tickets` | `5` | Open tickets a spec (a parent issue) may hold. |
| `tracker` | `{"type": "github"}` | Where issues live: `github` (the `gh` CLI) or `markdown` (files in `.factory/issues/`, see "Trackers and code hosts"). |
| `code_host` | `{"type": "auto"}` | Where a job's branch becomes a change: `github` (draft PR, merged through `gh`), `none` (no PR: the branch is merged into the local base after approval), or `auto`: `github` when `origin` is a GitHub URL, else `none`. |
| `labels` | `{"queue": "factory", "needs_info": "factory:needs-info", "needs_human": "factory:needs-human", "ticket_ready": null}` | The issue labels the factory reads and sets; `factory-init labels` creates them on GitHub. With `ticket_ready` set to a label (for example `"ready-for-agent"`), a spec starts only when each of its open tickets carries it; `null` asks for nothing beyond the spec's own label. |
| `routing` | `{"low": {"code": "haiku"}, "medium": {"code": "sonnet"}, "high": {"code": "sonnet"}}` | Intake's risk → the reviewers that always run, each with its model. |
| `surface_reviewers` | `{"ui": {"ux": "sonnet", "ui": "sonnet"}, "security": {"security": "opus"}}` | Intake's surfaces → the extra reviewers. Set `"ui": null` for a project with no screens (a null removes a surface). A reviewer `x` is the agent `reviewer-x`. |
| `protected_paths` | `[".factory/config.json"]` | Globs (`*` also matches `/`; a trailing `/` means everything under it). The gate fails a branch that modifies or deletes an existing file that matches. Add your check scripts. |
| `context_files` | `["AGENTS.md", "CLAUDE.md"]` | Files every agent reads first, when they exist: the project's instructions, glossary, decision records. |
| `agent_notes` | `{}` | Extra binding rules for one agent, by name: `intake`, `spec-writer`, `builder`, `reviewer-code`, `reviewer-security`, `reviewer-ux`, `reviewer-ui`, `approver`. A string each. This is where a project says what it is for, where its security hot spots are, what must always go to a human, how to look at a screen. |
| `worktree.link` | `[]` | Globs from the main checkout (for example `node_modules`, `apps/*/node_modules`) linked into each new worktree so a build there doesn't install them again. `factory-job unlink <job>` removes the links, and only them. |
| `worktree.setup` | `null` | The command the builder runs once in a fresh worktree (round 1). When null, the context files say. A worker's task runs it too, after the installs of `worktree.isolate` (not twice when it starts with the same install). |
| `worktree.isolate` | `[]` | Cache isolation per ecosystem, from `maven`, `npm`, `pnpm`, `yarn`, `gradle`: a list, or an object with options per ecosystem (see "Per-job build environments"). `/factory init` proposes it from what it detects. |
| `worktree.rules` | `[]` | Strings: the project's rules for keeping a worktree build out of shared caches (ADR 0007). Binding for the builder. |
| `queue.ignore_files` | `[]` | Globs of files a spec's `## Files` list may name without making jobs wait for each other (a changelog, a glossary). |
| `checks.runner` | `"local"` | Where checks run (ADR 0003, 0015). `local`: bash in the job's worktree on this machine, heavy and e2e runs taking their turn in the machine-wide test queue. `remote`: on a host from the hosts file, see "Runners" below. |
| `checks.wait_minutes` | `720` | How long a run waits for its turn, in this machine's test queue or for a free slot on a host, before it gives up. Giving up is no result: see "A run that never got its turn" below. |
| `checks.round.targets` | `[]` | The tests a change touches. A list of `{"name", "match": [globs], "command", "timeout_minutes"?, "kind"?}`. A target runs when a changed file matches; `{files}` in the command is the matching changed files that still exist, quoted. Changed files no target matches are listed as covered only by the full run. With no targets, the full suites stand in. |
| `checks.round.timeout_minutes` | `90` | Per command, unless the target says. |
| `checks.round.parallel` | `false` | Run the matching targets side by side. |
| `checks.full.commands` | `[]` | Every suite: a list of `{"name", "command", "timeout_minutes"?, "kind"?}`. All run even when one fails. Results are kept by content (ADR 0004). |
| `checks.full.timeout_minutes` | `180` | Per command, unless the suite says. |
| `checks.full.parallel` | `false` | Run the suites side by side. |
| `checks.full.rerun` | `true` | Run a suite that failed again, on the same code and then on the base, so that only a failure of the job's own costs it a round ([causes.md](causes.md), ADR 0026). |
| `companions` | `{"enabled": false}` | Whether the agents use the companion plugin's skills where it is installed ([companions.md](companions.md)). `/factory init` asks and records the answer. |
| `hosts` | `[]` | Names of hosts in the machine-wide hosts file this project may use. Empty means every host in the file. Only read when `checks.runner` is `remote`. |
| `screens` | `{"command": null, "reference": null, "sizes": [1280, 360]}` | The project's screenshot command, an optional reference design (a folder of images, `{"folder": ...}`, or `{"command": ...}` that saves them), and the widths to save (one to six, 100 to 8000). Without `command` the UI review is not routed ("Looking at screens" below). `/factory init` records them. |
| `workers.sources` | `["claude"]` | Who builds. `"opencode"` turns on the worker add-on (experimental): the task queue and the foreman agent ([workers.md](workers.md), ADR 0010 and 0018). `/factory init workers` sets it up. With Claude alone, a queued job writes its `plan.md` while it waits. |
| `workers.lease_minutes` | `20` | A worker's claim runs out this long after its last heartbeat; the task is then free again. |
| `workers.max_minutes` | `60` | One claim lasts at most this long, heartbeats or not. |
| `workers.max_attempts` | `3` | Failed attempts a task gets before it is blocked for the foreman. |
| `workers.same_failure_limit` | `2` | The same normalised failure this many times in a row blocks the task for the foreman. |
| `workers.split_model` | `"opus"` | The model of a job's first pass, which splits the spec into tasks and writes their briefs ([workers.md](workers.md), "The split"). The foreman that follows keeps its own. |
| `workers.fallback_minutes` | `30` | A ready task no worker claimed for this long is built by the foreman itself. |
| `research.enabled` | `true` | Whether intake, the spec writer and the builder may have facts looked up on the web by the researcher, which sees their questions only; at most two passes a job ([research.md](research.md), ADR 0023). |
| `retro.enabled` | `false` | Experimental. When a cause comes back in a second job, an agent looks into it and proposes a fix on the dashboard ([retro.md](retro.md)). |
| `retro.window` | `3` | Jobs compared before and after a change it made to a worker text, to keep or undo it. |
| `workers.default_slots` | `4` | Open claims per model when `.factory/workers/ranking.json` doesn't say. |
| `workers.pause_minutes` | `5` | How long a model that hit a rate limit rests. |
| `sync.max_attempts` | `3` | How many times a merge's catch-up runs again because the base moved meanwhile, before the job goes to a human. |
| `repeats.patterns` | `[]` | Extra regular expressions that match a line naming a failing test, with a named group `id` (or `file` and `name`), so "the same test failed twice" works for the project's test tool. Gradle, Vitest/Jest, Playwright, pytest and Go are built in. |
| `repeats.transient` | `[]` | Extra regular expressions for lines that mean the run never reached the tests (a host down, a queue timeout). Such a run never counts as the same failure. |
| `ports.base`, `ports.step` | `6100`, `10` | Agents that start a dev server get `base + step·n` (n is the job's number), one more for the UX reviewer, two for the UI reviewer. |
| `dashboard.port` | `8010` | `factory-dashboard`'s port. |
| `dashboard.remote_runs` | `null` | A command that prints, as JSON, the tests that the project's own remote runner runs. For a project whose checks start tests on another machine by themselves: see "Tests that run on other machines" below. |
| `prices_usd_per_mtok` | the Claude 5.6 and 5.5 prices | Per model: `input`, `output`, `cache_write_5m`, `cache_write_1h`, `cache_read`, in dollars per million tokens, and optionally `long`: the same keys for a request whose whole prompt is over `above` tokens. A job that used a model with no price has an unknown cost (`null`), and `factory-job summary` names the model. Costs are read from Claude Code's transcripts, which belong to one login: a look from another login keeps the recorded cost. |

## Tests that run on other machines

The dashboard shows the tests that run or wait, by machine: this one's test queue, and the hosts of `checks.runner: "remote"` by themselves. mjengo can't see a test that
one of your own scripts starts on another machine. For that, set `dashboard.remote_runs` to a command that prints those tests:

```json
{"dashboard": {"remote_runs": "scripts/remote-tests --json"}}
```

It runs with bash in the main checkout, and prints a JSON list with one object per run:

```json
[
  {"host": "dev", "name": "front end", "state": "running", "started": "2026-12-29T04:10:00Z", "job": 1623},
  {"host": "dev", "name": "e2e", "state": "waiting", "started": "2026-12-29T04:12:30Z", "job": "014-new-roster"},
  {"host": "dev2", "name": "back end", "state": "done", "started": "2026-12-29T02:00:00Z", "seconds": 2710, "exit": 0}
]
```

| Key | Needed | What it is |
| --- | --- | --- |
| `host` | always | The machine's name, as the page shows it. |
| `name` | always | What runs. Give the same tests the same name each time: a run is compared with those of its name on its machine. Leave secrets out. |
| `state` | always | `waiting`, `running` or `done`. |
| `started` | running, done | When it started: ISO 8601, or seconds since 1970. Without an offset it is read as this machine's time. For a waiting run, since when it waits. |
| `seconds` | done | How long it ran, without its wait. |
| `exit` | done | Its exit code. 0 passed; 75 never ran. |
| `job` | no | The factory job it is for: the issue's number or the job's id. |
| `project` | no | Another project's name, when the machine is shared. Without it, the run is this project's. |

- **Print the runs that ended too**, some twenty of each name. They are the history: a run is marked slow against the last ones that passed, three at least. They also show
  under "Latest runs".
- **It is asked every 15 seconds while someone looks at the page**, in the background, and ended after 10 seconds or 2 MB with all it started. So it should only read, and answer fast.
- **When it fails**, the page says why and shows the rest as usual. A run it can't read is left out, and named.

mjengo doesn't know how busy another machine is, so the page says nothing of processor or memory there. It remembers how long the runs on its own hosts took in
`~/.local/state/mjengo/runs.jsonl`, from this version on.

## Auto-merge

With `merge.auto` true, `factory-job merge` merges a job that the approver approved, with nobody looking. It catches the branch up with the base, runs every suite
again if the base moved, and waits until every check on the PR has been finished for a minute. When no workflow has run for the commit although the project has some
for pull requests, it gives them ten minutes to start. A red check sends the job back to the builder.

It leaves the merge to a person, at `awaiting-merge` and with the reason on the PR, when:

- the branch changes a file that matches `merge.held_paths`. A folder counts with or without a slash at its end, and `**/` also stands for no folder. The comparison is
  the branch against the base it holds, so what the base brought in doesn't count. It is made again right before the merge, with the settings as they are then. A path
  that could hold nothing, such as `db/{a,b}/` or `/`, stops every script with a message.
- CI on the base is red: for some workflow, the last finished GitHub Actions run for a push to the base failed. Runs that are still going or were
  cancelled don't count, except a failed one that is being run again. Neither does a workflow that is switched off, that the base no longer has, or that doesn't run for a
  push. A base whose CI can't be read counts as red. CI that reports to GitHub in another way isn't seen.
  A job stopped this way doesn't go on by itself once CI is green again: you merge it.
- a check that nobody requires was cancelled, or didn't finish within `merge.checks_minutes`, or GitHub calls the PR unstable without showing which check is to blame.

```json
"merge": {
  "auto": true,
  "held_paths": ["services/*/db/migration/", "services/pricing/", "platform/security/", "apps/driver/src/ui/"]
}
```

A person's `/factory merge <n>` skips these three and waits only for the checks the repository requires. The approver still escalates what its own rules
name, which no path can show: add such rules for a project in `agent_notes.approver`.

## Runners

A check's `kind` (`unit`, `typecheck`, `lint`, `e2e`, or the default `command`) picks its slot: `typecheck` and `lint` are
light, `e2e` is e2e, the rest heavy.

**Content keys.** Each run is keyed by a hash of the command and of every tracked and every untracked-not-ignored file of
the worktree as it is (uncommitted edits included). The same key is never run twice: the result, red or green, is kept in
`.factory/jobs/.results/` for the project. A red result is reused only while the ignored files a check can depend on
(installed dependencies, generated code, build output; not caches such as `__pycache__`) are as they were, so an install or a
generator run gives the check a new run. `--fresh` on `factory-round-checks`, `factory-full-checks` or `factory-gate`, or
`MJENGO_FRESH=1` (also in front of `factory-job full` and `merge`), asks for a new run in any case. A run that never reached the tests (the queue or the hosts gave up, a timeout) is not kept. The command saves what it
wants kept (screenshots, reports) in `$MJENGO_ARTIFACTS`; the folder comes back with the result.

**Local.** The command runs with bash in the worktree. Heavy and e2e runs go through `test-queue`, an flock on
`~/.cache/test-queue/lock`, so one heavy run happens at a time across every project and session on the machine; `test-queue status` shows who holds it.
The factory's runs wait for it up to `checks.wait_minutes`; a command you or an agent puts behind `test-queue` by hand waits 30 minutes. `TEST_QUEUE_WAIT`
(seconds) in the environment sets both. A run that gives up exits 75. The plugin ships one
(`bin/test-queue`); an executable `~/.local/bin/test-queue` (or `$MJENGO_TEST_QUEUE`) is used instead when it exists, and the
two share the lock file. The time limit starts when the command does, not while it waits for the queue.

**A run that never got its turn** says nothing about the change, so it is no result. The gate prints `GATE: NOT RUN` with who holds the queue,
writes no verdict and exits 75, as do `factory-job full` and `merge`. The job keeps its stage and its round, and the same command goes on later. A
builder that stops only because the queue was busy is sent back once to wait for it. The dashboard shows the wait while it lasts.

**Remote.** Hosts are listed once per machine in `~/.config/mjengo/hosts.json` (`$MJENGO_HOSTS` overrides):

```json
{"hosts": [{"name": "dev1", "ssh": "user@dev1.example", "identity": "~/.ssh/dev1", "workdir": "/srv/mjengo",
            "slots": {"light": 4, "heavy": 1, "e2e": 1}}]}
```

`ssh` is a user@host or a name from the ssh config (no spaces, no leading `-`), `identity` is optional, `workdir` an absolute
path on the host, and `slots` how many runs of each kind may use the host at once (default 1 each). One scheduler per machine
(state in `~/.local/state/mjengo/`, flock) gives each run a free slot of its kind on the least busy host, so every project's
factory shares the hosts without overlap; a run waits for a slot up to `checks.wait_minutes`. A slot is a lock the kernel
drops when its run ends, however it ends. The run sends the worktree's files as they are (tracked plus untracked-not-ignored, never `.git`
or ignored files) with rsync over ssh to `<workdir>/runs/<id>`, runs the command there under `timeout` with the output streamed
back, fetches the artifacts folder, and removes the run's folder. The command gets no terminal and is tied to the connection (a
wrapper on the host kills its session when the ssh connection's input ends, so a killed factory process leaves nothing
running); it runs with `CI=1`, `NO_COLOR=1` and `FORCE_COLOR=0`, and runs under `flock` on a
per-slot lock file in `<workdir>/slots/`, so the slot is free on the host only when its earlier command is gone; a run
waits up to 10 minutes for it and is then reported, not counted. Run folders whose stamp is older than 12 hours are swept at
the start of the next run. The host also needs `flock` and `pkill`. A host that can't be reached is skipped for a minute and
named at the top of the output; when none can be reached the run is reported, not counted. The host needs `rsync`, `bash`
and GNU `timeout` and `flock`, and has the project's tools installed: ignored files such as `node_modules` are not sent, so a command
installs what it needs first. `factory-init hosts` lists the hosts and their busy slots.

## Looking at screens

Optional (ADR 0013, 0017). A project that can save pictures of its screens sets `screens.command`; without it the UI
reviewer `ui` is not routed (`factory-route` leaves it out and says so; it judges pictures, and there are none), and the UX
reviewer judges from the diff and says so. A project with no screens at all sets `"surface_reviewers": {"ui": null}`, which
removes the UX review too.

**The spec names the screens.** Its `## Screens` section holds one backtick-quoted route or name per bullet: letters,
digits, `.`, `_`, `-`, and `/` between parts (`/staff/list`, `settings-dialog`). Anything else (spaces, `..`, quotes, `$`,
query strings) is refused before any command runs, because the names come from an issue.

**The command.** `factory-screens <job>` (run by the builder) runs `screens.command` in the job's worktree through the
configured runner (`checks.runner`, local or remote, as the e2e kind), so the pictures come back from a remote host too. The
command gets:

| Variable | Value |
| --- | --- |
| `MJENGO_SCREENS` | the screens' names, space separated (they hold no spaces) |
| `MJENGO_SIZES` | the widths from `screens.sizes`, space separated |
| `MJENGO_SCREENS_DIR` | the folder to save into, inside `$MJENGO_ARTIFACTS` |

and saves `<stem>@<width>.png` there (`jpg` and `webp` also do), the stem being the name without its outer slashes and with
the others as dashes: `/staff/list` is `staff-list`, `/` is `index`. Two names with one stem are refused. Names reach the
command only through the environment, never spliced into its text.

**The reference design.** `screens.reference` is a folder of images, written as text (`"design"`) or `{"folder": "design"}`,
relative to the worktree or absolute, named the same way (`<stem>@<width>.png`, or `<stem>.png` for every width); or a
command, always written `{"command": "..."}`, run the same way with the same variables, that saves the reference's screens
under those names. A text value is never run: a folder that is not in the worktree (untracked, ignored, mistyped) means
the screens are taken without a reference, and the script says so.

**The pairs.** In its output folder (default `~/.cache/mjengo/screens/<project>/<job>`, `$MJENGO_CACHE` moves it; never the
worktree) the script writes `<stem>@<width>.built.png` and, beside it, `<stem>@<width>.reference.png`, plus `screens.md` and
`screens.json`. It prints the listing, one line per screen and width with the status (`reference and built`, `built`,
`built (no reference for this screen)`, `NOT SAVED`), which the builder pastes under `## Screens` in build.md. The UI
reviewer reads every picture it lists, compares each pair and reports each difference with its screen and width.
`factory-screens --check` says whether the project can take screens (exit 2 when not).

`/factory init` proposes a command from what the project has (a script named `screenshots`, `screens` or `look`;
Playwright, the Storybook test-runner or Cypress) and never runs it without a yes. Those tools need a test or script of the
project's that follows the contract above.

## Per-job build environments

`worktree.isolate` keeps one job's builds away from the user's caches and from other jobs. Each entry is an ecosystem name, or
an object key with options (`cache`: the folder for the job caches, default `~/.cache/mjengo` or `$MJENGO_CACHE`):

| Ecosystem | What a job gets |
| --- | --- |
| `maven` | A git-excluded `.mvn/maven.config` with `-Dmaven.repo.local=<cache>/maven/<project>/<job>` and `-Dmaven.repo.local.tail=~/.m2/repository` (option `shared` changes the tail). Needs Maven 3.9+, judged by the project's wrapper (`.mvn/wrapper/maven-wrapper.properties`) when it has one, else by `mvn`; an older one is reported and not isolated, and a tracked `.mvn/maven.config` is never overwritten. |
| `npm`, `pnpm`, `yarn` | A real install in the worktree from the package manager's shared download cache (option `dirs`: folders to install in, default the root). Any `node_modules` link in the worktree is removed first, only links, and nothing is ever linked to the main checkout's folder. `factory-job env <job> --install` runs the install. |
| `gradle` | Its own project cache folder, `-Dorg.gradle.projectcachedir` set through `GRADLE_OPTS` for the job's checks. |

The worktree is set up when it is created (`factory-job env <job>` repeats it), and the job's cache folders are removed when the job ends.
A worker's task gets the same in its own worktree, one Maven repository per attempt ([workers.md](workers.md)); Gradle needs nothing
there, as each worktree has its own `.gradle`.

## The spec's `## Files` section

`spec.md` ends with a `## Files` section: one backtick-quoted path per bullet, for every file the job changes, adds or
deletes. `factory-job advance <job> build` compares it with the spec of every job at build, gate, review, approve, awaiting-merge or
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

## Trackers and code hosts

Two settings, two seams (ADR 0008, ADR 0016): `tracker.type` says where issues live and `code_host.type` where branches
land. They combine freely: markdown issues with GitHub PRs, GitHub issues with no code host, and so on.

**`tracker.type: "github"`** (the default). Issues, comments, labels, sub-issues and PRs go through `gh` run in the
project's checkout. Merging a PR closes the issues its first line names.

The queue label approves an issue's text as it stood when the label was added (ADR 0022), and counts only when a person who can
label issues (triage access or more) added it: not an issue template, an app or a workflow. When someone without that access
edits the issue or one of its tickets, renames it, or comments on it as its author after that, `factory-job` takes nothing
from the issue until a person has read it and added the label again, on GitHub or with `/factory ok <n>`. An author's answer
to a `needs-info` question is such a comment.

`/factory init tickets` sorts the open issues for the queue and labels the ones you pick, under your own login. It leaves out tickets of
a spec (the spec carries the label), umbrellas, specs with more than `max_tickets` open tickets, issues an open PR builds, and issues whose
labels say a person comes first (`needs-triage`, `needs-info`, `ready-for-human`, `blocked`, `question` and the like). It can also write a rule
into the project's instructions, between two `mjengo:tickets` comments, so that Claude labels the tickets it writes; delete the block to stop that.
The rule goes in `docs/agents/triage-labels.md` when the project has one, else in the CLAUDE.md or AGENTS.md that sessions read.

**`tracker.type: "markdown"`.** Each issue is a file `.factory/issues/NNNN-short-title.md`, committed with the project:

```
---
status: open
labels: factory
parent: 3
blocked_by: 4
author: alice
created: 2026-01-01T09:00:00Z
intake: ACCEPT
---
# Short title

The body.
<!-- factory-comment author=alice at=2026-01-01T10:00:00Z -->
A comment, appended under its own delimiter line.
```

- `status` is `open` or `closed`; `labels` is a comma-separated list (the queue label from `labels.queue` puts an issue in
  the queue); `parent` makes the issue a ticket of a spec (at most `max_tickets` open
  ones); `blocked_by` lists issue numbers.
- `intake` is intake's decision, written when the job leaves intake; the reasoning is also appended as a comment.
- Numbers are four digits and never collide: creating an issue takes a lock on `.factory/issues/.lock`. `factory-issue
  create --title T` (body on stdin) makes one, `factory-issue comment N` appends a person's comment, `factory-issue list`
  shows the queue. You can also write the file by hand: any `NNNN-name.md` with the header counts.
- The file name comes from the title's lowercase letters and digits only; a title can't reach outside the folder. Body and
  comment lines that look like a delimiter are stored with a backslash in front, so text can't forge a comment or header.
- Issue text reaches agents only as quoted data in each job's `issue.md`, as with GitHub.
- When a job merges, the factory closes the issue and its tickets itself (a PR can't).

**`code_host.type`.** With `github` the builder opens a draft PR (`factory-job pr`) and `factory-job merge` merges it with
`--match-head-commit` set to the commit the suites passed on. With `none`:

- Jobs start from, catch up with and are compared against the local `base_branch`, not `origin/<base>`; nothing is
  pushed or fetched for a job, and there are no PR steps (no draft, no ready, no closing line).
- `factory-job merge` runs the same sync and the same merge gate, then merges the job's branch into the
  base here: `merge_method` `merge` makes a merge commit, `squash` one squashed commit, `rebase` fast-forwards. It
  merges only if the branch is still the commit the suites passed on, and the approver's `Head:` must still match, as
  with a PR. If the base is checked out it must have no uncommitted changes; if `origin` exists the base is pushed to it
  afterwards, and a failed push is only reported.
- An escalation is commented on the issue instead of the PR.

`/factory init` asks which tracker and shows what it detected for the code host (a GitHub `origin` means GitHub for both;
anything else proposes markdown issues and no code host).
