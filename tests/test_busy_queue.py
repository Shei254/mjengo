"""A check that never got its turn is no result: the job keeps its stage and its round, and goes on when the queue is free."""

import json
import os
import subprocess
import sys
import time

import pytest

import board
import checks
import common
import repeats
import taskqueue as Q
from conftest import BIN, STATES, git
from test_state_machine import FakeTracker, commit, merging_job, write_checks


@pytest.fixture
def busy(tmp_path, monkeypatch):
    """The machine's test queue, held by another run until free() is called. A wait is over after a second."""
    monkeypatch.setenv("TEST_QUEUE_DIR", str(tmp_path / "queue"))
    monkeypatch.setenv("TEST_QUEUE_WAIT", "1")
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep", "60"], cwd=tmp_path, start_new_session=True)

    def free():
        subprocess.run(["pkill", "-s", str(holder.pid)], check=False)
        holder.wait()

    for _ in range(250):
        if (tmp_path / "queue" / "holder").exists() and (tmp_path / "queue" / "holder").read_text():
            break
        time.sleep(0.02)
    yield free
    free()


def with_checks(project, *names, parallel=False, **more):
    """A project whose round and full checks are these, each noting that it ran."""
    log = project.path.parent / "ran.log"
    commands = [{"name": n, "command": f"echo {n} >> {log}", "kind": "lint" if n.startswith("light") else "unit"} for n in names]
    project.config(checks={"round": {"parallel": parallel, "targets": [{**c, "match": ["*"]} for c in commands]},
                           "full": {"parallel": parallel, "commands": commands}}, **more)
    (project.path / ".gitignore").write_text(".factory/jobs/\n.factory/worktrees/\n")
    git(project.path, "add", ".gitignore", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    git(project.path, "push", "-q", "origin", "main")
    return lambda: log.read_text().split() if log.exists() else []


def a_job(project, stage="gate", **fields):
    job = project.make_job("001-a", stage=stage, round=1, **fields)
    (project.jobs / "001-a" / "round-1").mkdir(exist_ok=True)
    commit(job["worktree"])
    return job, project.jobs / "001-a" / "round-1"


# ---- how long a run waits ------------------------------------------------------------------------------------------


def test_a_run_waits_as_long_as_the_settings_say_unless_the_environment_says_otherwise(busy, project, monkeypatch):
    monkeypatch.delenv("TEST_QUEUE_WAIT")
    start = time.monotonic()
    res = checks.run_check("true", project.path, 1, kind="unit", wait_minutes=2 / 60)
    assert res.infra and res.exit_code == checks.NOT_RUN and 1.5 < time.monotonic() - start < 10
    assert "gave up" in checks.why_not_run(res.output) and "sleep 60" in checks.why_not_run(res.output)
    assert common.load_config(project.path, validate=False)["checks"]["wait_minutes"] == 720 == checks.WAIT_MINUTES
    monkeypatch.setenv("TEST_QUEUE_WAIT", "1")
    assert checks.run_check("true", project.path, 1, kind="unit", wait_minutes=60).infra


# ---- the check scripts ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("script", ["factory-round-checks", "factory-full-checks"])
def test_the_checks_stop_at_the_first_that_never_ran_and_say_so(busy, project, script):
    ran = with_checks(project, "light", "heavy", "heavy2")
    job, _ = a_job(project)
    res = project.run(script, cwd=job["worktree"])
    assert res.returncode == checks.NOT_RUN and ran() == ["light"]
    assert "Not run: heavy." in res.stdout and "heavy2" not in res.stdout and "exit 75" not in res.stdout
    busy()
    assert project.run(script, cwd=job["worktree"]).returncode == 0 and ran() == ["light", "heavy", "heavy2"]


@pytest.mark.parametrize("script", ["factory-round-checks", "factory-full-checks"])
def test_a_red_check_is_a_result_whatever_never_ran(busy, project, script):
    red = {"name": "red", "command": "exit 3", "kind": "lint"}
    heavy = {"name": "heavy", "command": "true", "kind": "unit"}
    project.config(checks={"round": {"parallel": True, "targets": [{**c, "match": ["*"]} for c in (heavy, red)]}, "full": {"parallel": True, "commands": [heavy, red]}})
    job, _ = a_job(project)
    res = project.run(script, cwd=job["worktree"])
    assert res.returncode == 1 and "== red: exit 3" in res.stdout and "== heavy: not run" in res.stdout


# ---- the gate and the builder's stop hook --------------------------------------------------------------------------


def test_the_gate_writes_no_verdict_and_names_who_holds_the_queue(busy, project):
    with_checks(project, "heavy")
    _, rd = a_job(project)
    res = project.run("factory-gate", "001-a")
    assert res.returncode == checks.NOT_RUN and res.stdout.startswith("GATE: NOT RUN (001-a round 1") and "sleep 60" in res.stdout
    assert not list(rd.iterdir())
    busy()
    assert project.run("factory-gate", "001-a").returncode == 0 and (rd / "checks.md").read_text().startswith("GATE: PASS")


def test_a_changed_protected_file_fails_the_gate_even_when_nothing_could_run(busy, project):
    with_checks(project, "heavy", protected_paths=["README.md"])
    job, rd = a_job(project)
    commit(job["worktree"], "README.md", "changed\n")
    assert project.run("factory-gate", "001-a").returncode == 1 and (rd / "checks.md").read_text().startswith("GATE: FAIL")


def test_the_stop_hook_does_not_send_a_builder_back_for_a_busy_queue(busy, project, tmp_path):
    with_checks(project, "heavy")
    a_job(project, stage="build")
    said = tmp_path / "t.jsonl"
    said.write_text(json.dumps({"type": "user", "message": {"content": "Job: 001-a. Job folder: x. Round 1."}}) + "\n")
    event = json.dumps({"agent_type": "builder", "agent_transcript_path": str(said), "cwd": str(project.path)})
    res = project.run("factory-gate", "--hook", stdin=event)
    assert res.returncode == 0 and not res.stderr


# ---- the full run, the merge and a blocked builder -----------------------------------------------------------------


@pytest.fixture
def sm(load, project):
    ran = with_checks(project, "heavy", code_host={"type": "github"}, merge={"auto": True})
    mod = load("factory-job", project)
    mod.T = mod.H = FakeTracker()
    mod.H.repo, mod.ran, mod.QUIET_SECONDS = project.path, ran, 0  # the wait here is the one for the test queue
    return mod


def test_a_full_run_that_never_ran_keeps_the_job_in_review_and_goes_on_later(busy, sm, project, capsys):
    job, rd = a_job(project, "review", agents={"reviewers": {"code": "haiku"}})
    (rd / "review-code.md").write_text("VERDICT: PASS\n\n## Findings\nNone.\n")
    head = git(job["worktree"], "rev-parse", "HEAD")
    (rd / "full-checks.md").write_text(f"GATE: FAIL\nCOMMIT: {head}\n")  # an earlier red run of the same commit is not this one's answer
    with pytest.raises(SystemExit) as end:
        sm.cmd_full(sm.load("001-a"))
    after = project.job("001-a")
    assert end.value.code == checks.NOT_RUN and (after["stage"], after["round"]) == ("review", 1)
    assert "still at review (round 1): GATE: NOT RUN" in capsys.readouterr().out
    busy()
    sm._locks.clear()
    sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "approve" and sm.ran() == ["heavy"]


def test_a_merge_whose_checks_never_ran_waits_and_merges_nothing(busy, sm, project):
    merging_job(project)
    with pytest.raises(SystemExit) as end:
        sm.cmd_merge(sm.load("001-a"))
    after = project.job("001-a")
    assert end.value.code == checks.NOT_RUN and (after["stage"], after["round"]) == ("merging", 1)
    assert not [c for c in sm.T.calls if c[0] == "pr_merge"] and not (project.jobs / "001-a" / "round-1" / "merge-failed.md").exists()
    busy()
    sm._locks.clear()
    sm.cmd_merge(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "merged"


def test_a_builder_blocked_by_the_queue_is_sent_back_once_to_wait(sm, project):
    job, _ = a_job(project, "build")
    said = "STATUS: BLOCKED\n\n## Blocked\nThe machine-wide test queue gave up after 30 minutes (exit 75).\n"
    (project.jobs / "001-a" / "build.md").write_text(said)
    with pytest.raises(common.Refused, match="Resume the builder with: The test queue gave up"):
        sm.advance(job, "needs-human")
    assert project.job("001-a")["stage"] == "build" and not (project.jobs / "001-a" / "decision.md").exists()
    assert sm.advance(project.job("001-a"), "needs-human")["stage"] == "needs-human"  # a second time a person hears of it


@pytest.mark.parametrize("text, busy_queue", [
    ("it exited with code 75", True), ("Verify exits 75.", True), ("the test-queue gave up", True), ("See line 75 of the exit code table", False),
    ("The spec contradicts itself.", False), ("", False), (None, False)])
def test_what_counts_as_the_queue_giving_up(text, busy_queue):
    assert repeats.queue_gave_up(text) is busy_queue


# ---- factory-wait: how an agent waits for a run it left in the background -------------------------------------------


def in_background(tmp_path, *command, **env):
    """A command started as Claude Code starts one in the background: its output goes to a file."""
    out = tmp_path / "task.output"
    with open(out, "w") as f:
        return out, subprocess.Popen(command, stdout=f, stderr=subprocess.STDOUT, env={**os.environ, **env})


def test_factory_wait_returns_when_the_command_ends_and_shows_the_end_of_its_output(project, tmp_path):
    out, run = in_background(tmp_path, "bash", "-c", "seq 1 100; sleep 1.5; echo done; exit 3")
    start = time.monotonic()
    res = project.run("factory-wait", str(out))
    run.wait()
    assert res.returncode == 0 and res.stdout.startswith("ENDED (the last 60 of 101 lines)\n42\n") and res.stdout.endswith("done\n")
    assert 1 < time.monotonic() - start < 20


def test_factory_wait_names_who_holds_the_queue_and_leaves_the_run_alone(busy, project, tmp_path):
    out, run = in_background(tmp_path, str(BIN / "test-queue"), "echo", "ran", TEST_QUEUE_WAIT="60")
    res = project.run("factory-wait", str(out), "--seconds", "1.5")
    assert res.returncode == 0 and res.stdout.startswith("STILL RUNNING: it waits its turn in the test queue behind") and "sleep 60" in res.stdout
    assert run.poll() is None
    busy()
    res = project.run("factory-wait", str(out))
    assert run.wait() == 0 and res.stdout.startswith("ENDED\n") and "ran" in res.stdout and "never ran" not in res.stdout


def test_factory_wait_says_when_the_queue_gave_up_and_refuses_a_file_that_is_not_there(busy, project, tmp_path):
    out, run = in_background(tmp_path, str(BIN / "test-queue"), "echo", "ran")
    res = project.run("factory-wait", str(out))
    assert run.wait() == 75 and "so the command never ran: start it again with a longer wait" in res.stdout
    assert project.run("factory-wait", str(tmp_path / "none")).returncode == 2


# ---- what the dashboard says ---------------------------------------------------------------------------------------


def test_a_job_that_waits_for_another_jobs_full_run_says_so_and_is_not_called_quiet(project):
    job, rd = a_job(project, "review", agents={"reviewers": {"code": "haiku"}}, started="2026-01-01T00:00:00Z")
    (rd / "review-code.md").write_text("VERDICT: PASS\n")
    cfg = common.load_config(project.path, validate=False)
    view = lambda: board.Job(project.jobs / "001-a", project.job("001-a"), cfg)
    os.utime(project.jobs / "001-a" / "job.json", (1, 1))
    waiting = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "factory-job"])
    try:
        (rd / "turn.json").write_text(json.dumps({"pid": waiting.pid}))
        assert view().queue_wait().startswith("It waits its turn") and view().needs() is None
        assert "round-1/turn.json" not in view().files()
    finally:
        waiting.kill()
        waiting.wait()
    assert view().queue_wait() is None


def test_a_job_notes_that_it_waits_its_turn_only_while_it_does(sm, project):
    import fcntl
    import threading
    job, rd = a_job(project, "review")
    seen = []

    def wait():
        with sm.merge_turn(job):
            seen.append((rd / "turn.json").exists())

    with open(project.jobs / ".merge.lock", "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        t = threading.Thread(target=wait)
        t.start()
        for _ in range(250):
            if (rd / "turn.json").exists():
                break
            time.sleep(0.02)
        assert json.loads((rd / "turn.json").read_text())["pid"] == os.getpid() and not seen
    t.join(10)
    assert seen == [False] and not (rd / "turn.json").exists()


# ---- a worker's claim ----------------------------------------------------------------------------------------------


def test_a_worker_whose_command_waits_in_the_queue_keeps_its_claim(busy, project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    clock = [time.time()]
    monkeypatch.setattr(Q, "now", lambda: clock[0])
    project.config(workers={"sources": ["claude", "opencode"]})
    cfg = common.load_config(project.path)
    project.make_job("001-a", stage="build", spec="## Files\n- `a.py`\n")
    Q.add(project.path, cfg, "001-a", "x", "t", STATES, ["a.py"])
    claim = Q.claim(project.path, cfg, "w1")
    waiting = subprocess.Popen([str(BIN / "test-queue"), "true"], cwd=claim["worktree"], env={**os.environ, "TEST_QUEUE_WAIT": "60"},
                               stderr=subprocess.DEVNULL)
    try:
        for _ in range(250):
            if Q.testqueue.waits_in(claim["worktree"]):
                break
            time.sleep(0.02)
        clock[0] += 90 * 60  # longer than the lease and than a claim may last
        assert Q.reap() == 0 and Q.load(claim["id"])["state"] == "claimed"
    finally:
        waiting.kill()
        waiting.wait()
    clock[0] += 19 * 60
    assert Q.reap() == 0  # its lease starts again when the wait ends
    clock[0] += 2 * 60
    assert Q.reap() == 1 and Q.load(claim["id"])["state"] == "ready"
