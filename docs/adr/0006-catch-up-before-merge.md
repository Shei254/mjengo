# 6. A job catches up with the base before it merges, and is reviewed again only if code was written to fit

Status: accepted

## Context

By approval the base has moved. A clean git merge proves nothing: a call into a method the base renamed merges without a conflict.

## Decision

`factory-job merge` merges the base into the branch and runs every suite on the result, again while the base moves (at most `sync.max_attempts`, then a human). If the merge is clean and the suites pass, nothing new was written and the PR merges with no new review. Otherwise the job goes back to the builder with `merge-failed.md`; the builder's code is new, so that round is reviewed and approved again. The approver records the commit it read (`Head:`); the merge refuses a branch with any commit of its own after it.

## Consequences

The reviewers' time goes where unreviewed code is. The base can never move a job into a merge nobody tested.
