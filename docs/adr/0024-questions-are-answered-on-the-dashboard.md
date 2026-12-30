# 24. A job's questions are answered on the dashboard

Status: accepted

## Context

A job stops for a person at `needs-info` and `needs-human`. The question was free text in a file, and the answer had to be typed in Claude or on the issue. The
person had to work out what the choices were, and any reply to a stopped job started a new build round, even "all of that is fine".

## Decision

- **Questions have a form.** Intake, the spec writer, the builder and the approver write a numbered question with 2 to 4 choices, one of them recommended with its reason,
  or `[ ]` for something only a person can look at. `factory-job` sends an agent back once when a question gives nothing to choose from. The form is plain Markdown, so the
  same text still reads well on the issue or the pull request. Text without that form, from an older job or a script, is shown whole with one box.
- **The page keeps answers, and does nothing with them.** `POST /api/job/<id>/answer` writes `answers.json` in the job's folder. `factory-job answer`, run by the person's
  Claude session, acts on it, so there is still one writer of a job's state.
- **What the answers ask for decides what happens.** The approver marks the choices that need a change. When none was chosen, the job goes to `awaiting-merge` with the
  branch as the approver read it. Otherwise it goes back to be built with the answers as feedback. A person's own words always count as a change, because a script can't judge them.
- **Answers to an issue's author question go on the issue** as a comment from the person who runs the factory, as when they answer in Claude. `factory-job answer` then records
  in `job.json` which question was answered, because the job may have to wait for a free place or for someone to read a changed issue. Until it leaves `needs-info` that question is not
  asked again: the page shows the answers, the server refuses others, and nothing is posted twice. A change of mind is a comment on the issue, which intake reads.
- **Questions can change while the job waits.** A check may be done after the approver wrote its questions, and fail. `factory-job ask` puts what was found and the questions it leaves in
  their place, keeps the old ones as `decision-<k>.md`, and sets aside answers that were given to them. Without it the page asked for something already settled, and a click on "it is
  right" could have led to a merge of what the check had found broken.
- **A choice can drop the job.** `(drops the job)` closes the pull request without a merge, as `factory-job reject` does. The page says so before the answers are sent.
- **A session listens.** The page can't start Claude. The orchestrator keeps `factory-job listen` running in the background, and Claude Code wakes a session when such a command
  ends. With no session open, the answers wait for the next `/factory run`, and the page says which of the two it is.
- **Only the page may send.** The server takes an answer only when the browser says it comes from this very page (`Origin`), as JSON, for a question the job still asks. Another
  website has its own origin, and a job's file, served sandboxed, has none.
- **A merge is not an answer.** It is hard to undo, so it stays a command the person types in Claude.

## Considered Options

- **The page runs `factory-job` itself.** Quicker, but a web request would then comment on GitHub and move jobs, and the next step needs Claude anyway.
- **The page starts Claude without a window.** It would spend money and act with permissions that nobody sees.
- **A model reads free answers and judges whether they ask for a change.** One more thing that can be wrong about what a person meant; the page says beforehand what an answer
  will do.

## Consequences

A program on this machine that runs as the same user can write an answer, just as it can write any file of a job. An answer can therefore send a job on, but not merge it.

The approver decides which choices need a change. When it marks one wrongly, the branch waits at `awaiting-merge` without that change, and the person sees it there before they merge.
