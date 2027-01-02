"""Shared fixtures: throwaway git projects with a bare origin, and the plugin's scripts loaded or run."""

import importlib.util
import itertools
import json
import os
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
BIN = PLUGIN / "bin"
sys.path.insert(0, str(PLUGIN / "lib"))

os.environ.update({
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
})
_STATE = tempfile.mkdtemp(prefix="mjengo-tests-")  # queue, scheduler, hosts and caches of the tests, not the machine's
os.environ.update({
    "TEST_QUEUE_DIR": f"{_STATE}/queue", "MJENGO_STATE": f"{_STATE}/state", "MJENGO_HOSTS": f"{_STATE}/hosts.json",
    "MJENGO_CACHE": f"{_STATE}/cache", "MJENGO_TEST_QUEUE": str(Path(__file__).resolve().parents[1] / "bin" / "test-queue"),
})
os.environ.pop("MJENGO_QUEUED", None)
for var in ("FACTORY_REPO", "FACTORY_JOBS", "FACTORY_JOB", "CLAUDE_PLUGIN_ROOT"):
    os.environ.pop(var, None)


def git(cwd, *args, check=True):
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {res.stderr}{res.stdout}")
    return res.stdout.strip()


class Project:
    """A clone of a bare origin, on branch main with one commit, and a way to add .factory/config.json."""

    def __init__(self, root):
        self.origin = root / "origin.git"
        self.path = root / "project"
        self.other = root / "other"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.path))
        git(self.path, "checkout", "-q", "-b", "main")
        (self.path / "README.md").write_text("hello\n")
        git(self.path, "add", "README.md")
        git(self.path, "commit", "-q", "-m", "first")
        git(self.path, "push", "-q", "-u", "origin", "main")

    @property
    def jobs(self):
        return self.path / ".factory" / "jobs"

    def config(self, **cfg):
        d = self.path / ".factory"
        d.mkdir(exist_ok=True)
        (d / "config.json").write_text(json.dumps(cfg))

    def push_to_main(self, name, text="x\n"):
        """Commit a file to origin/main from a second clone, as another job or the user would."""
        if not self.other.exists():
            git(self.path.parent, "clone", "-q", str(self.origin), str(self.other))
        git(self.other, "pull", "-q", "origin", "main")
        (self.other / name).parent.mkdir(parents=True, exist_ok=True)
        (self.other / name).write_text(text)
        git(self.other, "add", name)
        git(self.other, "commit", "-q", "-m", f"add {name}")
        git(self.other, "push", "-q", "origin", "HEAD:main")

    def make_job(self, job_id, stage="spec", spec=None, worktree=True, **fields):
        """A job folder with job.json (and optionally spec.md and a worktree on factory/<id>), as factory-job makes."""
        d = self.jobs / job_id
        d.mkdir(parents=True, exist_ok=True)
        wt = self.path / ".factory" / "worktrees" / job_id
        job = {
            "id": job_id, "issue": int(job_id.split("-")[0]), "title": job_id, "issue_url": "", "tickets": [],
            "pr": None, "pr_url": None, "branch": f"factory/{job_id}", "worktree": str(wt), "stage": stage,
            "round": 0, "round_limit": 3, "intake": None, "agents": None, "gate": None, "reviews": {},
            "waiting_for": None, "cost_usd": 0.0, "started": "2026-01-01T00:00:00Z", "ended": None,
        }
        job.update(fields)
        (d / "job.json").write_text(json.dumps(job, indent=2))
        if spec is not None:
            (d / "spec.md").write_text(spec)
        if worktree:
            wt.parent.mkdir(parents=True, exist_ok=True)
            git(self.path, "fetch", "-q", "origin", "main")
            git(self.path, "worktree", "add", "-q", "-b", job["branch"], str(wt), "origin/main")
        return job

    def job(self, job_id):
        return json.loads((self.jobs / job_id / "job.json").read_text())

    def run(self, script, *args, cwd=None, stdin=None, env=None):
        return subprocess.run([sys.executable, str(BIN / script), *args], cwd=cwd or self.path, input=stdin,
                              capture_output=True, text=True, env={**os.environ, **(env or {})})


STATES = "\n## States\nNone: a brief of the tests.\n"  # factory-task refuses a brief without the section


def spec_with(*files):
    body = "# Title\n\n## Summary\n- x\n\n## Files\n" + "".join(f"- `{f}`\n" for f in files)
    return body


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


_counter = itertools.count()


@pytest.fixture
def load(monkeypatch):
    """load("factory-job", project) runs the script's top level in-process for that project and returns the module."""

    def _load(name, proj):
        monkeypatch.setenv("FACTORY_REPO", str(proj.path))
        mod = f"script_{next(_counter)}"
        loader = SourceFileLoader(mod, str(BIN / name))
        spec = importlib.util.spec_from_loader(mod, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    return _load
