# Research

Some issues hang on a fact that is not in the repository: what a payment provider's API sends, whether a library version supports a
call, what an app store demands. Without a way to look it up, an agent answers from memory, and a wrong memory gets built. So an
agent that lacks a fact can ask, and one other agent, the **researcher**, looks it up.

## How it goes

1. Intake, the spec writer or the builder (or the foreman) writes up to five questions in the job's folder and stops. Intake is the
   usual one to ask, so the answers are there before the spec is written.
2. `factory-job research` checks the questions. It refuses code, paths on your machine, what looks like a secret, and the project's name.
3. The researcher (Sonnet) gets the questions and the path of the file to write, nothing else. It has web search and page reading and no way
   to read files. A hook lets it write that one file, and stops a search or an address that holds the project's or the job's name. It answers each question from an official source, with the link, or says `NOT FOUND`.
4. `factory-job researched` checks that every question has an answer with a source, or `NOT FOUND`, and posts the findings on the issue.
5. The agent that asked goes on. When a question has no official answer and the work depends on it, the job stops before anything is
   built on a guess and asks you: at `needs-info` from intake or the spec writer, at `needs-human` from the builder.

A job gets **two passes** in all. Most jobs need none, and then none runs and nothing is spent.

It answers facts, never product decisions: those still come to you as a question on the issue.

## What leaves your machine

The questions go to Claude Code's web search and page reading, and so to the sites it opens. The agents are told to leave code, secrets and
names out, and the script refuses what it recognises. It can't recognise everything: a question may still say what your project is about ("which
Stripe event says that a payout arrived?"). When the name of your repository is one plain word (`payments`), only its full name with the
owner is refused. Claude Code also shows the researcher, like every agent, your
branch, git user name, changed file names and last five commit titles; it is told never to search with them. To keep even that from it, set
`"includeGitInstructions": false` in the project's Claude Code settings. On a public repository the findings are public, like every comment of the factory.

The agents that work on your code have no web tools, but they do have a shell, as before. They are told to download only what the job needs (a
package, a file whose address the research found) and to send nothing out. That is an instruction, not a lock.

## Settings

On by default. To turn it off:

```json
{"research": {"enabled": false}}
```

When the work depends on a fact nobody has, intake and the spec writer then ask you, and the builder stops as blocked.
The web tools may ask for your permission the first time; allow `WebSearch` and `WebFetch` in the project's Claude Code settings to run
unattended.

The researcher doesn't read `context_files` or `agent_notes`: it isn't told about the project. Its cost is counted in the job's, without
the search fees and the small model Claude Code reads pages with: a pass of two questions was $0.11 in the job's count and about $0.15 in all.
In the first pilot job, five questions were $0.14 of the $2.06 the job was counted at.
