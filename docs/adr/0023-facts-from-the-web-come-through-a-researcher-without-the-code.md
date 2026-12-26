# 23. Facts from the web come through a researcher that doesn't see the code

Status: accepted

## Context

No agent of the factory could look anything up. A job that hangs on a fact about something outside the project was built from the
model's memory, or stopped to ask a person something a page of documentation says.

The obvious fix, web tools for the agents that need them, puts three things together in one agent: the private code, text from strangers,
and a way to send something out. A page that tries to direct the agent could then get at the code and carry it off in a search.

## Decision

- One agent, the **Researcher**, has the web tools. It gets questions and the path of the file to write: no issue, no code, no project
  instructions, no way to read a file. A hook lets it write that file and no other, and refuses a search or an address with the
  project's or a job's name, which the path holds.
- The agents that see the code have no web tools, and are told not to read web pages with the shell instead. They ask in `questions.md`; a script
  checks the questions before they go out. They may still download with the shell what the job needs: a package, or a file at an address that the
  research, the issue or the project names.
- Research runs only when an agent asks. A job gets two **Research passes** of at most five questions, whoever asks.
- An answer needs an official source, or it is `NOT FOUND`. When the work depends on a question without an answer, the job goes to a person
  before anything is built on it. The spec stage can therefore send a job to `needs-info`, which only intake could before.
- The findings are posted on the issue with their links, so a person can check what the job was built on.

## Considered Options

- **Web tools for intake, the spec writer and the builder.** Simpler, and they would ask better follow-up questions, but see Context.
- **A research stage every job passes through.** Most jobs need no outside fact, and each would pay for the pass.
- **Research done by a cheaper model through the workers.** Workers are optional and have the web blocked for the reason above.

## Consequences

Claude Code itself shows every agent the git status: the branch, the git user's name, the names of changed files and the titles of the
last five commits. It has no switch for one agent, so the researcher sees them and is told to send none of it out. The hook doesn't know them.

The researcher can misread a question, since it can't look at the code behind it; the limit of two passes leaves one more try. The check on
the questions knows patterns, not meaning: a question can still tell the web what a project is about. A project that can't have that turns
`research.enabled` off. The spec writer, the builder, the reviewers and the approver still have a shell, which can reach the
network as before. In the first pilot job three of them used it to copy the data the job needed from the address the research had found.
So this is a division of work and a rule, not a sandbox: only the researcher's own limits are enforced.
