# Brief: <title> (task <id>, job <job-id>)

<!-- The foreman fills every <placeholder>, deletes unused lines and keeps the section order. At most ~150 lines.
     The queue fills {id}, {worktree}, {branch}, {base}, {base_sha} and {report} when a worker claims the task.
     Mark a task --easy only when it is one or two files with a pattern to copy and nothing left to decide: a model
     with a short record gets only those. -->

## Goal
<At most 3 lines: the behaviour that changes, in the project's glossary terms, and the one visible result that proves it.>

## Context to read
Read exactly these, nothing else.
- `<path>` lines <a>-<b>: <why: the pattern to copy / the type to use / the rule>
- Existing pattern to copy: `<path>:<symbol>` (copy its shape; don't invent another)
- Decisions already made (don't revisit): <names, error codes, paths, column names, version numbers, keys>
- Base: {base} at {base_sha}; your branch contains it.

## Files to touch
Edit or create only these. They are the task's allowed paths (`factory-task add --allow`), and the fixed check
refuses anything else. Any other file: stop and block.
- Create: `<path>` (<what>)
- Edit: `<path>` (<what, which symbol>)
- Test: `<path>` (<new | add to existing>; never remove existing tests or assertions)
- Delete: <none, or the path, also given to --allow-delete; a test file as "path: why">
Read-only, don't edit: `<paths, including generated files>`

## Steps
Tests first. One file per step. Commit after each step, then send a heartbeat.
1. Test, in `<test path>`: write `<ExactTestName1>` (<what it asserts, with the concrete input and expected value>). Run <verify command>. Expect RED with: <expected failure reason>.
2. Edit `<path>`: <exact change: signature, behaviour, error case>. Commit: `<subject>`.
3. Test, in `<path>`: add `<ExactTestName2>` for the failure twin: <invalid, unknown or forbidden input -> expected result>. Run, expect GREEN.
4. Final step: run every Verify command on the final commit.

## States
<!-- Every state that what this task changes can be in, found in the code it touches: what opens, closes, clears, hides or reuses it. On a screen: nothing to
     show, loading, failed, refused, the last row removed, a row added or removed while errors show, a kept value whose source changed, edited as well as read, open
     beside another form, each width, dark mode. Elsewhere: a blank or missing value, the same call twice or two at once, a record already in its last
     state. Only what can happen, and each with its test in Steps. When nothing has more than one state: `None: <why>`. The queue refuses a brief without this section. -->
- <state>: <what the person sees or the code does> (<ExactTestName>)

## Verify
Expected: the command's own last line.
| Command | Expected |
|---|---|
| `<command with the exact test pattern>` | <exact summary line> |
Known failures that are not yours (don't fix them, don't list them as done): <list or none>

## Out of scope
- <what a model might be tempted to do: refactor X, add Y, handle Z (that is task <other id>), style changes>

## Stop if
- <a file or symbol named above doesn't exist or differs from the description>
- <a decision is missing>
- <a step needs a file not listed>
- <a listed test can't be made red first>
Then block with the reason.
