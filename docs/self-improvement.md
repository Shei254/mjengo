# How the factory could improve itself: what we read

Read on 2026-12-29, for ADR 0025 and 0026. Numbers are the sources' own; none was checked by us.

## What others do

| Source | What it does | What it reports |
| --- | --- | --- |
| [Warp, a self-improving factory](https://www.warp.dev/blog/build-self-improving-software-factory) | AI judges score finished runs. A scheduled agent reads the failed ones, at least 10 at a time, and opens PRs that people merge | Shows no before and after of a real change |
| [Warp, the missing loop](https://www.warp.dev/blog/engineering-self-improving-software-factories) | The agent is told to redraft a rule, not to add one | Says agents "pile on addendums" |
| [Warp's guide](https://docs.warp.dev/guides/agent-workflows/build-a-self-improving-agent) | Once a week, learns from what maintainers corrected | None |
| [Neon](https://neon.com/blog/we-let-a-software-factory-work-on-database-storage-for-a-month) | Moved its loop from prompts into code; lessons come from patterns in review comments | "Prompts are suggestions, hooks are guarantees." Review took 69% of its tokens |
| [Port](https://www.port.io/blog/self-improving-ai-software-factory) | People approve each edit; widening permissions stays with a person for good | None from a real factory |
| [Self-Harness](https://arxiv.org/html/2606.09498v1) | Keeps a change only when neither of two sets of tasks gets worse | Held-out pass rates up by 14 to 21 points on 64 benchmark tasks |
| [A factory across six repositories](https://arxiv.org/html/2611.38501v1) | Rules and proposals, each approved by a person | The harness found none of its own 10 gate defects, a second agent found 8. Human work per task rose from 0.40 to 1.50 |
| [Evaluating AGENTS.md](https://arxiv.org/html/2602.11988) | Compares agents with and without context files | No general gain in success, over 20% more cost |

Not read: [AutoSaddler](https://arxiv.org/abs/2608.23041) beyond its abstract, and [a post on learning after the merge](https://weblog.plexobject.com/archives/8150), whose site did not answer.

## What our own jobs showed

33 jobs in three projects, read from their job folders.

- RuleTap: nine full or merge runs failed. By the build notes, eight were not caused by the job's code (job 006 was). These notes are the agents' own words.
- Job 003 got its kept failure back without a new run, and lost a round to it.
- One GitGuardian incident stopped two jobs.
- Merged RuleTap jobs cost between $4.71 and $21.01, so averages over a few jobs say little about a change.
- Wheels & Rides: seven of eight merged jobs were escalated. None of the five answered on the dashboard asked for a change, but the emulator run of job 004 found two real faults.

## What we took from it

- Look for causes across jobs, not within one. Two jobs are enough here, where most evidence is a failed run and not a judge's score.
- Prefer a check in code to a sentence in a prompt, and a better rule to one more rule.
- A person approves, and the number of open proposals has a limit.
- Judge a change by whether its cause comes back. With 2 hits in 9 jobs, a cause stays away by luck in 28% of all runs of 5 jobs, and in 8% of all runs of 10.

Left out for now: AI judges for every run, replaying old jobs, and copying lessons from one project to another.
