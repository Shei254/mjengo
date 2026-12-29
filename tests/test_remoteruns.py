"""Tests that run on other machines, as the dashboard shows them (lib/remoteruns.py)."""

import json
import os
import subprocess
import sys
import time

import pytest

import common
import remoteruns
import runners
import scheduler
from conftest import PLUGIN
from test_remote import fake_net, host, hosts_file, own_state  # noqa: F401  (fixtures)

JOBS = {"001-a": {"issue": 12}, "002-b": {"issue": 13}}


def run(**more):
    return {"host": "dev", "name": "front end", "state": "running", "started": time.time() - 60, **more}


def ask(tmp_path, rows, **kw):
    (tmp_path / "said.json").write_text(rows if isinstance(rows, str) else json.dumps(rows))
    return remoteruns.ask("cat said.json", tmp_path, JOBS, **kw)


# ---- the project's own command -----------------------------------------------------------------------------------------


def test_the_commands_runs_are_shown_with_their_machine_and_job(project, tmp_path):
    cfg = common.load_config(project.path, validate=False)
    asked = ask(tmp_path, [run(job=12), run(host="dev2", name="back end", state="waiting", started=None, job="#13"), run(name="e2e", project="other", job=99),
                           run(state="done", seconds=5, exit=0)])
    got = remoteruns.now(project.path, cfg, set(JOBS), asked)
    assert got["trouble"] is None
    assert [(r["host"], r["what"], r["running"], r["job"], r["project"]) for r in got["runs"]] == [
        ("dev", "front end", True, "001-a", tmp_path.name), ("dev", "e2e", True, None, "other"), ("dev2", "back end", False, "002-b", tmp_path.name)]
    assert not any("load" in r for r in got["runs"])  # nobody knows how busy it is there


@pytest.mark.parametrize("command, trouble", [
    ("sleep 30", "it gave no answer within 0.5 seconds"),
    ("sleep 30 & echo '[]'; sleep 30", "it gave no answer within 0.5 seconds"),
    ("exec >&- 2>&-; sleep 30", "it gave no answer within 0.5 seconds"),
    ("echo '[{'", "it didn't print JSON"),
    ("true", "it printed nothing"),
    ("echo '{}'", "it must print a JSON list of runs"),
    ("echo '[]'; echo no route to dev >&2; exit 3", "it failed with exit 3 (no route to dev)"),
    ("no-such-program-here", "it failed with exit 127"),
    ("yes | head -c 3000000", "it printed more than 2 MB"),
    ("  ", "it must be a command"),
])
def test_a_command_that_fails_is_said_and_breaks_nothing(project, tmp_path, command, trouble):
    began = time.monotonic()
    asked = remoteruns.ask(command, tmp_path, JOBS, seconds=0.5 if "sleep" in command else 10)
    assert time.monotonic() - began < 5
    assert asked["runs"] == [] and trouble in asked["trouble"]
    cfg = common.load_config(project.path, validate=False)
    assert remoteruns.now(project.path, cfg, set(JOBS), asked) == {"runs": [], "trouble": asked["trouble"]}


def test_a_command_that_hangs_is_ended_with_all_it_started(tmp_path):
    remoteruns.ask("sleep 30 & echo $! > pid; wait", tmp_path, JOBS, seconds=0.5)
    time.sleep(0.1)
    stat = f"/proc/{(tmp_path / 'pid').read_text().strip()}/stat"
    assert not os.path.exists(stat) or open(stat).read().rsplit(")", 1)[1].split()[0] == "Z"


def test_a_program_left_behind_with_the_output_open_is_not_waited_for(tmp_path):
    """ssh does this when it keeps a connection for the next call."""
    began = time.monotonic()
    asked = remoteruns.ask("setsid sleep 3 & echo '[]'", tmp_path, JOBS)
    assert asked["trouble"] is None and time.monotonic() - began < 2


@pytest.mark.parametrize("bad, why", [
    ("text", "is not an object"), ({"host": "dev"}, "has no name"), (run(state="asleep"), "has no state of"), (run(started=None), "has no start time"),
    (run(started="yesterday"), "has no start time"), (run(state="done", exit=0), "how many seconds"), (run(state="done", seconds=3), "no exit code"),
    (run(started=True), "has no start time"),
])
def test_a_run_that_can_not_be_read_is_left_out_and_named(tmp_path, bad, why):
    asked = ask(tmp_path, [run(), bad])
    assert len(asked["runs"]) == 1 and "1 of its 2 runs can't be read: run 2" in asked["trouble"] and why in asked["trouble"]


def test_times_are_read_as_seconds_or_as_iso(tmp_path):
    a, b, c = ask(tmp_path, [run(started=1_750_000_000), run(started="2025-06-15T15:06:40Z"), run(started="2025-06-15T18:06:40+03:00")])["runs"]
    assert a["started"] == b["started"] == c["started"]


def test_a_remote_run_is_slow_against_its_own_history_on_that_machine(project, tmp_path):
    cfg = common.load_config(project.path, validate=False)
    done = [run(state="done", seconds=100, exit=0, started=1000 + i) for i in range(3)] + [run(state="done", seconds=5000, exit=1)]
    asked = ask(tmp_path, [*done, run(started=time.time() - 400), run(host="dev2", started=time.time() - 400)])
    dev, dev2 = remoteruns.now(project.path, cfg, set(JOBS), asked)["runs"]
    assert dev["slow"] and dev["usual"] == {"usual": 100, "longest": 100, "runs": 3}  # the failed one may have stopped early
    assert dev2["usual"] is None and not dev2["slow"]
    assert [r["host"] for r in remoteruns.asked_history(asked)] == ["dev"] * 4


def test_an_old_answer_says_nothing_about_now(project, tmp_path):
    cfg = common.load_config(project.path, validate=False)
    asked = {**ask(tmp_path, [run()]), "at": time.time() - 600}
    assert remoteruns.now(project.path, cfg, set(JOBS), asked)["runs"] == []


# ---- mjengo's own hosts --------------------------------------------------------------------------------------------------


def test_a_run_on_a_host_and_one_that_waits_for_it_are_shown_and_then_remembered(fake_net, project):  # noqa: F811
    hosts_file(fake_net, host(fake_net, "box", heavy=1))
    project.make_job("001-a", stage="gate")
    cfg = common.load_config(project.path, validate=False)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import runners; "
            "r = runners.run_remote('sleep 1.2', sys.argv[2], 60, kind='unit', hosts=runners.load_hosts(), name=sys.argv[3], poll=0.05); sys.exit(r.exit_code)")
    start = lambda where, name: subprocess.Popen([sys.executable, "-c", code, str(PLUGIN / "lib"), str(where), name])
    seen = lambda: [(r["host"], r["what"], r["running"], r["job"], r["project"]) for r in remoteruns.now(project.path, cfg, {"001-a"}, {})["runs"]]

    def until(want):
        for _ in range(200):
            if (got := seen()) == want:
                return
            time.sleep(0.03)
        raise AssertionError(got)

    first = start(project.path / ".factory" / "worktrees" / "001-a", "unit tests")
    until([("box", "unit tests", True, "001-a", project.path.name)])
    second = start(project.path, "back end")
    until([("box", "unit tests", True, "001-a", project.path.name), ("box", "back end", False, None, project.path.name)])
    assert first.wait() == second.wait() == 0
    until([])
    assert [(r["host"], r["what"], r["job"], r["exit"], r["seconds"] >= 1) for r in remoteruns.host_history(project.path, cfg, {"001-a"})] == [
        ("box", "unit tests", "001-a", 0, True), ("box", "back end", None, 0, True)]
    assert (scheduler.state_dir() / "runs.jsonl").stat().st_mode & 0o077 == 0  # a command can hold a secret


def test_a_waiting_run_that_was_killed_is_not_shown(fake_net):  # noqa: F811
    hosts_file(fake_net, host(fake_net, "box", heavy=1))
    held = scheduler.acquire("heavy", runners.load_hosts(), 1, who="first")
    folder = scheduler.state_dir() / "waiting"
    folder.mkdir()
    (folder / "1-dead").write_text("gone, pid 1, since 10:00\n{}\n")
    assert [r["who"] for r in scheduler.runs()] == ["first"] and not list(folder.iterdir())
    held.release()
    assert scheduler.runs() == []


def test_looking_makes_no_state_where_there_is_none(own_state, project):  # noqa: F811
    assert scheduler.runs() == [] and not scheduler.state_dir().exists()
