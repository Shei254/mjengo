# 9. The agents are generic; what a project knows is in its config

Status: accepted

## Context

The agents it was adapted into named their project's glossary, its decision records, its prototype, its test commands and its security hot spots. None of it belongs in a plugin.

## Decision

The eight agents (intake, spec-writer, builder, four reviewers, approver) keep their roles and models (reviewer-ui on Sonnet). Each reads `context_files` first and its own `agent_notes.<name>` from `.factory/config.json`; the project puts its description, hot spots and escalation rules there. The UX and UI lenses run only for issues with the `ui` surface, and review from the diff when the project says nothing about how to look at a screen. The builder's stop hook ships as `hooks/hooks.json` because plugin agents cannot carry hooks in their own frontmatter.

## Consequences

A project is set up by writing prose in a JSON file, not by editing agent prompts; a prompt improvement reaches every project.
