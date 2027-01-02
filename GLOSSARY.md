# Glossary

The words this project uses. Definitions only; how each works is in the code and in docs/adr/.

mjengo adopts the vocabulary of the `software-factory` skill (`skills/in-progress/software-factory` in mattpocock/skills at the
commit of [docs/companions.md](docs/companions.md); the skill is not part of the installed companion plugin, only a source of
words) (Task, Trigger,
Run, Runner, Ticket tracker, Git host, Orchestrator, Observability platform) where its meaning fits. Where it does not,
this file keeps mjengo's own word and says so under **Clashes**, at the end.

**Base**: the branch every job starts from and merges into (`base_branch` in the settings).

**Gate**: the deterministic check after a build round. It runs the round's checks in the job's worktree and writes
`PASS` or `FAIL` with the output; a failing build goes back to the builder and no reviewer sees it. A second gate, the
full run, runs every suite once the reviews pass, and a third before the merge. When a check never got its turn on a busy machine, that is no verdict and
uses up no **Round**.

**Host**: a machine that runs checks for a Runner. The local machine is a Host; remote Hosts are listed once per machine in
`~/.config/mjengo/hosts.json`, each with slots of kind light, heavy and e2e.

**Job**: one issue (a spec with its tickets, or a single ticket) taken through the pipeline, with its state in
`.factory/jobs/<job-id>/`, its worktree and its branch `factory/<job-id>`. One job is one pull request.

**Look**: a saved picture of a screen the change affects, taken by the project's own screenshot command (through the
Runner, so a remote Host works too) so the UI reviewers see what a user would. Optional: without `screens.command` the UI
review is not routed. The spec's `## Screens` names them.

**Reference design**: what the built screens are compared with: a folder of images, or a command that saves them. With one,
each Look comes as a **pair**, `<screen>@<width>.reference.png` and `<screen>@<width>.built.png`.

**Step**: one of the eight places on the dashboard's line from issue to merge: intake, spec, build, gate, review, full run, approve, merge.
A job's stage says what may happen to it next; its step says where on the line it is. They differ where one stage holds two steps (the
full run happens in the stage `review`) and where a job waits (a queued job stands at build).

**Queued**: the stage of a job whose spec names a file that a building job's spec also names. It holds no place and
waits until that job ends.

**Awaiting merge**: the stage of a job the approver approved and a person has yet to merge. It holds no place but keeps its
files.
_Avoid_: ready, which is a **Worker task** that can be claimed, or a PR that is not a draft

**Auto-merge**: the factory merging an approved **Job** without asking a person. Each project chooses it.
_Avoid_: using it for GitHub's own auto-merge, which mjengo never uses

**Held path**: a path whose changes always wait for a person's merge, even with **Auto-merge** on and whatever the approver decided.
New files under it count too.
_Avoid_: protected path, which is one a job may not change at all

**Round**: one build → gate → review pass of a job. A job has at most `max_rounds`; a catch-up with the base that needs
new code, or feedback after an escalation, starts another.

**Verdict** (of a failed suite): whose failure it is, by running the suite again: **intermittent** (it passed the second time), **broken** (it fails on the
**Base** too), **timeout** (no result), or the **Job**'s own. Only the last costs the job a **Round**.
_Avoid_: flaky, for a failure nobody ran again

**Paused**: a **Job** whose suites fail through no fault of its own. It keeps its stage and its **Round**, holds no place, and can't merge.
A job can also be paused on purpose, by the orchestrator and with a reason. Then it keeps its place as well.
_Avoid_: held, which is a change that waits for a person's merge (**Held path**); blocked, which is a builder or a **Worker task** that can't go on; queued

**Cause**: why a **Job** lost a **Round** or stopped, as something that can come back in another job: a test, a suite with its **Verdict**, a check on the pull request, or
a **Named cause**.
_Avoid_: failure, which is one event; topic

**Named cause**: a **Cause** that a reader gave a name, for what a script can't match: review findings, feedback, a failure of the job's own. Each project has one list of them.

**Repeated cause**: a **Cause** found in at least two jobs, one of them recorded as it happened. Two hits in one job are not one.

**Proposal**: a fix the **Retro** suggests for a **Repeated cause** outside the worker texts. It waits for a person to accept it, decline it or say later, and changes nothing before that. Three
at most are open in one project. One put off for later comes back when its cause hits another job.
_Avoid_: draft, which is a pull request that isn't ready; suggestion

**Runner**: what runs a check command on a worktree's exact content and returns its exit code, log and artifacts. The local
one runs it in the worktree behind the machine-wide test queue; the remote one places it on a Host with a free slot.
Results are kept by content key, so the same content is never tested twice.

**Task**: a kind of work the factory performs, defined once and run many times: intake, spec, build, review, approve, merge.
Each is an agent or a script. (The software-factory skill's word; mjengo's older word was "step".)

**Trigger**: what starts a task: the `factory` label with `/factory run`, a person's feedback on an escalated job, a
finished job freeing a place.

**Queue label**: the label (`factory`) with which a person puts an issue in the queue. It approves the issue's text as it stood
when it was added; added again, it approves the text as it is then.

**Outsider**: anyone who can't label issues in the repository, apps and workflows included. What an outsider writes in an issue
after the **Queue label** was added is not approved.
_Avoid_: external user, contributor

**Orchestrator**: the Claude Code session that runs the `factory` skill: it takes triggers, spawns the agents and calls the
scripts. It is not the host scheduler, which only hands out slots on hosts.

**Observability platform**: where a person sees what happened inside the jobs. mjengo's is the dashboard
(`factory-dashboard`) and the job folder's files.

**Question**: what a waiting job asks a person, with choices of which one is recommended, or something only a person can look at. The approver's
choices also say whether they need a change to the branch.

**Answers**: what a person chose or wrote on the dashboard for all the **Questions** of a job at once. They send the job on, but never merge it.
_Avoid_: approval; feedback (which is what a person tells the factory to change)

**Spec**: the issue's tickets as one buildable document, `spec.md`, ending with the list of files the job changes. Also a
parent issue of at most `max_tickets` tickets that is labeled for the factory.

**Ticket tracker**: where issues come from (the config key is `tracker`): GitHub Issues, or markdown files in `.factory/issues/`.

**Code host**: where a job's branch becomes a change: a GitHub pull request, or, with none, a merge into the local base
after approval.

**Researcher**: the agent that looks facts from outside the project up on the web for a job. It is given the questions only, never the code or
the issue, and answers each with an official source or as not found. It never makes a product decision.
_Avoid_: calling an agent that reads the project's own code a researcher

**Research pass**: one set of questions an agent of the job asked and the **Researcher**'s findings for it. Not a **Round**: a job keeps its
stage and its round while one runs.

**Worker source**: somewhere extra coding capacity comes from, besides the builder agent: today opencode sessions, an experimental
add-on. `workers.sources` lists them.

**Split**: the first pass of a **Job** with workers: it cuts the **Spec** into **Worker tasks**, briefs them and hands over. Not a **Round**: the round it starts goes on with
the **Foreman**.
_Avoid_: plan, which is what a **Queued** job without workers writes while it waits

**State** (in a brief): one condition that what a **Worker task** changes can be in, with what happens there, such as the last row removed. Not a job's stage.

**Foreman**: the agent that stands in for the builder when workers are on: it takes over after the **Split**, reviews the tasks,
merges what comes back, briefs the fixes of later rounds and writes `build.md`. Not a worker: it never claims a task, except one no worker took in time.

**Worker task** (a Task of the queue, in docs/workers.md): one small piece of a job, with a brief and the paths it may change,
that a worker claims and hands back. Not the software-factory skill's Task (a kind of work such as intake or review); the
queue's tasks are the pieces the build step is split into.

**Lease**: a worker's claim of a task, valid until its last heartbeat plus `workers.lease_minutes`. Without a heartbeat the
task is free again.

**Ledger**: the append-only list of every worker attempt (task, model, tokens if known, duration, outcome) and the foreman's
verdicts. The ranking's slots and the guards read it.

**Retro**: the agent that starts when a **Repeated cause** shows up, or when a person asks, with `retro.enabled`. It finds where the cause starts and makes a **Proposal**; the project's
worker texts it improves itself, in a small PR (docs/retro.md). Never edits code, tests or the guardrails.

**Ranking**: `.factory/workers/ranking.json`: the models in order, best first, each with the number of claims it may hold at once.

**Worktree**: the job's own checkout of its branch, in `.factory/worktrees/<job-id>`, so jobs never touch each other or
the user's checkout.

**Pilot**: the real GitHub jobs that prove a release, run in a repository set up only with `/factory init`: one **Job** that
merges itself, one that stops at `needs-info`, and one that escalates and resumes after a person's feedback.
_Avoid_: calling a single job, or one a person merged, a passed pilot.

## Clashes

Where the software-factory skill's word means something else than mjengo's, mjengo keeps its own and the skill's
meaning gets another name here.

- **Job** (the skill says to avoid it for a task): mjengo's job is one issue's whole life, from intake to merge, with its
  worktree, branch and one PR. It contains many task runs. Kept, because every script, folder and branch name uses it.
- **Runner** (the skill: the disposable machine a run executes on): mjengo's Runner is where checks run, local or remote,
  and it keeps results by content key between runs. The machine is a **Host**, which lasts across runs; the nearest
  thing to the skill's disposable runner is a host's per-run folder, deleted after the run.
- **Run** (the skill: one execution of a task): in mjengo a run is one execution of a check command by a Runner, and
  the **full run** is every suite once. One execution of an agent is a pass of its task, never "a run".
- **Code host** (the skill: Git host): mjengo's Code host is where a branch becomes a change and may be `none`, a merge
  into the local base; with GitHub it is the skill's Git host. Kept for the config key and ADR 0016.
- **Host** (the skill says to avoid it for a runner): kept; see Runner.
- **Dashboard** (the skill says to avoid it for the observability platform): kept as the name of the program; the
  platform is the slot it fills.
