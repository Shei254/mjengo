"""How long tests take: what the dashboard's Tests view and its slow marks are made of."""

import json
import os
import subprocess
import sys
import time

import pytest

import board
import checks
import common
import testqueue
import testruns
from conftest import BIN


@pytest.fixture
def machine(project, tmp_path, monkeypatch):
    """ran(command, seconds, ...) adds a run that ended to this machine's queue log; the settings know a check called unit tests."""
    monkeypatch.setenv("TEST_QUEUE_DIR", str(tmp_path / "queue"))
    (tmp_path / "queue" / "waiting").mkdir(parents=True)
    log = tmp_path / "queue" / "log"
    project.config(checks={"full": {"commands": [{"name": "unit tests", "command": "npm test -- --all"}]}})
    cfg, clock = common.load_config(project.path, validate=False), [time.mktime(time.strptime("2026-05-04 23:30:00", "%Y-%m-%d %H:%M:%S"))]

    def ran(command, seconds, exit=0, waited=0, who="shop"):
        asked, start = clock[0], clock[0] + waited
        me = f"{who}, started {time.strftime('%H:%M', time.localtime(asked))}, pid {int(asked) % 90000}: {command}"
        stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
        with open(log, "a") as f:
            f.write(f"{stamp(start)} start {me}\n{stamp(start + seconds)} end (exit {exit}) {me}\n")
        clock[0] = start + seconds + 60
        return start

    ran.cfg, ran.log = cfg, log
    return ran


def test_the_queues_log_tells_how_long_each_run_took_and_waited(machine):
    start = machine("npm test -- --all", 90, waited=45 * 60)  # it asked before midnight and began after it
    machine("npm run e2e", 5, exit=1, who="other")
    with open(machine.log, "a") as f:
        f.write("not a line of the queue\n2026-05-05 09:00:00 start shop, started 09:00, pid 1: still going\n")
    one, two = testruns.history(machine.cfg)
    assert (one["what"], one["started"], one["seconds"], one["waited"], one["exit"]) == ("unit tests", start, 90, 45 * 60, 0)
    assert (two["project"], two["what"], two["seconds"], two["waited"], two["exit"]) == ("other", "npm run e2e", 5, 0, 1)
    machine("npm test -- --all", 91)
    assert len(testruns.history(machine.cfg)) == 3  # a log that grew is read again


def test_slow_is_against_what_the_command_itself_usually_takes():
    known = testruns.usual([300, 310, 320, 400])
    assert known == {"usual": 315, "longest": 400, "runs": 4}
    assert testruns.slow(480, known) and not testruns.slow(470, known)
    assert not testruns.slow(60, testruns.usual([10, 11, 12]))  # six times as long, but nobody minds
    assert not testruns.slow(2000, testruns.usual([300, 310, 1900, 320, 2100]))  # it took that long before
    assert testruns.usual([300, 310]) is None and not testruns.slow(9999, None)


def test_the_run_that_holds_the_queue_is_marked_slow_and_its_load_is_measured(machine, project, tmp_path):
    for s in (100, 110, 120):
        machine("npm test -- --all", s)
    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"])
    try:
        (tmp_path / "queue" / "holder").write_text(f"shop, started 10:00, pid {busy.pid}: : 'unit tests' > /tmp/x/started; npm test -- --all\n")
        os.utime(tmp_path / "queue" / "holder", (time.time() - 500,) * 2)
        load = testruns.Load()
        (first,) = testruns.now(project.path, machine.cfg, set(), load)
        assert first["load"]["cpu"] is None and first["load"]["memory"] > 1 << 20  # nothing to compare with yet
        time.sleep(0.6)
        (run,) = testruns.now(project.path, machine.cfg, set(), load)
        assert run["what"] == "unit tests" and run["running"] and run["slow"] and run["usual"] == {"usual": 110, "longest": 120, "runs": 3}
        assert run["load"]["cpu"] > 20 and run["load"]["idle"] == 0 and run["load"]["busiest"].startswith("python")
    finally:
        busy.kill()
        busy.wait()


def test_a_run_that_does_nothing_is_seen_to_be_idle_from_when_it_stopped(monkeypatch):
    load, clock = testruns.Load(), [1000.0]
    monkeypatch.setattr(testruns.time, "time", lambda: clock[0])
    used = iter([5.0, 9.0, 9.0, 9.0, 9.0, 12.0])
    monkeypatch.setattr(load, "_family", lambda pid: [{"name": "java", "used": next(used), "memory": 1}])
    seen = []
    for step in (0, 4, 50, 50, 500, 5):
        clock[0] += step
        seen.append((load.of(7)["cpu"], load.seen[7][2]))
    # busy, then nothing since the second look; after a long time without a look nothing is claimed
    assert seen == [(None, None), (100, None), (0, 1004.0), (0, 1004.0), (None, None), (60, None)]


def test_a_program_that_ended_still_counts_for_the_run_that_started_it():
    code = "import subprocess, sys, time; subprocess.run([sys.executable, '-c', 'sum(range(30_000_000))']); print('ended', flush=True); time.sleep(30)"
    run = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        run.stdout.readline()
        assert sum(p["used"] for p in testruns.Load._family(run.pid)) > 0.2
    finally:
        run.kill()
        run.wait()
    assert testruns.Load().of(run.pid) is None


# ---- the lists -------------------------------------------------------------------------------------------------------


def test_the_slowest_commands_come_first_and_one_off_commands_stay_out(machine):
    for s in (20, 21, 22, 200):
        machine("npm run lint-all", s)
    for s in (100, 5, 102, 104):
        machine("npm test -- --all", s, exit=int(s == 5), waited=120)
    machine("npm run once", 900)
    first, second = testruns.commands(testruns.history(machine.cfg))
    assert (first["what"], first["usual"], first["longest"], first["runs"], first["failed"], first["waited"], first["slow"]) == ("unit tests", 102, 104, 4, 1, 120, False)
    assert (second["what"], second["last"], second["slow"]) == ("npm run lint-all", 200, True)
    assert testruns.commands([]) == []


def test_runs_that_can_not_be_told_apart_are_not_compared(machine):
    cfg = {**machine.cfg, "checks": {"full": {"commands": []}, "round": {"targets": [{"name": n, "command": "x" * 190 + n} for n in ("service one", "service two")]}}}
    for s in (10, 1000, 10, 1000):
        machine(": > /tmp/m/started; " + "x" * 180, s)
    runs = testruns.history(cfg)
    assert {r["what"] for r in runs} == {testqueue.MIXED} and testruns.commands(runs) == [] and testruns.by_kind(runs) == {}


def test_the_latest_runs_name_their_job_and_the_shares_say_who_used_the_queue(machine, project):
    trees = common.worktrees_dir(project.path)
    for s in (50, 52, 54):
        machine("npm run e2e", s, who="other")
    start = machine(f"cd '{trees}/001-a' && npx vitest run src/a.test.ts", 30)
    runs = testruns.history(machine.cfg)
    newest = testruns.latest(project.path, machine.cfg, {"001-a"}, runs)[0]
    assert (newest["job"], newest["what"], newest["usual"]) == ("001-a", "npx vitest run src/a.test.ts", None)
    assert testruns.shares(runs, 0) == [{"project": "other", "runs": 3, "seconds": 156}, {"project": "shop", "runs": 1, "seconds": 30}]
    assert testruns.shares(runs, start) == [{"project": "shop", "runs": 1, "seconds": 30}]


@pytest.mark.parametrize("line, name, seconds", [
    ("[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 59.26 s -- in com.shop.SignInTest", "com.shop.SignInTest", 59.26),
    ("Tests run: 4, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 1.5 s <<< FAILURE! - in com.shop.OldTest", "com.shop.OldTest", 1.5),
    (" ✓ src/cart/totals.test.ts (63 tests | 2 skipped) 4120ms", "src/cart/totals.test.ts", 4.12),
    (" \x1b[32m✓\x1b[39m |component (chromium)| src/routes/staff.test.tsx (9 tests) 2.5s", "src/routes/staff.test.tsx", 2.5),
    ("  ✓  3 [chromium] › e2e/checkout.spec.ts:12:5 › pays with a card (1.2m)", "e2e/checkout.spec.ts", 72),
    ("12.50s call     tests/test_x.py::test_y", "tests/test_x.py", 12.5),
    ("PASS src/x.test.js (5.123 s)", "src/x.test.js", 5.123),
    ("ok  \tshop/cart\t3.204s", "shop/cart", 3.204),
    ("✔ adds a line (1500.5ms)", "adds a line", 1.5005)])
def test_each_known_tools_times_are_read(tmp_path, line, name, seconds):
    (tmp_path / "x.log").write_text(f"starting 12.5s of nothing\n{line}\nBUILD SUCCESS\nINFO client -- ✔︎ Docker server version should be at least 1.6.0\n")
    assert testruns.timings(tmp_path / "x.log") == {name: pytest.approx(seconds)}


def test_the_slowest_files_come_from_the_latest_output_that_has_times(machine, tmp_path):
    results = tmp_path / "results"
    results.mkdir()

    def kept(key, command, log, age, kind="unit", seconds=5):
        (results / f"{key}.log").write_text(log)
        (results / f"{key}.json").write_text(json.dumps({"exit_code": 0, "seconds": seconds, "command": command, "kind": kind}))
        os.utime(results / f"{key}.json", (time.time() - age,) * 2)

    kept("old", "npm test -- --all", " ✓ a.test.ts (1 test) 90000ms\n ✓ gone.test.ts (1 test) 80000ms\n", 900)
    kept("new", "npm test -- --all", " ✓ a.test.ts (1 test) 3000ms\n ✓ b.test.ts (1 test) 7000ms\n ✓ quick.test.ts (1 test) 4ms\n", 100)
    kept("none", "npm run typecheck", "no times here\n", 50, kind="typecheck", seconds=41)
    (results / "broken.json").write_text("{")
    assert [(f["name"], f["seconds"], f["check"]) for f in testruns.files(machine.cfg, results)] == [("b.test.ts", 7.0, "unit tests"), ("a.test.ts", 3.0, "unit tests")]
    assert [(r["what"], r["seconds"]) for r in testruns.light(machine.cfg, results)] == [("npm run typecheck", 41)]
    assert testruns.files(machine.cfg, tmp_path / "nowhere") == []


# ---- a check's own time and name -------------------------------------------------------------------------------------


def test_a_checks_time_is_without_its_wait_and_the_queue_shows_its_name(machine, project, tmp_path):
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep", "2.5"], cwd=tmp_path)
    while not (tmp_path / "queue" / "holder").exists() or not (tmp_path / "queue" / "holder").read_text():
        time.sleep(0.02)
    res = checks.run_check("sleep 1", project.path, 1, kind="unit", cache_dir=tmp_path / "kept", name="it's; \"slow\" > tests")
    holder.wait()
    assert res.exit_code == 0 and res.seconds == 1 and res.waited >= 1
    again = checks.run_check("sleep 1", project.path, 1, kind="unit", cache_dir=tmp_path / "kept")
    assert again.cached and (again.seconds, again.waited) == (res.seconds, res.waited)
    assert testruns.history(machine.cfg)[-1]["what"] == "it s slow tests"
    line = f"== slow tests: exit 0 {checks.took(res)}\n   sleep 1\n== kept: exit 0 {checks.took(again)}\n"
    assert board.suites(line) == [{"name": "slow tests", "exit": 0, "seconds": 1, "waited": res.waited, "kept": False}, {"name": "kept", "exit": 0, "seconds": 1, "waited": 0, "kept": True}]


@pytest.mark.parametrize("command, shown", [
    (": 'unit tests' > /tmp/m/started; docker info || exit 1; ./mvnw test", "unit tests"), (": build > /tmp/m/started; npm run build", "build"),
    ("cd '/home/x/a project' && ./mvnw -Dtest=CartTest -Dkey=secret test", "./mvnw -Dtest=CartTest test"), ("TOKEN=secret npm test", "npm test"),
    ("cd backend && ./gradlew test", "cd backend && ./gradlew test")])
def test_what_a_run_is_called(machine, command, shown):
    assert testqueue.named(command, machine.cfg) == shown
