# 25. A new project's factory merges by itself, except what its settings hold back

Status: accepted. Replaces ADR 0021.

## Context

From 0.2.0 an approved job waited for a person unless the project turned `merge.auto` on. The suites, reviewers and approver turned out to
catch most faults, and an approved job often waited only for a command to be typed. But three things stood between that and merging unseen.
Only an agent, the approver, decided what needs a person, and no script held it to that. The merge waited only for checks that GitHub
*requires*, and a private repository on GitHub's free plan can't require any. And nothing looked at the base's own CI after a merge.

## Decision

- **`/factory init` suggests auto-merge; the built-in default stays off.** The answer is written to the config either way. A project that
  never chose, set up by hand or before the question existed, keeps waiting for a person after an update.
- **`merge.held_paths` always wait for a person**, whatever the approver decided. `factory-job` compares them with the branch's own changes,
  new, moved and deleted files included, and again right before the merge: catching up can carry a change into a file that the base has moved into a held folder.
  `.factory/config.json`, where the list is, is always one of them. A pattern that could hold nothing is refused. Init proposes a list from folder names, and the person corrects it.
- **The factory's own merge waits for every check on the PR**, required or not, until all have been finished for a minute, because GitHub shows a check
  only once it starts. For the same reason it also reads the workflow runs of the branch: one that ran for the commit before is still to come for this one. A red one goes to the builder. One that was cancelled or doesn't finish leaves the merge to a person.
- **Nothing merges by itself on a red base.** A workflow counts as red when its last *finished* run for a push to the base failed. A run that is
  still going, or was cancelled, says nothing: every suite has just passed on the merged code, and waiting for each run would stall the factory. A base whose CI can't be read counts as red.
- A job stopped by any of these goes to `awaiting-merge` with the reason, not to `needs-human`: nothing is wrong with it, and
  `/factory merge <n>` merges it. A person's merge is as it was: it waits only for what the repository requires.
- **The queue label becomes the person's go-ahead.** With auto-merge on, the rule init writes for new tickets has Claude ask before it adds the label.
- **Only `factory-job merge --asked` says that a person asked**, and only for the merge it starts. A plain `factory-job advance` can't, and a job that goes back to be built
  needs a new request.
- `merge` refuses a key it doesn't know, unlike the rest of the config: a misspelled `held_paths` would let everything through without a word.

## Considered Options

- **A person merges by default** (ADR 0021). We did this, and dropped it as the suggestion for new projects: it was right while nothing but an agent
  held a risky change back.
- **Turning the built-in default on.** The plugin updates by itself in some projects, and they would start to merge unseen without having chosen it.
- **Leaving it to the approver's rules.** They stay, for what no path shows, such as a product decision. An agent can misjudge; a path can't.
- **Holding a job as long as the base's CI runs.** Safer on paper. Where CI takes 90 minutes on one machine, it allows a handful of merges a day.
- **GitHub's own auto-merge** (`gh pr merge --auto`). It must be allowed in the repository's settings, and it merges whatever the base has become by
  then, not the commit the suites passed on.

## Consequences

An automatic merge takes at least a minute longer. A path list holds only what it names: code in a new folder merges by itself until someone adds it. Only GitHub
Actions counts for the base's CI, not a service that reports in another way. With no code host there is no CI to ask, and held paths are the only brake.
