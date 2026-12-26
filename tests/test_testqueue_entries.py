"""What the dashboard reads off this machine's test queue."""

import os
import subprocess
import time

import pytest

import common
import testqueue


@pytest.fixture
def queue(project, tmp_path, monkeypatch):
    """add(command, cwd, waiting) puts a live run in the queue; entries() reads it for this project."""
    monkeypatch.setenv("TEST_QUEUE_DIR", str(tmp_path / "queue"))
    (tmp_path / "queue" / "waiting").mkdir(parents=True)
    project.config(checks={"full": {"commands": [{"name": "unit tests", "command": "npm test -- --all"}]}})
    cfg, runs = common.load_config(project.path, validate=False), []

    def add(command, cwd, waiting=True, dead=False):
        cwd.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen(["sleep", "60"], cwd=cwd)
        runs.append(p)
        if dead:
            p.kill()
            p.wait()
        line = f"{cwd.name}, started 10:00, pid {p.pid}: {command}\n"
        f = tmp_path / "queue" / ("waiting" if waiting else "holder") / str(p.pid) if waiting else tmp_path / "queue" / "holder"
        f.write_text(line)
        os.utime(f, (time.time() - 100 + len(runs),) * 2)

    yield add, lambda *jobs: testqueue.entries(project.path, cfg, set(jobs))
    for p in runs:
        p.kill()
        p.wait()


def test_the_holder_comes_first_and_each_run_is_tied_to_its_job(queue, project, tmp_path):
    add, entries = queue
    trees = common.worktrees_dir(project.path)
    add("npm test -- --all", trees / "001-a")
    add("factory-task-check x", trees / "tasks" / "0a1b-001-a-small-thing")
    add("./mvnw test", tmp_path / "runner" / "_work" / "shop" / "shop", waiting=False)
    assert [(e["kind"], e["job"], e["what"]) for e in entries("001-a", "001")] == [
        ("ci", None, "./mvnw test"), ("job", "001-a", "unit tests"), ("job", "001-a", "a worker task's tests")]


def test_a_dead_run_is_left_out_and_an_empty_queue_is_free(queue, tmp_path):
    add, entries = queue
    assert entries() == []
    add("npm test", tmp_path / "gone", waiting=False, dead=True)
    assert entries() == []


def test_values_a_command_sets_are_never_shown(queue, tmp_path):
    add, entries = queue
    add(": > /tmp/m/started; API_TOKEN=abc123 PASS='a b' npm run e2e", tmp_path / "shop")
    assert entries()[0]["what"] == "npm run e2e"
