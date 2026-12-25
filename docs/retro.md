# The retro

**Experimental:** it has not been run in a real project yet, and `/factory init` doesn't offer it.

An add-on, off by default (ADR 0019): `"retro": {"enabled": true}` in `.factory/config.json`. After each job merges, a
`retro` agent reads how the job went and makes the factory's own worker texts a little better. Nothing in the core needs it,
and with it off no retro runs and no file is written.

## What it reads

`factory-retro inputs <job-id>` lists exactly the inputs, and the agent reads nothing else: the job's rounds (the gate's checks,
the fixed check, the full run, the merge-failed notes), the reviews that asked for changes, `build.md`, `decision.md`, the user's
feedback, the job's worker tasks with their reports and tries, the worker ledger's rows for those tasks, the job's row in
`.factory/jobs/metrics.jsonl` and the rows before it, and its own log of earlier changes. Other jobs' tasks, reviews that passed and
other projects' tasks are left out. A row of `factory-metrics` has rounds, cost, minutes and findings per review; a job that built
tasks also has `rework_rate`.

## What it may change

On its own, only the project's own copies of the worker texts and its log: `.factory/workers/playbook.md`, `playbook-footer.md`,
`brief-template.md`, the worker prompts and `ranking.json` (reorder, easy-only, fewer slots, a model taken out), and
`.factory/retro/`. `factory-retro guard`, run in its worktree, lists what changed and refuses the rest: application code and tests,
`.factory/config.json`, any protected path, the plugin's scripts, agents and skill (the guardrails, and the retro's own prompt),
and a ranking change that asks for more (a model added or enabled, more slots).

Anything riskier is **drafted for you**, never applied: it goes in the job's `retro.md` under "Drafts for the user", with the file, the
exact change and why. The skill tells you about drafts when the retro returns.

## How a change reaches the project

The agent works in its own worktree on `factory/retro-<job-id>`, runs the project's round checks there, and with a code host
pushes the branch and opens a PR that goes through the project's checks like any other; it never merges it. Without a code host
it leaves the commit on that branch and pushes nothing. At most three changes a run, each naming its evidence, each fixing a cause
seen at least twice.

## Undoing itself

Each change is logged in `.factory/retro/changes.json` (topic, the job it started after, files, cause, the number it should
improve, the commit) with the status `watching`. At every retro, `factory-retro judge` compares the `retro.window` (3) jobs
merged after the change with the same number of jobs up to it, on every metric (worse means more than 10% higher):

- fewer than `window` jobs since: `waiting`; nothing worse: `kept`;
- something worse: `undo`. The agent reverts the change, marks it `undone` with the numbers, and `factory-retro add` refuses
  that topic from then on.

## Settings

| Key | Default | |
| --- | --- | --- |
| `retro.enabled` | `false` | Run the retro after each merge. |
| `retro.window` | `3` | Jobs compared before and after a change. |
