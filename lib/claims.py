"""Which files a job holds, and which building job keeps a queued one waiting. For factory-job, which decides by it, and for the dashboard, which shows
it: a job can wait for another one than the job it was first queued behind."""

import os
import re
import subprocess
from pathlib import Path

import board
import common

# Stages whose spec's files other jobs must not share. A job waiting for its merge holds no place but keeps its files:
# what is built on them meanwhile would conflict with it.
BUILDING = {"build", "gate", "review", "approve", "awaiting-merge", "merging"}


def _git(wt, *args):
    """Read only: it never takes the lock on the index, which a builder may want at the same moment."""
    return subprocess.run(["git", *args], cwd=wt, capture_output=True, text=True, errors="replace", env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})


def spec_files(path, cfg):
    """The files a spec says its job changes, adds or deletes: the bulleted backtick-quoted paths of its `## Files`
    section, without the paths config `queue.ignore_files` lists (files most specs name, such as a changelog)."""
    if not path.exists():
        return set()
    files = set(re.findall(r"^- `([^`]+)`", board.section(path.read_text(errors="replace"), "Files") or "", re.M))
    return {f for f in files if not common.path_matches(f, cfg["queue"]["ignore_files"])}


def changed_files(job, cfg, repo):
    """The files a job has really changed on its branch: git diff against the merge base with the base branch, run in
    the job's worktree, committed and uncommitted, new files included, without the `queue.ignore_files`. Empty when
    the job has no worktree yet."""
    wt = Path(job.get("worktree") or "")
    if not job.get("worktree") or not wt.is_dir():
        return set()
    base = next((r for r in (common.base_ref(cfg, repo), cfg["base_branch"]) if _git(wt, "rev-parse", "--verify", "-q", r).returncode == 0), None)
    if not base:
        return set()
    mb = _git(wt, "merge-base", "HEAD", base)
    if mb.returncode != 0:
        return set()
    diff = _git(wt, "diff", "--name-only", mb.stdout.strip()).stdout.split("\n")
    new = _git(wt, "ls-files", "--others", "--exclude-standard").stdout.split("\n")
    return {f for f in diff + new if f and not common.path_matches(f, cfg["queue"]["ignore_files"])}


def shared(job, jobs, folder, cfg, repo):
    """(building job's id, [files]) for each of `jobs` that holds files this job's spec names, by its own spec or by what it has changed. Jobs at spec
    or queued are never compared, so two jobs never wait on each other; a job at needs-human frees its files, one at awaiting-merge keeps them."""
    mine = spec_files(folder / job["id"] / "spec.md", cfg)
    for other in jobs:
        if mine and other["id"] != job["id"] and other["stage"] in BUILDING:
            if both := sorted(mine & (spec_files(folder / other["id"] / "spec.md", cfg) | changed_files(other, cfg, repo))):
                yield other["id"], both


def blocker(job, jobs, folder, cfg, repo):
    """(the id of the job that keeps this one waiting, the first file they share), or None when its files are free."""
    return next(((other, files[0]) for other, files in shared(job, jobs, folder, cfg, repo)), None)
