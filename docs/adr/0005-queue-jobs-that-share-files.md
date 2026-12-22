# 5. A job waits while a building job names the same files

Status: accepted

## Context

Two jobs that change the same file meet in a conflict at the merge, or merge cleanly into something neither tested (found in wheels_and_rides, where two migrations with one version merged without a conflict).

## Decision

A spec ends with a `## Files` list of the paths the job changes. Between spec and build, `factory-job advance <job> build` compares it with the spec of every job at build, gate, review, approve or merging, and refuses on a shared path; the job goes to `queued` with the job it waits for. A queued job holds no place; its worktree is brought up to the base of the day it starts. Jobs at spec or queued are never compared, so two jobs never wait on each other. `queue.ignore_files` lists files most specs name.

## Consequences

Fewer conflicts at the merge, at the price of some jobs starting later. A spec that forgets a file can still collide: the catch-up of ADR 0006 is the net.
