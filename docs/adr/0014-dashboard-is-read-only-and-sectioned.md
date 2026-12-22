# 14. The dashboard is a read-only local page with sections

Status: accepted

## Context

An earlier dashboard also showed worker usage, devserver load and the retro. Those depend on add-ons.

## Decision

`factory-dashboard` serves one page and `/api/state` on 127.0.0.1, read-only, from the job files. The page shows Overview and Jobs. Further sections (runner load in M3, worker usage in M6) join the server's `SECTIONS` table when their milestone lands; one failing section never blanks the page.

## Consequences

What is shown matches what exists.
