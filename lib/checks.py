"""Running a check: the one seam between the factory and where its tests run.

Every check the factory runs (a round's targeted tests, the full suites) goes through `run_check`.
Today it runs the configured command with bash in the job's worktree, on this machine.
M3 replaces the body with runners (local queue, remote hosts, a content-keyed result cache); callers
keep the same call and the same Result.
"""

import os
import subprocess
import time
from dataclasses import dataclass

from common import ConfigError


@dataclass
class Result:
    exit_code: int
    output: str
    seconds: int
    timed_out: bool = False


def run_check(command, cwd, timeout_minutes, runner="local", env=None):
    """Run one check command in cwd; stdout and stderr come back merged in Result.output."""
    if runner != "local":
        raise ConfigError(f"checks.runner {runner!r} isn't available yet: only \"local\" is")
    start = time.monotonic()
    try:
        res = subprocess.run(["bash", "-c", command], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, timeout=timeout_minutes * 60, env={**os.environ, **(env or {})})
        code, output, timed_out = res.returncode, res.stdout, False
    except subprocess.TimeoutExpired as e:
        partial = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        code, output, timed_out = 124, partial + f"\n[timed out after {timeout_minutes} min]\n", True
    return Result(code, output, int(time.monotonic() - start), timed_out)


# ---- content keys: never test the same content twice -----------------------------------------------


def clean_tree(cwd):
    """The git tree id of HEAD when the worktree holds nothing uncommitted, else None."""
    status = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True)
    if status.returncode != 0 or status.stdout.strip():
        return None
    res = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=cwd, capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else None


def is_green(jobs_dir, tree):
    path = jobs_dir / ".green-trees"
    return bool(tree) and path.exists() and tree in path.read_text().split()


def mark_green(jobs_dir, tree):
    if tree:
        with open(jobs_dir / ".green-trees", "a") as f:
            f.write(tree + "\n")
