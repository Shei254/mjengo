# 4. Never test the same content twice

Status: accepted

## Context

The builder's own run, its stop hook, the gate and CI all run the same tests on the same files. A full run can take most of an hour.

## Decision

A result is kept by content: when the worktree holds nothing uncommitted and its git tree already passed every suite (`.factory/jobs/.green-trees`), neither the round checks nor the full run run again. Full runs take turns through a lock, unless the content already passed. A red result is never kept. The runners of M3 extend the key to single commands.

## Consequences

A rerun after an unrelated failure costs nothing; a changed tree always runs.
