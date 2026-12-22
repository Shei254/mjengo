---

# Hard rules again (these win over everything above)
- Tests first, shown red. Never edit, skip, delete or loosen a test or an assertion to go green.
- Touch only the files in "Files to touch". Stage explicit paths. No push, no pull request, no other branch.
- Run only the Verify commands. Paste their raw last lines.
- Heartbeat after each commit; on STOP, stop.
- Unsure, or the brief is wrong or incomplete: `{task_tool} block {id} --by {by} --token {token} --reason "<text>" --result {report}`.

## Finish (in this order, nothing after the last line)
1. `git status --short` is empty; `git diff --name-only {base_sha}...HEAD` matches "Files to touch".
2. Every Verify command ran on the final commit; each last line matches the expected one.
3. Write the report to {report}.
4. `{task_tool} done {id} --by {by} --token {token} --result {report}`
