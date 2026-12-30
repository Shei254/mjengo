# The retro

**Experimental:** it has not been run in a real project yet, and `/factory init` doesn't offer it.

An add-on, off by default (ADR 0027): `"retro": {"enabled": true}` in `.factory/config.json`. When something costs a second job a round, an agent finds out where it starts and
proposes a fix. Nothing in the core needs it, and with it off no agent runs and no file is written. The record of causes is kept either way ([causes.md](causes.md)).

## When it starts

- **By itself**, when a job finishes and `factory-retro due` finds a cause that has hit two jobs or more. Causes from imported jobs alone start nothing. A cause it looked into comes up again only
  when it hits another job.
- **When you type `/factory retro`.** That also takes causes from old jobs, and ones you declined before.

It takes three causes at a time, and none while three proposals wait for you. It runs in the background and holds up no job.

## What it proposes

Its proposals wait on the dashboard, on the **Causes** page, with their whole text. Until you accept one, nothing is posted, no issue is made and nothing changes.

| Proposal | When you accept it |
| --- | --- |
| An issue in this project | It is created with the queue label, so the factory builds it |
| A change of the factory's settings: `.factory/`, or a context file such as AGENTS.md | A pull request with exactly the change you read. You merge it. Without a code host, a commit on `factory/retro-<id>` |
| A flaw in mjengo itself | An issue with exactly that text in mjengo's **public** repository, under your GitHub name |

**Before a text goes to mjengo's public repository, read it for anything private.** The script refuses the project's name, its owner, your user name, job ids, issue numbers, links, email addresses and
paths in your home folder. It can't know a customer's name or what your project is about.

**Later** puts a proposal away until its cause hits another job. **Decline** ends it: the cause starts nothing by itself again.

Your Claude session carries out what you accept, with `factory-retro carry-out <id>`. With no session open, that happens at the next `/factory run`. When it doesn't work, for example because the file
has changed since, the page says why.

`factory-retro proposals` lists them all. They are in `.factory/jobs/proposals.jsonl`, on your machine only.

## Texts it changes itself

Only the project's own copies of the worker texts and its log: `.factory/workers/playbook.md`, `playbook-footer.md`,
`brief-template.md`, the worker prompts and `ranking.json` (reorder, easy-only, fewer slots, a model taken out), and
`.factory/retro/`. `factory-retro guard`, run in its worktree, lists what changed and refuses the rest: application code and tests,
`.factory/config.json`, any protected path, the plugin's scripts, agents and skill (the guardrails, and the retro's own prompt),
and a ranking change that asks for more (a model added or enabled, more slots).

Anything else becomes a proposal.

## How a change reaches the project

The agent works in its own worktree on `factory/retro-<run>`, runs the project's round checks there, and with a code host
pushes the branch and opens a PR that goes through the project's checks like any other; it never merges it. Without a code host
it leaves the commit on that branch and pushes nothing. At most three changes a run, each naming its evidence, each fixing a cause
that hit at least two jobs.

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
| `retro.enabled` | `false` | Look into causes that come back. |
| `retro.window` | `3` | Jobs compared before and after a change of a worker text. |
