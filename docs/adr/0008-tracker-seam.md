# 8. Issues and pull requests sit behind a tracker seam

Status: accepted

## Context

The factory reads issues, sub-issues, labels and PRs. Today that is GitHub through `gh`. Projects without GitHub, or wanting issues in the repository, need something else.

## Decision

`lib/tracker.py` holds every call to the tracker as a method; `factory-job` calls nothing else. `tracker.type` selects the class and any unknown value is refused with a message. Milestone M4 added markdown issues and a no-remote mode; see ADR 0016, which also splits the code host out of this seam.

## Consequences

The seam is a real class used by every command, not a stub. Adding a tracker touches `tracker.py` and nothing else in the scripts.
