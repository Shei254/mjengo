# 11. Remote hosts have one scheduler per machine

Status: accepted

## Context

A developer machine may run several projects' factories at once, and a server may serve several developers; one project's remote runner and another's shared test queue each solved a half.

## Decision

Milestone M3 (built, ADR 0015): hosts are listed in a machine-wide hosts file, each with light, heavy and end-to-end slots; one scheduler on the developer's machine, shared by every project's factory, places each run on a free host. The local runner uses the machine-wide test queue. Decided here so that M1's `run_check` seam does not assume one project or one host.

## Consequences

Nothing in M1 depends on it; the decision constrains the runner interface only.
