# 22. The queue label approves an issue's text as it stood when it was added

Status: accepted

## Context

Only people with triage access can label an issue, so the label was called the trust boundary. But the factory read the text when
the job started, not when the label was added. On a public repository the author of an issue can edit it, rename it or comment on
it at any time, and an issue template can add the label by itself. The agents that read that text write code and run commands.

## Decision

- The label counts only when a person who can label issues added it, and it approves the text as it stood then.
- When an **Outsider** has changed the issue, one of its tickets or its parent since, or commented on it as its author, the
  factory takes nothing from the issue. It says who changed what and waits.
- A person approves the new text by adding the label again, on GitHub or with `/factory ok <n>`. An outsider's answer to a
  `needs-info` question needs that too.
- The check is made where the text is read into `issue.md`, after the read, so nothing gets in between the two.

## Considered Options

- **Keep a copy of the text at labelling time.** Nothing runs at that moment: there is no server, only a session a person starts.
- **Leave out what an outsider added and go on.** A comment can be left out, an edited body can't, and the builder would work
  from half of a conversation.

## Consequences

One extra step when an outsider answers a question. What an outsider changes between a person's reading and their OK is approved
with it, as it is when a label is added on GitHub: the OK covers the text as it is at that moment. A tool that copies issues in from elsewhere and edits them as an app holds
its issues up in the same way. The orchestrator gives the link and doesn't read the held text: it is not approved for it either.
Issues in markdown files are not checked: changing one takes a commit.
