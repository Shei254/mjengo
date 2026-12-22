# 5. A job waits while a building job names the same files

Status: accepted

## Context

Two jobs that change the same file meet in a conflict at the merge, or merge cleanly into something neither tested (found in a project that adapted the factory, where two migrations with one version merged without a conflict).

## Decision

A spec ends with a `## Files` list of the paths the job changes. Between spec and build, `factory-job advance <job> build` compares it with the spec of every job at build, gate, review, approve or merging, and refuses on a shared path; the job goes to `queued` with the job it waits for. A queued job holds no place; its worktree is brought up to the base of the day it starts. Jobs at spec or queued are never compared, so two jobs never wait on each other. `queue.ignore_files` lists files most specs name.

A building job holds the files its spec names and the files it has really changed (git diff of its branch against the merge base with the base branch, in its worktree). In a project with no workers beyond Claude, `factory-job queue` lists a queued job without a `plan.md` as `plan`: the spec-writer writes the plan during the wait, and the builder reads it.

## Consequences

Fewer conflicts at the merge, at the price of some jobs starting later. A spec that forgets a file can still collide: the catch-up of ADR 0006 is the net.
