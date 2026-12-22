# 7. A build in a worktree changes nothing outside it

Status: accepted

## Context

Worktrees share the machine with the user's checkout and with each other. One adopting project found that installing a module from a worktree into the shared local Maven repository handed one job's unmerged code to every other, and that `rm -r node_modules/` through a link emptied the main checkout.

## Decision

The builder's prompt forbids installing, publishing or writing into any cache or repository shared with the user or other worktrees, and forbids writing through or deleting linked folders. `worktree.link` links dependency folders from the main checkout into each worktree; `factory-job unlink` removes the links and only the links before a dependency change installs in the worktree; `worktree.rules` carries the project's own rules.

## Consequences

The language-specific details (which cache, which package manager) are the project's, in its config, not the plugin's.
