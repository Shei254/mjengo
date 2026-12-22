# 16. The code host is its own seam; with none, the branch merges into the local base

Status: accepted

## Context

ADR 0008 put issues and pull requests behind one tracker seam. Issues and pull requests are different services: a project can keep issues in files and still use GitHub PRs, or have GitHub Issues and no remote worth a PR, or have neither.

## Decision

`lib/tracker.py` holds two interfaces. A **tracker** lists the labeled work, reads an item as quoted data, comments, labels and unlabels, closes, links parent and children, creates. A **code host** opens a draft PR, marks it ready, comments, merges bound to a head commit, and reads state. GitHub implements both with the same `gh` calls as before. `MarkdownTracker` keeps issues in `.factory/issues/`. `LocalHost` is the code host of a repository with no GitHub remote (`code_host.type` `none`, or `auto` without a GitHub origin): no PR steps, and after approval the job's branch is merged into the local base through the same sync, the same merge gate and the same binding to the tested commit.

Markdown files take text from people, so nothing built from them reaches a shell, a file name is only a slug of letters and digits, and body and comment lines that look like a delimiter are stored escaped.

## Consequences

Where there is no PR, the factory closes the issues itself when the job merges. A GitHub PR's closing line is only used when the tracker is GitHub, so a markdown issue number is never written where GitHub would close an unrelated issue.
