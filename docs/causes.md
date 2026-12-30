# Why jobs lose rounds

The factory keeps a record of what cost its jobs a round, and shows what came back in a second job. That is where a fix at the source pays off.

## Whose failure it is

When a suite of a full run or a merge's run fails, the factory runs it again on the same code. When it fails again, it runs it on the base (ADR 0026).

| Verdict | What happened | What the job does |
| --- | --- | --- |
| `intermittent` | It passed the second time | Goes on. The approver is told which test it was |
| `broken` | It fails on the base too | Waits, keeps its round and gives up its place. It goes on when the base changes |
| `timeout` | It ran out of time twice | Waits, keeps its round and gives up its place, until you say `/factory run <n>` |
| `job` | It passes on the base, or the failing test is in a file the job changed | Goes back to the builder, as before |

`/factory run <n>` tries a waiting job again at any time. The reruns take machine time, not tokens: a real failure takes up to two more runs of that suite.
`"checks": {"full": {"rerun": false}}` turns them off.

**Make the suite name its failing tests.** The rule about changed files needs the test's name in the output. Gradle, Vitest, Jest, Playwright, pytest and Go are read as they
are; `repeats.patterns` adds others, such as Maven. A script that hides the test's output has to print those lines itself. Without a name the factory still judges by the runs, and
says that no test was named. A script that should count as out of time exits 124.

**A script with results of its own** must run again when `MJENGO_FRESH=1` is set, or the rerun gets the old answer.

## The record

`.factory/jobs/causes.jsonl`, one line per event: a failed run or check, a review that asked for changes, feedback, a stop for you, the end of a job. `factory-job` writes it. It stays on
your machine, like everything in `.factory/jobs/`.

- **Failed runs** match by themselves: the same test, the same suite with the same verdict, or the same check on the pull request.
- **Review findings, feedback and the job's own failures** need a reader. The builder or the foreman gives each a named cause when it fixes it, from the project's list where one fits.
- **Stops for you** get theirs from the approver, in `decision.md` under `## Cause`. That part is left out of the comment on the pull request.

A cause in two jobs is a repeated one. The dashboard's **Causes** view lists those first, with the jobs they hit and the rounds they cost. With the [retro](retro.md) on, an agent looks into it and proposes a fix there.

## Jobs from before the record

```
factory-causes import
```

It reads the finished and open jobs of the project, changes none of their files, and adds nothing the second time. Nobody ran those failures again, so they have no verdict. Give one by hand
when the job's `build.md` tells what it was:

```
factory-causes verdict <event> intermittent --why "It passed when run again."
```

Imported causes are marked as such, and count as background: they become a repeated cause only once a new job has the same one.

`factory-causes -h` lists the other commands.
