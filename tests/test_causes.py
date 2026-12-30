"""The record of why jobs lost rounds, and which of those causes came back (lib/causes.py, factory-causes)."""


import pytest

import causes
from conftest import git
from test_reruns import fails, machine, reviewed, suite  # noqa: F401  (machine is a fixture)
from test_state_machine import write_checks


def failure(job, verdict="intermittent", tests=("a.test.ts > x",), where="full", rnd=1, name="front end", **kw):
    return causes.failure({"id": job, "issue": int(job[:3]), "round": rnd}, where, name, verdict, list(tests), **kw)


def groups(jobs):
    return {g["key"]: g for g in causes.grouped(causes.read(jobs))}


def test_the_same_suite_failing_intermittently_in_other_tests_is_one_cause(tmp_path):
    causes.add(tmp_path, failure("001-a"), failure("002-b", tests=["b.test.ts > y"]))
    g = groups(tmp_path)
    assert g["suite:front end:intermittent"]["jobs"] == ["001-a", "002-b"] and g["suite:front end:intermittent"]["repeats"]
    assert not g["test:a.test.ts > x"]["repeats"]


def test_two_failures_in_one_job_are_not_two_jobs(tmp_path):
    causes.add(tmp_path, failure("001-a"), failure("001-a", rnd=2))
    g = groups(tmp_path)["test:a.test.ts > x"]
    assert g["times"] == 2 and not g["repeats"]


def test_a_failure_recorded_twice_counts_once(tmp_path):
    causes.add(tmp_path, failure("001-a"))
    causes.add(tmp_path, failure("001-a"))
    assert len(causes.read(tmp_path)) == 1


def test_jobs_own_failures_do_not_make_the_suite_a_cause(tmp_path):
    causes.add(tmp_path, failure("001-a", "job"), failure("002-b", "job", tests=["b.test.ts > y"]))
    assert "suite:front end:job" not in groups(tmp_path)


def test_a_line_that_was_cut_off_does_not_hide_the_others(tmp_path):
    causes.add(tmp_path, failure("001-a"))
    with open(tmp_path / causes.FILE, "a") as f:
        f.write('{"id": "half')
    causes.add(tmp_path, failure("002-b"))
    assert [e["job"] for e in causes.read(tmp_path)] == ["001-a", "002-b"]


def test_an_imported_cause_is_background(tmp_path):
    causes.add(tmp_path, failure("001-a", source="import"), failure("002-b", source="import"))
    assert not groups(tmp_path)["test:a.test.ts > x"]["repeats"]
    causes.add(tmp_path, failure("003-c"))
    assert groups(tmp_path)["test:a.test.ts > x"]["repeats"]


# ---- what factory-job records --------------------------------------------------------------------------------------


def test_the_full_run_records_the_scripts_verdict(project, tmp_path, machine):  # noqa: F811
    suite(project, fails(tmp_path, 1))
    reviewed(project)
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    [e] = [e for e in causes.read(project.jobs) if e["kind"] == "failure"]
    assert (e["job"], e["where"], e["suite"], e["verdict"], e["lost_round"]) == ("001-a", "full", "front end", "intermittent", False)
    assert e["tests"] == ["tests/test_z.py::test_z"]


def test_a_failed_gate_a_review_and_a_stop_are_recorded(project, machine):  # noqa: F811
    suite(project, "true")
    job, rd = reviewed(project)
    sm = machine()
    (rd / "review-code.md").write_text("VERDICT: CHANGES\n\n## Findings\n1. a.py:3 The label is missing.\n")
    sm.advance(sm.sync(sm.load("001-a")), "build")
    [f] = causes.read(project.jobs)
    assert (f["kind"], f["reviewer"], f["lost_round"], f["name"]) == ("finding", "code", True, None) and "label is missing" in f["text"]

    job.update(stage="gate", round=3)
    write_checks(project, job, "FAIL", git(job["worktree"], "rev-parse", "HEAD"))
    (project.jobs / "001-a" / "round-3" / "checks.log").write_text("== unit: exit 1 in 3s\n   FAILED tests/test_q.py::test_q - x\n".replace("   FAILED", "FAILED"))
    sm.advance(job, "needs-human")
    kinds = [(e["kind"], e["where"]) for e in causes.read(project.jobs)]
    assert ("failure", "gate") in kinds and ("stop", "gate") in kinds


def test_a_record_that_cannot_be_written_stops_no_job(project, machine):  # noqa: F811
    suite(project, "true")
    _, rd = reviewed(project)
    (project.jobs / causes.FILE).mkdir()
    sm = machine()
    (rd / "review-code.md").write_text("VERDICT: CHANGES\n\n## Findings\n1. x\n")
    assert sm.advance(sm.sync(sm.load("001-a")), "build")["stage"] == "build"


def test_required_checks_that_failed_on_the_host_are_named():
    job = {"id": "001-a", "issue": 1, "round": 1}
    [e] = causes.host_checks(job, "- GitGuardian Security Checks: https://x/1")
    assert e["suite"] == "GitGuardian Security Checks" and causes.keys(e) == ["check:GitGuardian Security Checks"]


def stopped_by(project, sm, job, cause):
    """Record the stop of a job whose approver wrote this under `## Cause`, and return the event and the comment on the issue."""
    (project.jobs / job["id"] / "decision.md").write_text(f"ESCALATE\nHead: abcdef1\n\n## Why\nThe rows differ.\n{cause}\n## For the human\n1. **Fix it?**\n   - Yes (recommended): x\n   - No: y\n")
    said = []
    sm.T.comment_issue = lambda n, body, **k: said.append(body)
    sm.advance(job, "needs-human")
    return causes.read(project.jobs)[-1], said[-1]


@pytest.mark.parametrize("cause, name", [("\n## Cause\nlook-differences-not-fixed: Nobody compared\nthe phone.\n", "look-differences-not-fixed"), ("", None), ("\n## Cause\nNo idea\n", None)])
def test_the_approver_names_why_it_stopped_a_job(project, machine, cause, name):  # noqa: F811
    suite(project, "true")
    job, _ = reviewed(project)
    job["stage"], job["pr"] = "approve", None
    e, said = stopped_by(project, machine(), job, cause)
    assert (e["kind"], e["name"]) == ("stop", name) and "The rows differ." in said and "Fix it?" in said and "Cause" not in said
    assert (e in causes.unnamed([e])) == (name is None)
    if name:
        assert causes.keys(e) == [f"named:{name}"] and e["why"] == "Nobody compared the phone."


# ---- factory-causes ------------------------------------------------------------------------------------------------


@pytest.fixture
def found(project):
    project.config()
    project.make_job("001-a", worktree=False)
    job = {"id": "001-a", "issue": 1, "round": 1}
    causes.add(project.jobs, causes.finding(job, "code", ["a.py:3 The label is missing."]), failure("001-a"))
    return next(e["id"] for e in causes.read(project.jobs) if e["kind"] == "finding")


def test_an_agent_sees_what_has_no_name_yet_and_the_names_in_use(project, found):
    res = project.run("factory-causes", "open", "001-a")
    assert res.returncode == 0 and found in res.stdout and "front end" not in res.stdout
    assert project.run("factory-causes", "name", found, "label-missing", "--why", "The brief named no label.").returncode == 0
    res = project.run("factory-causes", "open", "001-a")
    assert found not in res.stdout and "label-missing" in res.stdout
    assert groups(project.jobs)["named:label-missing"]["why"] == ["The brief named no label."]


@pytest.mark.parametrize("args", [("name", "nope", "a-name", "--why", "x"), ("name", "{e}", "Not A Slug", "--why", "x"),
                                  ("name", "{e}", "a-name", "--why", " "), ("verdict", "{e}", "intermittent", "--why", "x")])
def test_what_factory_causes_refuses(project, found, args):
    assert project.run("factory-causes", *(a.replace("{e}", found) for a in args)).returncode == 1


def test_an_agent_cannot_change_the_scripts_verdict(project, found):
    mine = next(e["id"] for e in causes.read(project.jobs) if e["kind"] == "failure")
    res = project.run("factory-causes", "verdict", mine, "broken", "--why", "x")
    assert res.returncode == 1 and "script" in res.stderr


@pytest.mark.parametrize("said", ["Required checks", "Checks"])  # as mjengo wrote it, and as it did before 0.6
def test_the_import_reads_old_jobs_once_and_leaves_their_files_alone(project, said):
    project.config()
    project.make_job("001-a", stage="merged", worktree=False, round=2, ended="2026-12-27T17:35:41Z")
    rd = project.jobs / "001-a" / "round-1"
    rd.mkdir()
    (rd / "full-checks.md").write_text("GATE: FAIL\nCOMMIT: x\n")
    (rd / "full-checks.log").write_text("== back end: exit 0 in 9s\n== front end: exit 1 in 1221s\n")
    (rd / "review-code.md").write_text("VERDICT: CHANGES\n\n## Findings\n1. a.py:3 Bad.\n")
    (rd / "merge-failed.md").write_text(f"{said} of PR #5 failed on GitHub, on 06ba8fd:\n\n- GitGuardian: https://x\n")
    before = {p: p.read_bytes() for p in project.jobs.rglob("*") if p.is_file()}
    assert project.run("factory-causes", "import").returncode == 0
    events = causes.read(project.jobs)
    assert {(e["kind"], e.get("suite")) for e in events} == {("failure", "front end"), ("finding", None), ("failure", "GitGuardian"), ("ended", None)}
    assert all(e["source"] == "import" for e in events) and next(e for e in events if e.get("suite") == "front end")["verdict"] is None
    project.run("factory-causes", "import")
    assert len(causes.read(project.jobs)) == len(events)
    assert all(p.read_bytes() == b for p, b in before.items())

    old = next(e["id"] for e in events if e.get("suite") == "front end")
    assert project.run("factory-causes", "verdict", old, "intermittent", "--why", "It passed when run again.", "--test", "a.test.ts > x").returncode == 0
    g = groups(project.jobs)["suite:front end:intermittent"]
    assert g["background"] and g["rounds_lost"] == 1


def test_the_import_adds_nothing_to_a_round_the_script_recorded(project):
    project.config()
    project.make_job("001-a", worktree=False, round=1)
    causes.add(project.jobs, failure("001-a", "job"))
    rd = project.jobs / "001-a" / "round-1"
    rd.mkdir()
    (rd / "full-checks.md").write_text("GATE: FAIL\n")
    (rd / "full-checks.log").write_text("== front end: exit 1 in 1221s\n")
    project.run("factory-causes", "import")
    assert len(causes.read(project.jobs)) == 1
