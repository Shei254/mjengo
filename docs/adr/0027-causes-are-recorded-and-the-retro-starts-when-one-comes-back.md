# 27. Causes are recorded, and the retro starts when one comes back

Status: accepted. Built so far: the record, the dashboard's Causes view, the retro's start and its proposals. Not built yet: judging a change by its cause (a change of a worker text is still
judged as in ADR 0019), narrowing an escalation rule, and counting mjengo's own flaws across projects.

## Context

The retro of ADR 0019 ran after each merge, read one job, and could edit only the worker texts. What cost RuleTap most of its extra rounds (flaky tests, a loaded server, a
broken base) showed only across jobs, and could not be fixed in those texts. It judged its changes by the average cost, rounds and minutes of three jobs before and after,
where one job costs up to four times another. The research behind this is in [self-improvement.md](../self-improvement.md).

## Decision

- **Every lost round, stop and end of a job is recorded** by `factory-job`, without an agent, whether the retro is on or not.
- **Facts match by script, prose by a shared list.** Failed runs match by test, by suite with its verdict, or by the pull request's check. Findings, feedback and the approver's stops get a named
  cause from the project's list. An agent can't change a verdict of the script.
- **The retro starts when a cause hits a second job**, or when a person asks. Imported jobs are background and start nothing alone.
- **It may diagnose anything, and proposes everything outside the worker texts.** Proposals wait on the dashboard for accept, decline or later, three open per project at
  most. Nothing leaves the machine and no issue is made before a person accepts. It never merges.
- **A change is judged by its cause.** When the cause stays away for 10 finished jobs, the change is kept, and shown as "not seen in 10 jobs", not as fixed. When it returns, a
  worker text is reverted and a proposal opens again. Averages are shown and decide nothing.
- **It may propose to narrow an escalation rule** after five stops in a row by that rule without a requested change, marked as loosening a check. Never one about security, personal
  data or money, and never to remove one.
- **Only mjengo's own flaws are counted across projects**, in a file on this machine. A project's causes stay in that project.

## Considered Options

- **The retro of ADR 0019**: one job at a time, worker texts only, judged by averages. Too narrow for the causes we found, and too noisy to judge.
- **An AI judge that scores every run**, as Warp does. The gates and the reviews already say more, and more reliably.
- **Replaying old jobs with and without a change.** The strongest test, but $50 to $200 a change at RuleTap's prices, and noisy with few jobs.
- **Filing issues directly.** It fills the tracker with what nobody agreed to, and would post details of private projects on mjengo's public repository.

## Consequences

Ten quiet jobs are weak evidence for a rare cause. A change that stops its cause but makes jobs slower or dearer goes unnoticed unless a person reads the trend.

Agents may give one cause two names, so a repeated one can be noticed a job or two late. The retro tidies the list.
