# Companion skills

mjengo works alone. It can also use a companion plugin: [mattpocock/skills](https://github.com/mattpocock/skills) by Matt
Pocock, licence **MIT** (the licence of mjengo is GPL-3.0; the two are separate plugins, and mjengo only names the
companion's skills, it never contains their text). Install it, switch it on, and each agent uses the matching skill for
its step; without it, or with it switched off, every agent works exactly as its prompt says.

## What it adds, per agent

| Agent | Companion skill | Used for |
| --- | --- | --- |
| builder | `tdd` | building each acceptance criterion test-first |
| builder | `diagnosing-bugs` | finding the cause when the round's checks or the gate come back red |
| reviewer-code | `code-review` | the Standards and Spec axes as the review's checklist |
| reviewer-code | `codebase-design` | vocabulary for modules, seams and duplication |
| retro (arrives with the worker add-ons, M6) | `writing-for-agents` | when it edits prompts |
| the orchestrator's `/factory <new feature>` | `grilling` | sharpening a feature with you before its issue is created |

Each agent's prompt has a "Companion skills" section: the skill is used only when `companions.enabled` is true in
`.factory/config.json` **and** the Skill tool offers it. Each agent's own output contract wins over anything a companion
skill says: the files it writes and its one-line reply stay as its prompt gives them, and nothing a skill would publish,
post or label happens (the orchestrator does that through the scripts).

At the tested commit the companion marks `to-spec`, `to-tickets`, `triage` and `grill-with-docs` as skills only a person can
run (`/to-spec` and so on typed by you); Claude Code never offers them to a model, a subagent or this plugin's orchestrator. mjengo
therefore names none of them to an agent: only skills a model can load are used (the table above). You can run those
four yourself before filing an issue.

## Install

From the companion's README, for Claude Code:

```
claude plugin install mattpocock-skills@claude-plugins-official
```

or, from its own marketplace:

```
claude plugin marketplace add mattpocock/skills
claude plugin install mattpocock-skills@mattpocock
```

The plugin updates itself. `/factory init` offers the install (it asks, and never installs without a yes) and writes
`"companions": {"enabled": true}` or `false` to `.factory/config.json`. By hand, set that key. Its README also suggests running
`/setup-matt-pocock-skills` once per repository; mjengo does not need it.

## Tested with

mattpocock/skills at commit `6634aff3416b6cd9cc6ac825ab68349096ff35eb` (plugin `mattpocock-skills` 1.3.2, default branch
`main`, read 2026-12-22). A newer version should work: the agents only name skills, and fall back when one is missing.
`lib/companions.py` holds the same commit, the skill names and the commands.
