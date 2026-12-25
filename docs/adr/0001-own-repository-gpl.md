# 1. The plugin lives in its own repository under GPL-3.0

Status: accepted

## Context

The factory began as zazencodes' GPL-3.0 reference, was adapted inside two different projects, and the copies drifted. Fixes made in one never reached the other.

## Decision

One public plugin repository, `Shei254/mjengo`. It went public after one real job, which a person merged; the Pilot that GLOSSARY.md defines is what `0.2.0` waits for. It is GPL-3.0 (LICENSE holds the full text), because it is derived from a GPL-3.0 work; NOTICE credits the reference and names what was derived and changed. The projects install it as a Claude Code plugin through a marketplace file in the same repository.

## Consequences

Every project gets the same fixes by updating the plugin. Anything derived from the plugin must be GPL-3.0 too; a commercial or closed use needs the reference author's permission.
