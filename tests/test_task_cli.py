"""factory-task on the command line, the queued job's holds, and what the add-on's files may say."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PLUGIN, STATES, git, spec_with
from test_queue_real_changes import queue_rows
from test_state_machine import FakeTracker

ENV = {"MJENGO_POLL_SECONDS": "0.05"}


@pytest.fixture
def p(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(workers={"sources": ["claude", "opencode"]})
    project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    (tmp_path / "brief.md").write_text("Do the thing.\n" + STATES)
    project.brief = str(tmp_path / "brief.md")
    project.tmp = tmp_path
    return project


def task(p, *args, stdin=None):
    r = p.run("factory-task", *args, stdin=stdin, env=ENV)
    out = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    return r, out


def add(p, slug, *allow, job="001-a", extra=()):
    args = ["add", "--job", job, "--slug", slug, "--title", slug, "--brief", p.brief]
    for a in allow or [f"src/{slug}.py"]:
        args += ["--allow", a]
    return task(p, *args, *extra)


def test_a_task_goes_from_add_to_merged_on_the_command_line(p):
    r, [added] = add(p, "login")
    assert r.returncode == 0 and added["hold_for"] is None
    r, [c] = task(p, "next", "--by", "orch-1")
    assert c["id"] == added["id"] and Path(c["brief"]).is_file()
    r, [hb] = task(p, "heartbeat", c["id"], "--token", c["token"], "--by", "orch-1")
    assert hb["state"] == "claimed"
    report = p.tmp / "report.md"
    report.write_text("done, tests green\n")
    (Path(c["worktree"]) / "src").mkdir()
    (Path(c["worktree"]) / "src" / "login.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "src/login.py"], cwd=c["worktree"], check=True)
    subprocess.run(["git", "commit", "-qm", "login"], cwd=c["worktree"], check=True)
    r, [done] = task(p, "done", c["id"], "--token", c["token"], "--result", str(report), "--tokens-in", "10", "--tokens-out", "5")
    assert done["state"] == "done" and len(done["head"]) == 40
    r, lines = task(p, "wait", "--job", "001-a", "--timeout", "1")
    assert lines[0]["id"] == c["id"] and lines[-1]["need_you"] == 1
    assert (Path(lines[0]["report"])).read_text() == "done, tests green\n"
    git(p.path / ".factory" / "worktrees" / "001-a", "merge", "-q", "--no-ff", c["branch"], "-m", "merge login")
    r, [m] = task(p, "merged", c["id"])
    assert m["state"] == "merged" and m["cleaned"] is True and not Path(c["worktree"]).exists()
    r, rows = task(p, "ledger", "--by", "worker")
    assert rows == [{"worker": "orch-1", "attempts": 1, "accepted": 1, "rework": 0, "failed": 0, "seconds": rows[0]["seconds"]}]
    r, [shown] = task(p, "show", c["id"])
    assert shown["state"] == "merged"
    r, listed = task(p, "list", "--job", "001-a", "--state", "merged")
    assert [t["id"] for t in listed] == [c["id"]]


def test_a_worker_sets_its_worktree_up_on_the_command_line(p):
    p.config(workers={"sources": ["claude", "opencode"]}, worktree={"setup": "test ! -e broken || { echo no network; exit 4; }"})
    add(p, "a")
    add(p, "b", extra=("--no-install",))
    r, [c] = task(p, "next", "--by", "w1")
    broken = Path(c["worktree"]) / "broken"
    broken.write_text("")
    r, out = task(p, "setup", c["id"], "--token", c["token"], "--by", "w1")
    assert r.returncode == 1 and out == [{"id": c["id"], "setup": "failed", "exit": 4}] and "no network" in r.stderr
    broken.unlink()
    r, out = task(p, "setup", c["id"], "--token", c["token"], "--by", "w1")
    assert r.returncode == 0 and out == [{"id": c["id"], "setup": "ready"}]
    r, [b] = task(p, "next", "--by", "w2")
    assert "## Set up first" not in Path(b["brief"]).read_text()


def test_a_worker_whose_claim_ended_gets_stop_and_exit_3(p):
    add(p, "a")
    r, [c] = task(p, "next", "--by", "w1")
    tj = Path(p.tmp / "state" / "tasks" / c["id"] / "task.json")
    t = json.loads(tj.read_text())
    t["lease_until"] = 1.0
    tj.write_text(json.dumps(t))
    r = p.run("factory-task", "heartbeat", c["id"], "--token", c["token"])
    assert r.returncode == 3 and r.stdout.startswith("STOP:")
    r, [again] = task(p, "next", "--by", "w2")
    assert again["id"] == c["id"] and again["attempt"] == 2


def test_wait_and_wait_ready_time_out_politely(p):
    add(p, "a")
    r, [w] = task(p, "wait-ready", "--timeout", "0.2")
    assert w["ready"] and "-001-a-a" in w["ready"][0]
    task(p, "next", "--by", "w1")
    r, [w] = task(p, "wait-ready", "--timeout", "0.2")
    assert w == {"ready": []}
    r, lines = task(p, "wait", "--job", "001-a", "--timeout", "0.2")
    assert lines[-1]["timed_out"] is True and lines[-1]["in_progress"]


def test_a_blocked_task_comes_back_through_rework_with_a_new_brief(p):
    add(p, "a")
    r, [c] = task(p, "next", "--by", "w1")
    r, [b] = task(p, "block", c["id"], "--token", c["token"], "--reason", "no such file")
    assert b["state"] == "blocked" and b["block_reason"] == "no such file"
    notes = p.tmp / "notes.md"
    notes.write_text("the file is src/real.py\n")
    new = p.tmp / "new-brief.md"
    new.write_text("Do the other thing.\n" + STATES)
    r, [t] = task(p, "rework", c["id"], "--reason", "brief named a wrong file", "--notes", str(notes), "--brief", str(new))
    assert t["state"] == "ready"
    r, [c2] = task(p, "next", "--by", "w1")
    text = Path(c2["brief"]).read_text()
    assert "Do the other thing." in text and "the file is src/real.py" in text and "Do the thing." not in text


def test_the_fallback_lists_and_takes_tasks_no_worker_claimed(p):
    add(p, "a")
    r, lines = task(p, "fallback", "--job", "001-a", "--minutes", "30")
    assert lines == []
    r, [t] = task(p, "fallback", "--job", "001-a", "--minutes", "0", "--take")
    assert t["state"] == "foreman" and t["taken"] is True
    r, [c] = task(p, "next", "--by", "w1")
    assert c["id"] is None
    r, listed = task(p, "list")
    assert listed[0]["state"] == "foreman"


def test_hostile_arguments_are_refused_and_change_nothing(p):
    for allow in ("../x", "/etc/passwd", "-rf", ".git/config", ".factory/config.json"):
        r, _ = add(p, "evil", extra=(f"--allow={allow}",))
        assert r.returncode == 1 and "factory-task:" in r.stderr
    nul = p.tmp / "nul.md"
    nul.write_bytes(b"ok\x00bad")
    r, _ = task(p, "add", "--job", "001-a", "--slug", "x", "--title", "t", "--brief", str(nul), "--allow", "src/x.py")
    assert r.returncode == 1 and "NUL" in r.stderr
    r, _ = task(p, "add", "--job", "001-a", "--slug", "x", "--title", "t", "--brief", "/nonexistent/brief", "--allow", "src/x.py")
    assert r.returncode == 1 and "can't read" in r.stderr
    r, _ = task(p, "show", "../../etc/passwd")
    assert r.returncode == 1 and "not a task id" in r.stderr
    r, _ = task(p, "next", "--by", "a b")
    assert r.returncode == 1
    assert task(p, "list")[1] == []


def test_a_brief_can_come_on_stdin(p):
    r, [a] = task(p, "add", "--job", "001-a", "--slug", "s", "--title", "t", "--brief", "-", "--allow", "src/s.py",
                  stdin="from stdin\n" + STATES)
    assert r.returncode == 0
    assert (p.tmp / "state" / "tasks" / a["id"] / "brief.md").read_text() == "from stdin\n" + STATES


def test_on_a_queued_job_only_the_tasks_on_held_files_wait(p):
    p.make_job("002-b", stage="queued", spec=spec_with("src/a.py", "src/b.py"))
    r, [free] = add(p, "free", "src/b.py", job="002-b")
    r, [held] = add(p, "held", "src/a.py", "src/c.py", job="002-b")
    r, [globbed] = add(p, "globbed", "src/*.py", job="002-b")
    assert (free["hold_for"], held["hold_for"], globbed["hold_for"]) == (None, "001-a", "001-a")
    r, listed = task(p, "list", "--job", "002-b")
    waits = {t["id"]: t["waiting_on"] for t in listed}
    assert waits[free["id"]] == [] and waits[held["id"]] == ["job:001-a"]
    assert sorted(waits[globbed["id"]]) == sorted([f"file:{free['id']}", f"file:{held['id']}", "job:001-a"])
    r, [c] = task(p, "next", "--by", "w1")
    assert c["id"] == free["id"]


def test_a_task_on_a_building_job_is_never_held(p):
    p.make_job("002-b", stage="build", spec=spec_with("src/a.py"))
    r, [t] = add(p, "x", "src/a.py", job="002-b")
    assert t["hold_for"] is None


# ---- factory-job: holds, split, the fixed check's scope --------------------------------------------------------

def test_holds_names_each_shared_file_and_the_job_that_holds_it(p):
    p.make_job("002-b", stage="queued", spec=spec_with("src/a.py", "src/b.py"))
    r = p.run("factory-job", "holds", "002-b")
    assert r.stdout.strip() == "src/a.py\t001-a"
    r = p.run("factory-job", "holds", "002-b", "--json")
    assert json.loads(r.stdout) == {"src/a.py": "001-a"}
    assert p.run("factory-job", "holds", "001-a").stdout.strip() == "none"


def test_a_queued_job_with_workers_is_listed_as_split_once(load, p, capsys):
    jm = load("factory-job", p)
    jm.T = FakeTracker()
    jm.T.in_flight_prs = lambda: []
    p.make_job("002-b", stage="queued", worktree=False, spec=spec_with("src/a.py"))
    row = queue_rows(jm, capsys)[-1]
    assert row[:4] == ["split", "2", "002-b", "queued"] and "tasks that avoid" in row[4]
    jm.cmd_split(jm.load("002-b"))
    capsys.readouterr()
    assert queue_rows(jm, capsys)[-1][0] == "wait"
    with pytest.raises(jm.Refused, match="within 2 hours"):
        jm.cmd_split(jm.load("002-b"))


def test_split_is_refused_for_a_job_that_is_not_queued_or_with_no_workers(p):
    r = p.run("factory-job", "split", "001-a")
    assert r.returncode != 0 and "not queued" in r.stderr
    p.config()
    p.make_job("003-c", stage="queued")
    r = p.run("factory-job", "split", "003-c")
    assert r.returncode != 0 and "no worker source" in r.stderr


def test_the_job_checks_allow_the_paths_of_its_tasks(load, p):
    jm = load("factory-job", p)
    job = jm.load("001-a")
    assert jm.task_scopes(job) == ([], [])
    r, [a] = add(p, "a", "src/a.py")
    r, [c] = task(p, "next", "--by", "w1")
    report = p.tmp / "r.md"
    report.write_text("ok\n")
    task(p, "done", c["id"], "--token", c["token"], "--result", str(report))
    assert jm.task_scopes(job) == (["src/a.py"], [])


# ---- the add-on's files -----------------------------------------------------------------------------------------

NEW_FILES = ["lib/taskqueue.py", "bin/factory-task", "agents/foreman.md", "docs/workers.md", "docs/adr/0018-task-queue-in-user-state.md",
             "workers/playbook.md", "workers/playbook-footer.md", "workers/brief-template.md", "workers/opencode-prompt.md",
             "examples/opencode-agents.json", "examples/ranking.json", "examples/start-workers.sh", "lib/init_workers.py"]
BANNED = re.compile(r"ruletap|wheels[_ ]and[_ ]rides|\bshei|maweng|devserver|\brt\b|/home/|\.claude-", re.I)


@pytest.mark.parametrize("name", NEW_FILES)
def test_the_add_on_names_no_project_person_tool_or_machine(name):
    text = (PLUGIN / name).read_text()
    assert not BANNED.search(text), BANNED.search(text).group(0)


def test_the_prompt_in_the_docs_is_the_prompt_file():
    docs = (PLUGIN / "docs" / "workers.md").read_text()
    prompt = (PLUGIN / "workers" / "opencode-prompt.md").read_text().strip()
    assert prompt in docs


def test_the_example_files_are_valid_and_the_ranking_loads(project, tmp_path, monkeypatch):
    import common
    import taskqueue as Q
    json.loads((PLUGIN / "examples" / "opencode-agents.json").read_text())
    project.config(workers={"sources": ["opencode"]})
    d = project.path / ".factory" / "workers"
    d.mkdir(parents=True)
    (d / "ranking.json").write_text((PLUGIN / "examples" / "ranking.json").read_text())
    cfg = common.load_config(project.path)
    assert [m["model"] for m in Q.load_ranking(project.path, cfg)][:2] == ["provider-a/fast-model", "provider-b/strong-model"]
    agents = json.loads((PLUGIN / "examples" / "opencode-agents.json").read_text())["agent"]
    assert {m["agent"] for m in Q.load_ranking(project.path, cfg) if m["agent"]} == set(agents)


def test_the_brief_template_has_the_section_the_queue_asks_for():
    import taskqueue as Q
    text = (PLUGIN / "workers" / "brief-template.md").read_text()
    Q.require_states(text)
    assert text.index("## Steps") < text.index("## States") < text.index("## Verify")


def test_every_placeholder_in_the_playbook_is_one_the_queue_fills():
    import taskqueue as Q
    found = set()
    for name in ("playbook.md", "playbook-footer.md", "brief-template.md"):
        found |= set(re.findall(r"\{([a-z_]+)\}", (PLUGIN / "workers" / name).read_text()))
    assert found <= set(Q.PLACEHOLDERS), found - set(Q.PLACEHOLDERS)


# ---- review fixes ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("one,two", [
    ("expected status 200, got 404", "expected status 200, got 500"),
    ("tests/x.py::test_case_1 - AssertionError", "tests/x.py::test_case_2 - AssertionError"),
    ("No module named 'v2_client'", "No module named 'v3_client'"),
    ("feedback deadbeef", "feedback cafebabe")])
def test_failures_that_differ_by_a_meaningful_number_or_word_are_not_the_same(one, two):
    import taskqueue as Q
    assert Q.norm_failure(one) != Q.norm_failure(two)


@pytest.mark.parametrize("one,two", [
    ("AssertionError at test_x.py:42 after 3.1s (run 8f3a9c1d2e)", "AssertionError at test_x.py:57 after 2.9s (run 11ab22cd33)"),
    ("failed at line 42 on 2026-12-22T03:01:02Z in 150ms", "failed at line 7 on 2026-12-23 11:59 in 98 ms")])
def test_timings_positions_timestamps_and_hashes_are_not_part_of_a_failure(one, two):
    import taskqueue as Q
    assert Q.norm_failure(one) == Q.norm_failure(two)


def test_two_different_status_codes_do_not_block_a_task(p):
    import common
    import taskqueue as Q
    cfg = common.load_config(p.path)
    tid = Q.add(p.path, cfg, "001-a", "x", "t", STATES, ["src/x.py"])
    for by, err in (("w1", "expected status 200, got 404"), ("w2", "expected status 200, got 500")):
        c = Q.claim(p.path, cfg, by)
        Q.finish(c["id"], c["token"], "failed", "r", error=err)
    assert Q.load(tid)["state"] == "ready"


def queued_after_split(p, conflict):
    p.make_job("002-b", stage="queued", spec=spec_with("src/a.py", "src/b.py"))
    wt = Path(p.job("002-b")["worktree"])
    name = "x.txt" if conflict else "src/b.py"
    (wt / name).parent.mkdir(exist_ok=True)
    (wt / name).write_text("from the foreman\n")
    subprocess.run(["git", "add", name], cwd=wt, check=True)
    subprocess.run(["git", "commit", "-qm", "task merged"], cwd=wt, check=True)
    p.push_to_main("x.txt" if conflict else "other.txt", "from the base\n")
    subprocess.run(["git", "pull", "-q", "origin", "main"], cwd=p.path, check=True)  # no code host: the local base is the truth
    job = p.job("001-a")
    job["stage"] = "merged"
    (p.jobs / "001-a" / "job.json").write_text(json.dumps(job))
    return wt


def test_a_queued_job_with_merged_tasks_catches_up_with_a_moved_base(p):
    wt = queued_after_split(p, conflict=False)
    r = p.run("factory-job", "advance", "002-b", "build")
    assert r.returncode == 0, r.stderr
    assert p.job("002-b")["stage"] == "build"
    files = subprocess.run(["git", "ls-files"], cwd=wt, capture_output=True, text=True).stdout.split()
    assert "other.txt" in files and "src/b.py" in files


def test_a_catch_up_conflict_goes_to_the_foreman_not_a_refusal(p):
    wt = queued_after_split(p, conflict=True)
    r = p.run("factory-job", "advance", "002-b", "build")
    assert r.returncode == 0, r.stderr
    assert p.job("002-b")["stage"] == "build"
    assert "conflicts" in (p.jobs / "002-b" / "catch-up-conflict.md").read_text()
    assert subprocess.run(["git", "status", "--porcelain"], cwd=wt, capture_output=True, text=True).stdout == ""


def test_held_tasks_stay_held_after_a_conflicting_catch_up_until_the_foreman_reports_it_resolved(p):
    import common
    import taskqueue as Q
    wt = queued_after_split(p, conflict=True)
    cfg = common.load_config(p.path)
    held = Q.add(p.path, cfg, "002-b", "held", "t", STATES, ["src/a.py"], hold_for="001-a")
    assert p.run("factory-job", "advance", "002-b", "build").returncode == 0
    assert p.job("002-b")["stage"] == "build" and "caught_up_at" not in p.job("002-b")
    assert Q.waiting_on(Q.load(held), Q.all_tasks()) == [("catch-up", "002-b")]
    assert Q.claim(p.path, cfg, "w1")["id"] is None
    r = p.run("factory-job", "caught-up", "002-b")
    assert r.returncode != 0 and "uncommitted" not in r.stderr and "not merged" in r.stderr  # nothing resolved yet
    subprocess.run(["git", "merge", "-q", "-X", "theirs", "main"], cwd=wt, check=True)
    r = p.run("factory-job", "caught-up", "002-b")
    assert r.returncode == 0, r.stderr
    assert not (p.jobs / "002-b" / "catch-up-conflict.md").exists() and p.job("002-b")["caught_up_at"] > 0
    assert Q.claim(p.path, cfg, "w1")["id"] == held
    assert p.run("factory-job", "caught-up", "002-b").returncode != 0


def test_a_clean_catch_up_records_when_it_happened(p):
    queued_after_split(p, conflict=False)
    before = __import__("time").time()
    assert p.run("factory-job", "advance", "002-b", "build").returncode == 0
    assert p.job("002-b")["caught_up_at"] >= before


def test_the_fallback_clock_of_a_held_task_starts_at_the_recorded_catch_up_not_at_a_file_write(p, monkeypatch):
    import common
    import taskqueue as Q
    cfg = common.load_config(p.path)
    p.make_job("002-b", stage="queued", spec=spec_with("src/a.py"))
    held = Q.add(p.path, cfg, "002-b", "held", "t", STATES, ["src/a.py"], hold_for="001-a")
    base = __import__("time").time()
    monkeypatch.setattr(Q, "now", lambda: base)
    job = p.job("002-b")
    job.update(stage="build", caught_up_at=base)
    (p.jobs / "002-b" / "job.json").write_text(json.dumps(job))
    monkeypatch.setattr(Q, "now", lambda: base + 29 * 60)
    (p.jobs / "002-b" / "job.json").write_text(json.dumps(job))  # a later save of job.json changes only its mtime
    assert Q.fallback(p.path, "002-b", 30) == []
    monkeypatch.setattr(Q, "now", lambda: base + 31 * 60)
    assert [t["id"] for t in Q.fallback(p.path, "002-b", 30)] == [held]


def test_a_rejected_job_cancels_its_tasks_and_workers_never_get_them(p):
    import common
    import taskqueue as Q
    cfg = common.load_config(p.path)
    p.make_job("002-b", stage="needs-human", spec=spec_with("src/z.py"))
    a = Q.add(p.path, cfg, "002-b", "a", "t", STATES, ["src/z.py"])
    b = Q.add(p.path, cfg, "001-a", "b", "t", STATES, ["src/q.py"])
    job = p.job("002-b")
    job["stage"] = "rejected"
    (p.jobs / "002-b" / "job.json").write_text(json.dumps(job))
    assert Q.waiting_on(Q.load(a), Q.all_tasks()) == [("job-ended", "002-b")]  # even before anything cancels it
    assert Q.claim(p.path, cfg, "w1")["id"] == b
    Q.cancel_job(p.path, "002-b")
    assert Q.load(a)["state"] == "cancelled" and Q.load(b)["state"] == "claimed"


def test_advancing_a_job_to_rejected_cancels_its_tasks(load, p):
    import common
    import taskqueue as Q
    jm = load("factory-job", p)
    jm.T = FakeTracker()
    p.make_job("002-b", stage="needs-human", worktree=False, spec=spec_with("src/z.py"))
    tid = Q.add(p.path, common.load_config(p.path), "002-b", "a", "t", STATES, ["src/z.py"])
    (p.jobs / "002-b" / "rejection.md").write_text("REJECT\nnot wanted\n")
    claimed = Q.claim(p.path, common.load_config(p.path), "w1")
    assert claimed["id"] == tid
    jm.advance(jm.load("002-b"), "rejected")
    assert Q.load(tid)["state"] == "cancelled"
    assert not Path(claimed["worktree"]).exists()  # and what its worker left is removed
