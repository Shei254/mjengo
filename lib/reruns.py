"""Whose failure is it? When a suite of a full run fails, it is run again on exactly the same code, and when it fails again, on the base
(ADR 0025). The runs decide, never an agent's word:

  intermittent  it passed the second time: the result changed while the code did not
  broken        it fails on the base too: it was there before this job
  job           it fails on the branch and passes on the base, or a failing test is in a file the job changed
  timeout       it ran out of time twice: no result

Names of failing tests come from the suite's output (lib/repeats.py, `repeats.patterns`). A suite that prints none can still be judged by its
runs, but not by the files the job changed, and the verdict says so.
"""

import json
import shutil
import subprocess
from pathlib import Path

import checks
import common
import envsetup
import repeats

SAYS = {"intermittent": "failed once and passed when run again on the same code",
        "broken": "fails on the base too, so it was there before this job",
        "job": "is this job's to fix",
        "timeout": "ran out of time twice, which is no result"}
TIMED_OUT = 124  # what `timeout` exits with; a suite's own script may pass it on


def tests_of(output, cfg=None):
    return (repeats.gate_signature(output, cfg) or {"tests": []})["tests"]


def in_changed(tests, changed):
    """The tests that are in one of the changed files. A test names its file by a path, whole or from a folder of the project on, or by its class."""
    def same(test, path):
        where = test.split("::")[0].split(" > ")[0].strip()
        if "/" in where or Path(path).name == where:
            return path == where or path.endswith("/" + where) or where.endswith("/" + path)
        return Path(path).stem == where.rsplit(".", 1)[-1]
    return [t for t in tests if any(same(t, p) for p in changed)]


def late(res):
    return res.timed_out or res.exit_code == TIMED_OUT


def judge(suite, first, again, base, changed, cfg=None):
    """{"suite", "verdict", "tests", "why"} for a suite that failed as `first`. again() and base() run it once more, on the same code and on the base,
    and are called only when needed; base() returns None when the base could not be set up. None when an extra run never got its turn."""
    tests = tests_of(first.output, cfg)

    def said(verdict, why):
        return {"suite": suite, "verdict": verdict, "tests": tests, "why": why}

    mine = in_changed(tests, changed)
    if mine:
        return said("job", f"{mine[0]} is in a file this job changed.")
    second = again()
    if second.infra:
        return None
    if second.exit_code == 0:
        return said("intermittent", "It failed once and passed when run again on the same code." + (
            "" if tests or late(first) else " Its output names no test, so nobody compared it with the files this job changed."))
    if late(second):
        return said("timeout", "It ran out of time when run again as well." if late(first) else "It failed, and ran out of time when run again.")
    now = tests_of(second.output, cfg)
    tests = sorted(set(tests) | set(now))
    mine = in_changed(now, changed)
    if mine:
        return said("job", f"{mine[0]} is in a file this job changed.")
    before = base()
    if before is None:
        return said("job", "It failed twice, and the base could not be set up to compare with.")
    if before.infra:
        return None
    if late(before):
        return said("job", "It failed twice, and ran out of time on the base, so the two could not be compared.")
    if before.exit_code == 0:
        return said("job", "It failed twice on the branch and passes on the base.")
    old = tests_of(before.output, cfg)
    new = [t for t in now if t not in old] if old else []
    if new:
        return said("job", f"The base is red too, but {new[0]} fails only on the branch.")
    return said("broken", "It fails on the base as well.")


class Base:
    """The base the branch holds, in a worktree of its own that is there only while something runs in it."""

    def __init__(self, repo, cfg, cwd, name):
        self.repo, self.cfg, self.cwd = repo, cfg, cwd
        self.sha = self._git(cwd, "merge-base", "HEAD", common.base_ref(cfg, repo)).strip()
        self.name = f"base-{self.sha[:8]}-{name}"
        self.path, self.ready = common.worktrees_dir(repo) / self.name, None

    @staticmethod
    def _git(cwd, *args):
        return common.run(["git", *args], cwd=cwd).stdout

    def changed(self):
        return [p for p in self._git(self.cwd, "diff", "--name-only", "--no-renames", "-z", self.sha, "HEAD").split("\0") if p]

    def _set_up(self):
        self._remove()  # what a run that was killed left behind
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._git(self.repo, "worktree", "add", "--detach", str(self.path), self.sha)
        envsetup.prepare_task(self.repo, self.path, self.name, self.cfg["worktree"])
        for folder, command in envsetup.setup_commands(self.path, self.cfg["worktree"]):
            res = checks.run_check(command, folder, 30, kind="unit", wait_minutes=self.cfg["checks"]["wait_minutes"], env=self.env(),
                                   name="set up the base")
            if res.exit_code:
                return False
        return True

    def env(self):
        return envsetup.job_env(self.repo, self.name, self.cfg["worktree"]["isolate"])

    def run(self, call):
        """call(folder, environment)'s Result, or None when the base can't be set up."""
        if self.ready is None:
            try:
                self.ready = self._set_up()
            except common.Refused:
                self.ready = False
        return call(self.path, self.env()) if self.ready else None

    def _remove(self):
        subprocess.run(["git", "worktree", "remove", "--force", str(self.path)], cwd=self.repo, capture_output=True)
        if self.path.exists():
            shutil.rmtree(self.path, ignore_errors=True)
        subprocess.run(["git", "worktree", "prune"], cwd=self.repo, capture_output=True)

    def close(self):
        if self.ready is not None:
            self._remove()
            envsetup.cleanup(self.repo, self.name, self.cfg["worktree"]["isolate"])


# ---- the verdicts of one run, in a file beside its log --------------------------------------------------------------


def write(path, base, verdicts):
    Path(path).write_text(json.dumps({"base": base, "suites": verdicts}, indent=2) + "\n")


def read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"base": None, "suites": []}


def told(verdicts):
    """The verdicts as the lines of a report's ## Reruns section."""
    out = []
    for v in verdicts:
        out.append(f"- **{v['suite']}**: {v['verdict']}. {v['why']}")
        out += [f"  - {t}" for t in v["tests"][:10]] + ([f"  - and {len(v['tests']) - 10} more"] if len(v["tests"]) > 10 else [])
    return "\n".join(out)
