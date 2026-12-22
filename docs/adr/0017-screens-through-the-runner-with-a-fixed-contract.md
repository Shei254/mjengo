# 17. Screens are taken through the runner, by a fixed contract, from names that are checked

Status: accepted

## Context

ADR 0013 made looking at screens the project's own command, and optional. Three questions were left: how a command that
needs a browser and a built app runs on a remote Host, how the builder and the reviewer agree on file names, and what to
do with screen names that come from an issue.

## Decision

- The screenshot command (and a reference command) runs through `run_check` like any other check, kind e2e, so the runner
  decides where and the saved pictures come back in the artifacts folder. Nothing in the plugin names a browser tool.
- The contract is environment variables and file names: `MJENGO_SCREENS`, `MJENGO_SIZES`, `MJENGO_SCREENS_DIR` in;
  `<stem>@<width>.png` out. A reference is a folder of images with the same names (a text value, or `{"folder": ...}`) or a command with the same
  contract (always `{"command": ...}`: a text value is never run, so a mistyped or ignored folder means no reference).
  Pairs are two files, `<stem>@<width>.reference.png` and `<stem>@<width>.built.png`, which sort together and need no
  image tooling in the plugin.
- Screen names come from the spec's `## Screens` section and so from an issue: they are checked against a small alphabet
  (no spaces, quotes, `$`, `..`, leading `-`) and reach the command only through the environment, and file names only
  through the stem. Symlinks in a reference folder or in fetched artifacts are ignored, and a fetched `screens` folder that is itself a
  symlink counts as empty, so a host can't make the plugin read local files.
- The UI reviewer `ui` is routed only when `screens.command` is set; the UX reviewer is not affected.

## Consequences

A project adapts its own tool with a few lines that read the variables. A project without the command loses only the
picture-based review, and the docs and the route output say so. Names a project wants that the alphabet refuses (query
strings, spaces) need a named alias in its command.
