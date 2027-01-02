# Changelog

## 0.13.0 (2027-01-02)

**Added**

- With workers, a job is split by a stronger model. A first pass on Opus splits the spec, writes the briefs and stops; the foreman on Sonnet takes over from there. `workers.split_model` changes the
  model. In the project with the most jobs, briefs that left something out cost the most rounds, and the split is a small part of a foreman's cost ([docs/workers.md](docs/workers.md), "The split").
- Every brief lists the states that what it changes can be in, and what happens in each. `factory-task` refuses a brief without a `## States` section, so a project with its own
  `.factory/workers/brief-template.md` should add it there. The code and UX reviewers look for states that are missing.
- `build.md` lists what the build added beyond the spec, such as a table or a setting, and the code and security reviewers compare it with the project's decision records. The factory refuses
  a build that doesn't say. Before, such an addition could reach the approver without any reviewer having been told (#25).

**Changed**

- The foreman holds each brief, and each change that comes back, against the requirement and not only against the brief.

## 0.12.0 (2026-12-30)

**Added**

- `factory-job ask <job>`: when something is found after a job stopped for you, such as a check that failed, the factory replaces the old questions on the dashboard with the result and what is
  left to decide. Answers given to the old questions are set aside and reported, not acted on.
- A question can offer to drop the job. That closes its pull request without a merge; the issue stays open.

## 0.11.0 (2026-12-30)

**Changed**

- The retro (experimental, off by default) starts when a cause has hit a second job, or when you type `/factory retro`, instead of after every merge. It finds where the cause starts and proposes a
  fix on the dashboard's Causes page: an issue, a change of the factory's settings, or a flaw in mjengo itself. You accept, decline or say later; nothing is posted or changed before you accept,
  and three at most wait at a time ([docs/retro.md](docs/retro.md), ADR 0027).
- The approver names why it stopped a job for you, so stops with the same cause are counted together like review findings.

## 0.10.1 (2026-12-30)

**Fixed**

- A question from intake or the spec writer that was answered on the dashboard while no place was free is no longer asked again. The page shows the answers and what the job waits for,
  takes no second set, and points to the issue for a change. `factory-job answer` posts the same answers once, and `listen` no longer ends for them.

## 0.10.0 (2026-12-29)

**Added**

- The dashboard shows tests on other machines, by machine: those on mjengo's own hosts by themselves, and those of a project's own remote runner with the new setting
  `dashboard.remote_runs` ([docs/config.md](docs/config.md), "Tests that run on other machines"). A slow one is marked against its own history on that machine.
- `factory-job pause <job> --why '...'` and `unpause`: the orchestrator says that it leaves a job on purpose, and the dashboard shows the reason. The job keeps its place.

**Fixed**

- A queued job names the job that blocks it now. It kept naming the one it was first queued behind, also after that one had merged.
- A job whose tests run on another machine is no longer said to show no sign of work.

## 0.9.0 (2026-12-29)

**Added**

- A **Causes** view on the dashboard: why jobs lost rounds, and which causes hit more than one job. `factory-causes import` adds the jobs you already have
  ([docs/causes.md](docs/causes.md)).

**Changed**

- A failed full run no longer costs a job a round when the failure isn't its own. The factory runs the failed suite again on the same code, and when it fails again, on the base. A suite that
  passes the second time counts as passed, and the approver is told. When the base is broken too, or the suite runs out of time twice, the job waits, keeps its round and gives up its
  place. A failing test in a file the job changed is always the job's. This takes up to two more runs of a suite that fails; `checks.full.rerun: false` turns it off.
- A script of your own that keeps results must run again when `MJENGO_FRESH=1` is set.

## 0.8.0 (2026-12-27)

**Before you update**

- A project that has `"merge": {"auto": true}` merges more carefully from now on. It waits for every check on the pull request, not only the
  required ones, and it stops while CI on the base branch is red. A job stopped that way waits for your `/factory merge <n>`. Nothing changes for a project that has it off or doesn't mention it.
- A key the plugin doesn't know inside `merge` stops the factory with a message. Elsewhere such a key is still ignored.

**Added**

- `merge.held_paths`: changes to these paths always wait for your `/factory merge <n>`, even with auto-merge on and whatever the approver decided. New, moved and
  deleted files count.
- An approved job that the factory didn't merge by itself says why: on the pull request, on the dashboard and in `factory-job queue`.

**Changed**

- `/factory init` suggests auto-merge and proposes the paths to hold back, from the project's folders. Before, it suggested that you merge (ADR 0025).
- With auto-merge on, the rule that init writes for new tickets has Claude ask you before it adds the `factory` label.

**Fixed**

- A path setting that ends in `/` and holds a `*`, such as `services/*/migrations/`, matched nothing. In `protected_paths` it now protects what it says.
- A commit that landed on a job's branch while its merge waited for its turn could be merged without a review.
- `factory-job advance <job> merging` moved a job that waited for a person on to its merge, without anyone having asked.

## 0.7.0 (2026-12-27)

**Added**

- You can answer a job's questions on the dashboard, one after the other. Each has its choices, the one the agent recommends and why, and a box for your own words; one
  button sends all the answers of a job. The page says beforehand what your answers will do.
- A Claude session that runs the factory notices the answers and goes on by itself (`factory-job listen`). Without one, they wait for the next `/factory run`.
- Agents write their questions with choices and a recommendation, and are sent back once when they don't. Jobs that stopped before this version show their text with one box for
  the answer.

**Changed**

- The dashboard has a new design. Each view starts with what matters most in it, each job is a row of eight bricks that shows at a glance what is done, what is under way and
  what waits for you, and it has its own typeface, so it looks the same on every machine.
- When your answers to a stopped job ask for no change, it goes straight to "ready to merge". Before, every reply started a new build round. Merging is still a command
  you type.
- The dashboard is no longer read-only. It takes answers only from its own page, and keeps them in the job's folder; it changes nothing else.

**Fixed**

- A path with square brackets, such as `app/trips/[tripId].tsx`, was read as a pattern, so a worker's task that was allowed to change that file was refused when it did.
  `protected_paths` and the other path settings had the same problem.

## 0.6.0 (2026-12-27)

**Added**

- The dashboard has a **Tests** view, so that a slow or stuck run is easy to spot. It shows the run that holds this machine's test queue against the time that
  command usually takes, how much processor and memory it uses, and who waits; then the project's slowest checks, its slowest test files and
  the latest runs on the machine, each with its wait. A run is marked slow when it takes clearly longer than it did in its last 20 runs, and a run that has
  hardly used the processor for three minutes is marked as one that may hang. The job it belongs to says so too.
- The worker tasks that wait are listed with what they wait for, next to those being built or being checked.

**Fixed**

- A busy test queue makes a job wait instead of stopping it. When a job's tests got no turn within 30 minutes, that counted as a failure: it used up a
  round, or stopped the job for your decision, with nothing wrong in the code. Now the job keeps its stage and its round and goes on when it gets its
  turn. This holds for the gate, the full run, the merge, the builder's and foreman's own test commands, and a worker's task.
- `factory-wait <output file>`: how the builder and the foreman wait for a test run that went to the background. Until now they wrote their own loops, and one that
  looked for a line that never came kept waiting after the run was over. It returns at least every four and a half minutes, so an agent's prompt cache doesn't
  run out while it waits.
- The time of a check no longer includes its wait in the test queue: a suite of 90 seconds could be shown as 20 minutes. The wait is given apart.
- A check has its own name in the test queue. Before, the queue cut long commands, and checks with the same beginning looked alike.
- The dashboard says when a job waits for another job's full run, instead of "no sign of work".

**Changed**

- `checks.wait_minutes` is now how long any run waits for its turn, in this machine's test queue as well as on a host. The default is 720 (12 hours); it was 60, for hosts
  only. A value already in your `.factory/config.json` now applies to the test queue too.

## 0.5.0 (2026-12-27)

**Changed**

- A new dashboard. It starts with what needs you, with the command to type. Below that, every job stands on one line of eight steps from
  intake to merge, with the time each step took, what is happening now, and who sent it back and why when it is in another round.
- Each job has its own page: what happened step by step with the reviewers' findings, who worked when, what each agent cost, its worker
  tasks and its files.
- It also shows the issues that are up next and why one can't start yet, who holds this machine's test queue, how each worker model has
  done, and the finished jobs with their cost, their time and how long they waited for you.
- It works on a phone's width and in light and dark. It is still read-only and on this machine only.

A dashboard that is already running keeps showing the old page until you start it again.

## 0.4.0 (2026-12-26)

**Added**

- `/factory init` offers to put open issues in the queue: it reads them, says which are ready and what the others lack, and labels the ones
  you pick. It also offers a rule for your AGENTS.md or CLAUDE.md that has Claude label the tickets it writes from then on. In a project that is
  already set up, `/factory init tickets` asks only this.

**Fixed**

- `/factory init` says in its last message that agents may look facts up on the web, and how to turn that off.

## 0.3.0 (2026-12-26)

**Added**

- A researcher. When intake, the spec writer or the builder lacks a fact from outside the project, it asks, and the researcher looks it up in
  official sources: at most five questions at a time and two passes a job. It sees the questions only, never your code. The findings go on
  the issue with their links. When there is no official answer and the work depends on it, the job asks you before anything is built.
  On by default; `"research": {"enabled": false}` turns it off ([docs/research.md](docs/research.md)).

## 0.2.3 (2026-12-26)

**Fixed**

- The example opencode config lets no worker browse or search the web. 0.2.2 blocked only curl and wget. If you set the workers up with
  0.2.2, add `"webfetch": "deny"` and `"websearch": "deny"` to `permission` in `.factory/workers/opencode.json`.

## 0.2.2 (2026-12-26)

**Added**

- `/factory init` asks whether cheaper models in opencode may build parts of a job (experimental; no is the default). It lists your
  opencode's models with what happens to the code they are sent, and writes the ranking, the opencode config and a start script. In a
  project that is already set up, `/factory init workers` asks only this.

**Fixed**

- The example opencode config lets no worker read `.env` files, download with curl or wget, or open files outside the project. If you
  copied the old one, add its new `read`, `external_directory` and `.env` rules to yours.

## 0.2.1 (2026-12-26)

**Fixed**

- A job in a project with a Maven wrapper gets its own Maven repository even when the machine's own `mvn` is older than 3.9. Until
  now the older `mvn` was the one checked, and the job used your shared `~/.m2`.
- A worker's task builds in a worktree set up like a job's: linked folders, its own Maven repository, and its own packages,
  installed with the new `factory-task setup`. Before, its tests could run on the main checkout's packages.
- The worktrees, branches and caches of worker tasks are removed when the task is merged, or at the latest when its job ends.
- The foreman sets the job's worktree up in round 1, as the builder does.
- The instructions for starting opencode in tmux work when a tmux server is already running.

**Added**

- `factory-task add --no-install`, for a task whose checks need no packages.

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
