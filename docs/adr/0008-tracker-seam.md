# 8. Issues and pull requests sit behind a tracker seam

Status: accepted

## Context

The factory reads issues, sub-issues, labels and PRs. Today that is GitHub through `gh`. Projects without GitHub, or wanting issues in the repository, need something else.

## Decision

`lib/tracker.py` holds every call to the tracker as a method; `factory-job` calls nothing else. `tracker.type` selects the class; only `github` exists and any other value is refused with a message. Milestone M4 adds markdown issues in `.factory/issues/NNNN-title.md` (status, label and parent in a header; intake writes its decision into the file) and a no-remote mode that merges into the base after approval.

## Consequences

The seam is a real class used by every command, not a stub. Adding a tracker touches `tracker.py` and nothing else in the scripts.
