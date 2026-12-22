# Glossary

The words this project uses. Definitions only; how each works is in the code and in docs/adr/.

**Base**: the branch every job starts from and merges into (`base_branch` in the settings).

**Gate**: the deterministic check after a build round. It runs the round's checks in the job's worktree and writes
`PASS` or `FAIL` with the output; a failing build goes back to the builder and no reviewer sees it. A second gate, the
full run, runs every suite once the reviews pass, and a third before the merge.

**Host**: a machine that runs checks for a Runner. The local machine is a Host; remote Hosts are listed once per machine in
`~/.config/mjengo/hosts.json`, each with slots of kind light, heavy and e2e.

**Job**: one issue (a spec with its tickets, or a single ticket) taken through the pipeline, with its state in
`.factory/jobs/<job-id>/`, its worktree and its branch `factory/<job-id>`. One job is one pull request.

**Look**: a saved picture of a screen the change affects, taken by the project's own screenshot command so the UI
reviewers see what a user would. Optional; milestone M5.

**Queued**: the stage of a job whose spec names a file that a building job's spec also names. It holds no place and
waits until that job ends.

**Round**: one build → gate → review pass of a job. A job has at most `max_rounds`; a catch-up with the base that needs
new code, or feedback after an escalation, starts another.

**Runner**: what runs a check command on a worktree's exact content and returns its exit code, log and artifacts. The local
one runs it in the worktree behind the machine-wide test queue; the remote one places it on a Host with a free slot.
Results are kept by content key, so the same content is never tested twice.

**Spec**: the issue's tickets as one buildable document, `spec.md`, ending with the list of files the job changes. Also a
parent issue of at most `max_tickets` tickets that is labeled for the factory.

**Tracker**: where issues come from: GitHub Issues, or markdown files in `.factory/issues/`.

**Code host**: where a job's branch becomes a change: a GitHub pull request, or, with none, a merge into the local base
after approval.

**Worker source**: somewhere extra coding capacity comes from, besides the builder agent (opencode sessions, a second
Claude account). Add-ons, milestone M6.

**Worktree**: the job's own checkout of its branch, in `.factory/worktrees/<job-id>`, so jobs never touch each other or
the user's checkout.
