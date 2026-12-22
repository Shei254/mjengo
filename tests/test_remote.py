"""The remote runner and the scheduler, with a fake ssh and rsync on PATH: ssh runs the remote command locally (the
'remote' working folder is a local one), rsync copies between local folders, and a host named dead* refuses."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import checks
import common
import init_config
import runners
import scheduler
from conftest import BIN, git

REAL_RSYNC = shutil.which("rsync")
pytestmark = pytest.mark.skipif(not REAL_RSYNC, reason="rsync is not installed")

FAKE_SSH = """#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
log = os.environ.get("FAKE_SSH_LOG")
i = 0
while i < len(args) and args[i] != "--":
    i += 2 if args[i] in ("-o", "-i") else 1
target, command = args[i + 1], " ".join(args[i + 2:])
if log:
    open(log, "a").write(target + "\\t" + command + "\\n")
if target.endswith("dead") or "dead" in target.split("@")[-1]:
    print("ssh: connect to host " + target + " port 22: Connection refused", file=sys.stderr)
    sys.exit(255)
if os.environ.get("FAKE_SSH_HANG") and "timeout" in command:
    pass
sys.exit(subprocess.run(["bash", "-c", command]).returncode)
"""

FAKE_RSYNC = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
out, i = [], 0
log = os.environ.get("FAKE_SSH_LOG")
while i < len(args):
    if args[i] == "-e":
        i += 2
        continue
    a = args[i]
    if ":" in a and not a.startswith("-") and not a.startswith("/") and "=" not in a.split(":")[0]:
        if log:
            open(log, "a").write("rsync\\t" + a + "\\n")
        a = a.split(":", 1)[1]
    out.append(a)
    i += 1
os.execv("%s", ["rsync"] + out)
""" % (REAL_RSYNC,)


@pytest.fixture
def fake_net(tmp_path, monkeypatch):
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    for name, body in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    return tmp_path


def hosts_file(tmp_path, *entries):
    path = tmp_path / "hosts.json"
    path.write_text(json.dumps({"hosts": list(entries)}))
    os.environ["MJENGO_HOSTS"] = str(path)
    return path


def host(tmp_path, name, ssh=None, **slots):
    return {"name": name, "ssh": ssh or f"dev@{name}", "workdir": str(tmp_path / f"work-{name}"),
            "slots": {"light": 2, "heavy": 1, "e2e": 1, **slots}}


@pytest.fixture(autouse=True)
def own_state(tmp_path, monkeypatch):
    """Each test has its own scheduler state, so a slot one test still holds never reaches the next."""
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "sched-state"))
    keep = os.environ.get("MJENGO_HOSTS")
    yield
    os.environ["MJENGO_HOSTS"] = keep


# ---- the hosts file -------------------------------------------------------------------------------------


def test_hosts_are_validated(tmp_path):
    for bad in ({"name": "a b", "ssh": "x", "workdir": "/w"}, {"name": "a", "ssh": "-oProxyCommand=x", "workdir": "/w"},
                {"name": "a", "ssh": "x y", "workdir": "/w"}, {"name": "a", "ssh": "x", "workdir": "rel"},
                {"name": "a", "ssh": "x", "workdir": "/w/../etc"}, {"name": "a", "ssh": "x", "workdir": "/w", "slots": {"gpu": 1}}):
        with pytest.raises(common.ConfigError):
            runners.parse_host(bad)
    ok = runners.parse_host({"name": "a", "ssh": "u@h", "workdir": "/w/", "identity": "/k"})
    assert ok["workdir"] == "/w" and ok["slots"] == {"light": 1, "heavy": 1, "e2e": 1} and ok["identity"] == "/k"


def test_a_missing_hosts_file_says_where_to_add_one(tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_HOSTS", str(tmp_path / "none.json"))
    with pytest.raises(common.ConfigError, match="host-add"):
        runners.load_hosts()


def test_config_names_pick_hosts_and_an_unknown_name_is_an_error(tmp_path):
    hosts_file(tmp_path, host(tmp_path, "a"), host(tmp_path, "b"))
    assert [h["name"] for h in runners.load_hosts(["b"])] == ["b"]
    with pytest.raises(common.ConfigError, match="c"):
        runners.load_hosts(["c"])


# ---- the remote runner ----------------------------------------------------------------------------------


def test_a_run_sends_the_files_as_they_are_runs_in_its_own_folder_and_cleans_up(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    (project.path / ".gitignore").write_text("secret.env\n")
    (project.path / "secret.env").write_text("ignored")
    (project.path / "untracked.txt").write_text("new")
    (project.path / "README.md").write_text("edited, uncommitted\n")
    cmd = 'cat README.md untracked.txt; ls -A; echo "pwd=$PWD"; echo shot > "$MJENGO_ARTIFACTS/a.txt"; exit 3'
    res = checks.run_check(cmd, project.path, 1, runner="remote", kind="unit", cache_dir=tmp / "cache")
    assert res.exit_code == 3 and res.host == "h1"
    assert "edited, uncommitted" in res.output and "new" in res.output
    assert "secret.env" not in res.output and ".git\n" not in res.output.replace(".gitignore", "")
    assert f"pwd={tmp}/work-h1/runs/" in res.output
    assert (Path(res.artifacts) / "a.txt").read_text() == "shot\n"
    assert not list((tmp / "work-h1" / "runs").iterdir())  # the run folder is removed
    assert checks.run_check(cmd, project.path, 1, runner="remote", kind="unit", cache_dir=tmp / "cache").cached


def test_ssh_and_rsync_get_argument_lists_and_the_target_after_a_double_dash(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, {**host(tmp, "h1", ssh="dev@h1"), "identity": str(tmp / "my key")})
    checks.run_check("true", project.path, 1, runner="remote", kind="light")
    log = (tmp / "ssh.log").read_text()
    assert "dev@h1\tmkdir -p --" in log and "rsync\tdev@h1:" in log
    h = runners.load_hosts()[0]
    argv = runners.ssh_argv(h, "echo; rm -rf /")
    assert argv[:2] == ["ssh", "-o"] and argv[-3] == "--" and argv[-2] == "dev@h1" and argv[-1] == "echo; rm -rf /"
    assert "-i" in argv and str(tmp / "my key") in argv


def test_a_command_with_quotes_and_dollars_arrives_unchanged(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    res = checks.run_check('echo "it\'s $((1+2))"; echo \'a b\' "c\\"d"; echo $HOME | wc -c >/dev/null', project.path, 1,
                           runner="remote", kind="light")
    assert res.exit_code == 0 and "it's 3\na b c\"d\n" in res.output


def test_an_unreachable_host_is_skipped_reported_and_the_next_one_runs(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "down", ssh="dev@dead"), host(tmp, "up"))
    res = checks.run_check("echo ok", project.path, 1, runner="remote", kind="unit")
    assert res.exit_code == 0 and res.host == "up"
    assert "host down unreachable" in res.output and "Connection refused" in res.output
    # the next run skips it without trying, and says so
    again = checks.run_check("echo ok", project.path, 1, runner="remote", kind="unit")
    assert "host down skipped" in again.output and again.host == "up"
    assert "down" in scheduler.unreachable()


def test_when_no_host_can_be_reached_the_result_is_infrastructure_and_not_kept(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "down", ssh="dev@dead"))
    res = checks.run_check("echo ok", project.path, 1, runner="remote", kind="unit", cache_dir=tmp / "c")
    assert res.infra and res.exit_code == 69 and "unreachable" in res.output
    assert not list((tmp / "c").glob("*.json"))
    # and the slot it took was freed
    assert all(s["holder"] is None for s in scheduler.status(runners.load_hosts()))


def test_a_timeout_on_the_host_is_124_and_frees_the_slot(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    res = checks.run_check("echo started; sleep 20", project.path, 0.02, runner="remote", kind="unit")
    assert res.exit_code == 124 and res.timed_out
    assert all(s["holder"] is None for s in scheduler.status(runners.load_hosts()))


def test_a_lost_connection_is_not_counted_as_a_result(fake_net, project, monkeypatch):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    # the run step of the fake ssh answers like a dropped connection
    real = (tmp / "fakebin" / "ssh").read_text()
    (tmp / "fakebin" / "ssh").write_text(real.replace("sys.exit(subprocess.run", 'if "timeout --kill-after" in command:\n    print("client_loop: send disconnect: Broken pipe", file=sys.stderr); sys.exit(255)\nsys.exit(subprocess.run'))
    res = checks.run_check("true", project.path, 1, runner="remote", kind="unit", cache_dir=tmp / "c")
    assert res.infra and not list((tmp / "c").glob("*.json"))


# ---- the scheduler: every project's factory shares the slots --------------------------------------------


def test_two_projects_compete_for_one_slot_and_never_overlap(fake_net, tmp_path):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    marks = tmp / "marks"
    script = f"""
import sys, os
sys.path.insert(0, {str(BIN.parent / 'lib')!r})
import checks
from pathlib import Path
res = checks.run_check("echo start >> {marks}; sleep 0.8; echo end >> {marks}", Path(sys.argv[1]), 1, runner="remote", kind="unit")
sys.exit(res.exit_code)
"""
    (tmp / "run.py").write_text(script)
    dirs = []
    for n in ("one", "two"):
        d = tmp / f"proj-{n}"
        d.mkdir()
        git(d, "init", "-q", "-b", "main")
        (d / "f").write_text(n)
        git(d, "add", "f")
        git(d, "commit", "-q", "-m", "x")
        dirs.append(d)
    procs = [subprocess.Popen([sys.executable, str(tmp / "run.py"), str(d)], env=os.environ.copy()) for d in dirs]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    assert marks.read_text().split() == ["start", "end", "start", "end"]


def test_two_slots_let_two_runs_overlap_and_a_third_waits(fake_net):
    tmp = fake_net
    hs = [runners.parse_host(host(tmp, "h1", heavy=2))]
    a = scheduler.acquire("heavy", hs, 1, who="a")
    b = scheduler.acquire("heavy", hs, 1, who="b")
    assert a and b and {a.index, b.index} == {0, 1}
    t0 = time.monotonic()
    assert scheduler.acquire("heavy", hs, 0.3, who="c", poll=0.05) is None
    assert time.monotonic() - t0 >= 0.25
    holders = {s["slot"]: s["holder"] for s in scheduler.status(hs) if s["kind"] == "heavy"}
    assert "a" in holders[a.index] and "b" in holders[b.index]
    a.release()
    c = scheduler.acquire("heavy", hs, 1, who="c")
    assert c and c.index == a.index
    b.release(); c.release()


def test_slots_of_different_kinds_are_separate_and_the_least_busy_host_is_chosen(fake_net):
    tmp = fake_net
    hs = [runners.parse_host(host(tmp, "h1")), runners.parse_host(host(tmp, "h2"))]
    first = scheduler.acquire("heavy", hs, 1)
    second = scheduler.acquire("heavy", hs, 1)
    assert {first.host["name"], second.host["name"]} == {"h1", "h2"}  # spread, not stacked
    assert scheduler.acquire("e2e", hs, 1).host  # a heavy run does not use an e2e slot
    assert scheduler.acquire("heavy", [h for h in hs], 0.1, poll=0.05) is None


def test_a_dead_run_frees_its_slot(fake_net):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    script = f"""
import sys, time
sys.path.insert(0, {str(BIN.parent / 'lib')!r})
import runners, scheduler
lease = scheduler.acquire("heavy", runners.load_hosts(), 5, who="doomed")
print("held", flush=True)
time.sleep(60)
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    assert proc.stdout.readline().strip() == "held"
    hs = runners.load_hosts()
    assert scheduler.acquire("heavy", hs, 0.2, poll=0.05) is None
    assert any(s["holder"] and "doomed" in s["holder"] for s in scheduler.status(hs))
    proc.kill()
    proc.wait()
    lease = scheduler.acquire("heavy", hs, 2, poll=0.05)
    assert lease is not None  # no clean-up was needed: the kernel dropped the dead run's lock
    lease.release()


def test_a_run_that_raises_still_frees_its_slot(fake_net, project, monkeypatch):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    monkeypatch.setattr(runners, "send_files", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        checks.run_check("true", project.path, 1, runner="remote", kind="unit")
    assert scheduler.acquire("heavy", runners.load_hosts(), 0.5, poll=0.05)


def test_the_wait_for_a_slot_gives_up_as_an_infrastructure_result(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    held = scheduler.acquire("heavy", runners.load_hosts(), 1, who="someone")
    res = checks.run_check("true", project.path, 1, runner="remote", kind="unit", wait_minutes=0.01)
    assert res.exit_code == 75 and res.infra and "slot" in res.output
    held.release()


# ---- init: adding a host --------------------------------------------------------------------------------


def test_host_check_and_add_write_only_a_reachable_host(fake_net):
    tmp = fake_net
    path = tmp / "hosts.json"
    good = host(tmp, "good")
    written, check = init_config.add_host(good, path=path)
    assert written == path and check["reachable"] and check["rsync"] and check["timeout"]
    assert [h["name"] for h in json.loads(path.read_text())["hosts"]] == ["good"]
    written, check = init_config.add_host(host(tmp, "bad", ssh="dev@dead"), path=path)
    assert written is None and not check["reachable"] and "Connection refused" in check["detail"]
    assert [h["name"] for h in json.loads(path.read_text())["hosts"]] == ["good"]
    written, _ = init_config.add_host(host(tmp, "bad", ssh="dev@dead"), force=True, path=path)
    assert written and len(json.loads(path.read_text())["hosts"]) == 2
    init_config.add_host({**good, "slots": {"heavy": 3}}, path=path)  # the same name replaces
    assert [h["slots"]["heavy"] for h in json.loads(path.read_text())["hosts"] if h["name"] == "good"] == [3]


def test_factory_init_host_commands(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    res = project.run("factory-init", "host-check", stdin=json.dumps(host(tmp, "new")))
    assert res.returncode == 0 and json.loads(res.stdout)["reachable"] is True
    assert [h["name"] for h in json.loads((tmp / "hosts.json").read_text())["hosts"]] == ["h1"]  # check writes nothing
    res = project.run("factory-init", "host-add", stdin=json.dumps(host(tmp, "dead1", ssh="dev@dead")))
    assert res.returncode == 1 and json.loads(res.stdout)["written"] is None
    res = project.run("factory-init", "host-add", stdin=json.dumps(host(tmp, "new")))
    assert res.returncode == 0
    listing = json.loads(project.run("factory-init", "hosts").stdout)
    assert [h["name"] for h in listing["hosts"]] == ["h1", "new"] and listing["slots"]


def test_the_remote_runner_is_accepted_by_the_config_without_host_names(project):
    cfg = common.merge_config({"checks": {"runner": "remote"}})
    assert common.problems(cfg) == []
    assert common.problems(common.merge_config({"checks": {"runner": "ssh"}}))


# ---- the remote command is tied to its connection and to its slot on the host ---------------------------------


def test_the_command_runs_under_the_wrapper_and_the_host_lock(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    checks.run_check("true", project.path, 1, runner="remote", kind="unit")
    run_lines = [l for l in (tmp / "ssh.log").read_text().splitlines() if "timeout --kill-after" in l]
    assert len(run_lines) == 1 and "flock -w" in run_lines[0] and "/slots/heavy.0" in run_lines[0]
    assert "-t" not in runners.ssh_argv(runners.load_hosts()[0], "x") and "-tt" not in runners.ssh_argv(runners.load_hosts()[0], "x")


def test_the_remote_command_has_no_terminal_and_runs_in_ci_mode(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    cmd = '[ ! -t 0 ] && [ ! -t 1 ] && [ ! -t 2 ] && echo "notty CI=$CI NO_COLOR=$NO_COLOR FORCE_COLOR=$FORCE_COLOR"'
    res = checks.run_check(cmd, project.path, 1, runner="remote", kind="light")
    assert res.exit_code == 0 and "notty CI=1 NO_COLOR=1 FORCE_COLOR=0" in res.output
    res = checks.run_check('echo "$CI"', project.path, 1, runner="remote", kind="light",
                           env={"CI": "0"})
    assert "\n0\n" in res.output  # a project's own setting wins


def test_when_the_local_side_dies_the_remote_command_is_killed(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    pidfile = tmp / "remote.pid"
    script = f"""
import sys
sys.path.insert(0, {str(BIN.parent / 'lib')!r})
import checks
checks.run_check("echo $$ > {pidfile}; sleep 60", sys.argv[1], 5, runner="remote", kind="unit")
"""
    local = subprocess.Popen([sys.executable, "-c", script, str(project.path)], env=os.environ.copy())
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text().strip():
            break
        time.sleep(0.1)
    pid = int(pidfile.read_text())
    os.kill(pid, 0)  # running
    local.kill()
    local.wait()
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("the remote command was still running after its local side died")
    # and its slot on the host is free again for the next run
    assert checks.run_check("echo again", project.path, 1, runner="remote", kind="unit").exit_code == 0


def hold_host_slot(tmp, name, kind, seconds):
    slots = tmp / f"work-{name}" / "slots"
    slots.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(["flock", str(slots / f"{kind}.0"), "sleep", str(seconds)])


def test_a_run_waits_for_an_orphan_still_holding_the_slot_on_the_host(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    orphan = hold_host_slot(tmp, "h1", "heavy", 2)
    try:
        time.sleep(0.3)
        t0 = time.monotonic()
        res = checks.run_check("echo ran", project.path, 1, runner="remote", kind="unit")
        assert res.exit_code == 0 and "ran" in res.output
        assert time.monotonic() - t0 >= 1.5  # it did not start beside the orphan
    finally:
        orphan.kill()
        orphan.wait()


def test_an_orphan_that_never_goes_is_reported_not_counted(fake_net, project, monkeypatch, tmp_path):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1", heavy=1))
    monkeypatch.setattr(runners, "SLOT_WAIT_S", 1)
    orphan = hold_host_slot(tmp, "h1", "heavy", 10)
    try:
        time.sleep(0.3)
        res = checks.run_check("echo ranit", project.path, 1, runner="remote", kind="unit", cache_dir=tmp_path / "c")
        assert res.infra and "still held" in res.output and "ranit" not in res.output
        assert not list((tmp_path / "c").glob("*.json"))
    finally:
        orphan.kill()
        orphan.wait()


def test_run_folders_left_by_killed_runs_are_swept_at_the_next_run(fake_net, project):
    tmp = fake_net
    hosts_file(tmp, host(tmp, "h1"))
    runs = tmp / "work-h1" / "runs"
    for name, age in (("old-1", 13 * 3600), ("recent-1", 60)):
        (runs / name).mkdir(parents=True)
        (runs / name / "f").write_text("x")
        stamp = runs / f".stamp-{name}"
        stamp.write_text("")
        os.utime(stamp, (time.time() - age, time.time() - age))
    checks.run_check("true", project.path, 1, runner="remote", kind="light")
    assert not (runs / "old-1").exists() and not (runs / ".stamp-old-1").exists()
    assert (runs / "recent-1").exists()
    assert [p.name for p in runs.iterdir() if p.name.startswith(".stamp-") or p.is_dir()].count("recent-1") == 1
    assert not any(p.name.startswith("h1") or p.name.startswith("project") for p in runs.iterdir())  # its own folder and stamp are gone
