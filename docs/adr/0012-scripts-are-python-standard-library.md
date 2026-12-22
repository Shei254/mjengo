# 12. The scripts are Python 3 standard library, on the plugin's PATH

Status: accepted

## Context

The state machine needs file locks, JSON, git and `gh`. It must run wherever Claude Code does, with nothing to install.

## Decision

`bin/` holds executable Python files with a `factory-` prefix (the directory is on the Bash PATH while the plugin is enabled, and the prefix avoids collisions); shared code is in `lib/`. Only the standard library is imported. They find the plugin through `${CLAUDE_PLUGIN_ROOT}`, falling back to their own location so tests run without Claude Code. The tests are pytest, which only developers need.

## Consequences

No build step and no dependency to break; the scripts can be run and tested directly.
