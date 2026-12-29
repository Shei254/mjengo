"""Running a check: the one seam between the factory and where its tests run.

Every check the factory runs (a round's targeted tests, the full suites, init's dry check) goes through run_check:
a named check (unit, typecheck, lint, e2e, or a targeted command) on a worktree's exact content, and back come the
exit code, the log and an artifacts folder. Placement is the runner's business (lib/runners.py): local behind the
machine-wide test queue, or on a remote host with a free slot. With a cache folder, content already tested is not
run again.
"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import common
import runners
from common import ConfigError
from runners import Result, ResultCache  # noqa: F401  (Result is part of this module's interface)

RUNNERS = ("local", "remote")
WAIT_MINUTES = common.DEFAULTS["checks"]["wait_minutes"]
NOT_RUN = 75  # what the check scripts and the gate exit with when a check never ran: no verdict on the change
BASE_BROKEN = 76  # a full run fails on the base as well: the job waits for the base (lib/reruns.py)
TIMED_OUT = 77  # a suite ran out of time twice: the job waits for a person


def run_check(command, cwd, timeout_minutes, runner="local", env=None, kind="command", cache_dir=None, fresh=False,
              log_path=None, hosts=None, artifacts_dir=None, wait_minutes=WAIT_MINUTES, who="", name=""):
    """Run one check command on the content of cwd.

    kind           unit, typecheck, lint, e2e or command: the slot it needs (light for typecheck and lint, e2e for
                   e2e, heavy otherwise)
    cache_dir      a project's results folder: the same content and command already run is answered from it (red as
                   well as green) unless fresh is true or MJENGO_FRESH=1 is set; a red one only while the ignored files it can depend on are unchanged; a run that never reached the command's verdict is not kept
    hosts          for the remote runner, names from .factory/config.json to restrict the hosts file to
    artifacts_dir  where the command's $MJENGO_ARTIFACTS is collected (default: next to the cache entry)
    wait_minutes   how long it waits for its turn: in the machine's test queue, or for a free slot on a host
    name           the check's name, for whoever looks at the test queue
    """
    if runner not in RUNNERS:
        raise ConfigError(f"checks.runner {runner!r} isn't one of {', '.join(RUNNERS)}")
    cache = ResultCache(cache_dir) if cache_dir else None
    key = None
    if cache:
        key = runners.content_key(cwd, command)
        fresh = fresh or os.environ.get("MJENGO_FRESH") == "1"
        hit = None if fresh else cache.get(key, cwd)
        if hit:
            return hit
        if artifacts_dir is None:
            artifacts_dir = Path(cache_dir) / "artifacts" / key[:16]
            shutil.rmtree(artifacts_dir, ignore_errors=True)  # a fresh run's artifacts replace the old ones
    seconds = timeout_minutes * 60
    if runner == "remote":
        res = runners.run_remote(command, cwd, seconds, env=env, kind=kind, hosts=runners.load_hosts(hosts),
                                 log_path=log_path, artifacts_dir=artifacts_dir, wait_s=wait_minutes * 60, who=who, name=name)
    else:
        res = runners.run_local(command, cwd, seconds, env=env, kind=kind, log_path=log_path, artifacts_dir=artifacts_dir,
                                wait_s=wait_minutes * 60, name=name)
    if artifacts_dir and not res.artifacts and Path(artifacts_dir).is_dir() and any(Path(artifacts_dir).iterdir()):
        res.artifacts = str(artifacts_dir)
    res.key = key
    if cache:
        cache.put(key, res, command, kind, cwd)
    return res


def took(res):
    """How long a check ran, for the check scripts' output, which lib/board.py reads back."""
    return f"in {res.seconds}s" + (" (kept result of the same content)" if res.cached else f" after {res.waited}s of waiting" if res.waited else "")


def why_not_run(log):
    """The line of a log that says why a check never ran: who holds the queue, or which host is away."""
    said = [l.strip() for l in (log or "").splitlines() if l.strip().startswith(("test-queue: ", "[mjengo] "))]
    return next((l for l in reversed(said) if "gave up" in l or "not installed" in l), said[-1] if said else "no reason given")


# ---- which check is on, for the dashboard ------------------------------------------------------------------


class Progress:
    """Says in the file $MJENGO_PROGRESS names which of a run's checks are done and which is on. The gate makes that file and
    takes it away; without one nothing is written. It is only ever shown, so a file that can't be written stops no check."""

    def __init__(self, names):
        path = os.environ.pop("MJENGO_PROGRESS", None)  # not for the checks themselves, which may run a factory's scripts
        self.path = Path(path) if path else None
        self._lock = threading.Lock()  # checks can run side by side
        self.checks = [{"name": n, "state": "waiting"} for n in names]
        self._write()

    def run(self, index, call):
        """call()'s Result, with this check marked as on while it runs."""
        self._set(index, state="running", at=time.time())
        res = call()
        self._set(index, state="done", exit=res.exit_code, seconds=res.seconds, waited=res.waited, kept=res.cached)
        return res

    def _set(self, index, **what):
        with self._lock:
            self.checks[index].update(what)
            self._write()

    def _write(self):
        if not self.path:
            return
        try:
            head = json.loads(self.path.read_text())
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({**head, "checks": self.checks}))
            tmp.replace(self.path)
        except (OSError, ValueError):
            pass


# ---- the whole-suite key: a clean tree that passed every suite ---------------------------------------------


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


def results_dir(jobs_dir):
    """Where a project keeps its results by content key."""
    return Path(jobs_dir) / ".results"
