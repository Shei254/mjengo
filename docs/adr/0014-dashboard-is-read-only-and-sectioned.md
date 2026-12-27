# 14. The dashboard is a local page with sections

Status: accepted, revised for 0.5.0 and 0.6.0; the part "read-only" is replaced by [ADR 24](0024-questions-are-answered-on-the-dashboard.md)

## Context

An earlier dashboard also showed worker usage, devserver load and the retro. Those depend on add-ons. The first one here listed the jobs'
stages and files, and left it to the reader to work out where a job stood, why it was sent back and what it waited for.

## Decision

`factory-dashboard` serves one page on 127.0.0.1. It writes nothing but the answers of ADR 24. The page answers, in this order: what needs a person, where each job
stands on the eight steps from intake to merge, and what comes next. Every job has a page of its own with what happened, who worked when,
what each agent cost, its worker tasks and its files.

- The server's `SECTIONS` are the jobs, the machine's test queue, the workers (only with the add-on) and the labelled issues without a job.
  Each is computed and kept on its own, so a failing section never blanks the page.
- It reads the job files, Claude Code's transcripts (times, models and token counts, never what was said), the worker queue and the test
  queue. The issues without a job are the one thing it asks the tracker, in the background and at most every two minutes.
- The step a job is at comes from `steps` in `job.json`, which `factory-job` writes when a job gets to a stage and when the full run
  starts. Nothing else reads it, so the state machine still has one state: `stage`. For jobs from before 0.5.0 the times come from when
  the agents' files were written.
- What is slow is measured against what the same command usually took, from the test queue's own log of every run on the machine: 1.5 times the
  middle of its last 20 runs, a minute more, and longer than any of them. A fixed limit would call a long suite slow every day and miss a short one that
  hangs. The Tests view adds the project's slowest checks, the slowest test files as the test tools wrote them in the kept output, and the
  latest runs. How busy the running test is comes from `/proc`, so work that runs in a container doesn't count.
- The check script says which check is on in `round-N/running.json`. The gate makes that file and takes it away.
- Apart from answering questions, the page has no buttons that act. It gives the command to type instead, because merging and approving belong to the
  person's own session.
- The page is one file without a framework, and its font (Archivo, under the SIL Open Font License) comes with the plugin. Nothing is loaded from
  elsewhere. The page sets text only, never HTML, and a policy header stops scripts in a job's files, which hold other people's words.

## Consequences

What is shown matches what exists. The transcripts' format is Claude Code's own and may change: then the page loses times and costs of
agents, not the jobs.
