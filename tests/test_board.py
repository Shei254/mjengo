"""What the dashboard says of a job: its steps, where it stands, what it waits for and what it needs from a person."""

import json
import os
import subprocess
import sys
import time

import pytest

import board
import common

T0 = 1_750_000_000
M = 60


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture
def job(project):
    """job(stage, steps=[(step, round, minutes after the start)], files={name: text or (text, minutes)}, now=minutes) → board.Job"""
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"})
    cfg = common.load_config(project.path, validate=False)

    def _job(stage, steps=None, files=None, now=100, passes=(), tasks=(), queue=(), usual=None, names=None, **fields):
        fields.setdefault("started", iso(T0))
        if steps is not None:
            fields["steps"] = [{"step": s, "round": r, "at": iso(T0 + m * M)} for s, r, m in steps]
        project.make_job("001-a", stage=stage, worktree=False, **fields)
        d = project.jobs / "001-a"
        os.utime(d / "job.json", (T0 + now * M,) * 2)
        for name, text in (files or {}).items():
            text, at = text if isinstance(text, tuple) else (text, 0)
            (d / name).parent.mkdir(exist_ok=True)
            (d / name).write_text(text)
            os.utime(d / name, (T0 + at * M,) * 2)
        j = board.Job(d, project.job("001-a"), cfg, passes, tasks, queue, usual, names)
        j.now = T0 + now * M
        return j

    return _job


def states(j):
    return " ".join(c["state"] for c in j.cells())


def task(state, created=0, rework=0, title="t", **last):
    return {"id": title, "title": title, "state": state, "created": T0 + created * M, "rework": rework, "after": [], "allowed": [],
            "tries": [{"n": 1, "by": "w1", "model": "x/m", "started": T0 + created * M, **last}] if last else []}


# ---- where it stands -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("stage, steps, column, line", [
    ("intake", [("intake", 0, 0)], "intake", "now todo todo todo todo todo todo todo"),
    ("needs-info", [("intake", 0, 0), ("needs-info", 0, 2)], "intake", "you todo todo todo todo todo todo todo"),
    ("rejected", [("intake", 0, 0), ("rejected", 0, 2)], "intake", "stopped todo todo todo todo todo todo todo"),
    ("queued", [("intake", 0, 0), ("spec", 0, 1), ("queued", 0, 9)], "build", "done done wait todo todo todo todo todo"),
    ("build", [("intake", 0, 0), ("spec", 0, 1), ("build", 1, 9)], "build", "done done now todo todo todo todo todo"),
    ("needs-human", [("intake", 0, 0), ("spec", 0, 1), ("build", 1, 9), ("gate", 1, 20), ("needs-human", 1, 22)], "gate",
     "done done done you todo todo todo todo"),
    ("awaiting-merge", [("intake", 0, 0), ("approve", 1, 30), ("awaiting-merge", 1, 40)], "merge", "done done done done done done done you"),
    ("merged", [("intake", 0, 0), ("merging", 1, 50), ("merged", 1, 60)], "merge", "done done done done done done done done"),
])
def test_every_stage_has_its_place_on_the_line(job, stage, steps, column, line):
    j = job(stage, steps, now=steps[-1][2] + 1)
    assert j.column() == column and states(j) == line


def test_the_full_run_has_its_own_step_though_the_stage_is_still_review(job):
    files = {"round-1/review-code.md": "VERDICT: PASS\n", "round-1/review-ux.md": "VERDICT: CHANGES\n"}
    j = job("review", [("review", 1, 0)], files, now=1, round=1, agents={"reviewers": {"code": "s", "ux": "s"}})
    assert j.column() == "review" and "goes back to Build" in j.sentence()
    j = job("review", [("review", 1, 0)], {"round-1/review-ux.md": "VERDICT: PASS\n"}, now=1, round=1, agents={"reviewers": {"code": "s", "ux": "s"}})
    assert j.column() == "full" and j.row()["step"] == "full"
    j = job("review", [("review", 1, 0)], now=1, round=1, agents={"reviewers": {"code": "s", "ux": "s", "security": "s"}})
    assert j.column() == "review" and "code and UX passed, security still reading" in j.sentence()


def test_a_step_done_in_two_rounds_adds_up_and_says_which_round_and_why(job):
    files = {"round-1/checks.log": "== unit: exit 1 in 40s\n   x\n== types: exit 0 in 3s\n   x\n", "round-1/checks.md": "GATE: FAIL\n"}
    j = job("build", [("build", 1, 0), ("gate", 1, 10), ("build", 2, 12)], files, now=20, round=2)
    row = j.row()
    assert row["cells"][2]["seconds"] == (10 + 8) * M
    assert row["back"] == {"from": "gate", "text": "unit failed", "round": 2}
    assert j.sentence().startswith("Round 2, because unit failed.")


def test_why_a_job_went_back_names_who_sent_it(job):
    review = {"round-1/review-code.md": "VERDICT: CHANGES\n\n## Findings\n1. a.py:1 one\n2. a.py:2 two\n", "round-1/review-ux.md": "VERDICT: PASS\n"}
    steps = [("build", 1, 0), ("review", 1, 10), ("build", 2, 20)]
    assert job("build", steps, review, round=2).why_back(2) == {"from": "review", "text": "code review asked for 2 changes"}
    full = {"round-1/full-checks.md": "GATE: FAIL\n", "round-1/full-checks.log": "== e2e: exit 1 in 9s\n"}
    assert job("build", steps, full, round=2).why_back(2) == {"from": "full", "text": "e2e failed"}
    assert job("build", steps, {"feedback-1.md": ("Do it another way", 15)}, round=2).why_back(2) == {"from": "merge", "text": "you asked for changes"}


def test_a_job_from_before_steps_were_recorded_is_placed_by_its_files(job):
    files = {"intake.md": ("DECISION: ACCEPT\nRISK: low\n", 2), "spec.md": ("# S\n", 8),
             "round-1/checks.md": ("GATE: PASS\n\n- factory-round-checks passed in 120s\n", 30), "round-1/review-code.md": ("VERDICT: PASS\n", 34),
             "round-1/full-checks.md": ("GATE: PASS\n\n- factory-full-checks passed in 600s\n", 50), "decision.md": ("APPROVE\n", 53)}
    j = job("awaiting-merge", None, files, now=60, round=1, agents={"reviewers": {"code": "s"}}, ended=iso(T0 + 53 * M))
    assert [(v["step"], round((v["from"] - T0) / M)) for v in j.visits] == [
        ("intake", 0), ("spec", 2), ("build", 8), ("gate", 28), ("review", 30), ("full", 34), ("approve", 50), ("awaiting-merge", 53)]
    assert j.waited_for_you() == 7 * M


def test_recorded_steps_win_over_the_files_and_the_files_fill_in_what_came_before(job):
    files = {"intake.md": ("DECISION: ACCEPT\n", 2), "spec.md": ("# S\n", 8)}
    j = job("gate", [("gate", 1, 25)], files, now=26, round=1)
    assert [(v["step"], (v["from"] - T0) / M) for v in j.visits] == [("intake", 0), ("spec", 2), ("build", 8), ("gate", 25)]


# ---- what goes on now ----------------------------------------------------------------------------------------------


def test_a_build_with_workers_tells_how_far_its_tasks_are(job):
    tasks = [task("merged", 1), task("claimed", 2), task("done", 3), task("ready", 4), task("cancelled", 5)]
    j = job("build", [("build", 1, 0)], now=9, round=1, tasks=tasks)
    assert j.sentence() == "1 of 4 tasks done: 1 being built, 1 with the foreman to check, 1 waiting for a worker or another task."
    assert j.cells()[2]["notes"] == [["1 of 4 tasks", ""]]


def test_a_second_round_counts_only_its_own_tasks(job):
    j = job("build", [("build", 1, 0), ("review", 1, 10), ("build", 2, 20)], now=30, round=2, tasks=[task("merged", 1), task("claimed", 21)])
    assert [len(j.tasks_of(n)) for n in (1, 2)] == [1, 1] and "0 of 1 task done" in j.sentence()


def test_a_job_whose_tests_wait_says_who_holds_the_queue_and_since_when(job):
    ci = {"project": "shop", "job": None, "kind": "ci", "what": "npm test", "since": T0}
    mine = {"project": "project", "job": "001-a", "kind": "job", "what": "unit", "since": T0 + 5}
    j = job("gate", [("gate", 1, 0)], now=90, round=1, queue=[ci, mine])
    assert j.queue_wait() == f"Its tests wait in this machine's test queue, next in line. A CI run of shop has held it since {board.clock(T0)}."
    assert j.quiet() is None and j.needs() is None  # waiting in line is a sign of life
    other = {**mine, "job": "002-b"}
    assert "The job for #2 has held it" in job("gate", [("gate", 1, 0)], round=1, queue=[other, mine], names={"002-b": "#2"}).queue_wait()
    assert job("gate", [("gate", 1, 0)], round=1, queue=[mine, ci]).queue_wait() is None


def test_running_checks_are_believed_only_while_the_gate_lives(job, tmp_path):
    checks = [{"name": "unit", "state": "done", "exit": 0}, {"name": "e2e", "state": "running"}, {"name": "build", "state": "waiting"}]
    gate = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "factory-gate"])
    try:
        j = job("gate", [("gate", 1, 0)], {"round-1/running.json": json.dumps({"pid": gate.pid, "checks": checks})}, round=1)
        assert j.sentence() == "The tests for the changed files are running. 1 of 3 done, now e2e."
        assert j.cells()[3]["notes"] == [["1 of 3 checks", ""]]
    finally:
        gate.kill()
        gate.wait()
    assert j.running_checks() is None and j.sentence() == "The tests for the changed files are running."


def test_a_job_nothing_works_on_asks_for_a_new_session(job):
    j = job("build", [("build", 1, 0)], now=0, round=1)
    j.now = T0 + 21 * M
    assert states(j).split()[2] == "quiet" and j.needs()["do"] == [{"say": "/factory run"}]
    j.now = T0 + 19 * M
    assert j.needs() is None
    live = {"agent": "builder", "model": "Opus 5.6", "spans": [[T0, T0 + 30 * M]], "last": T0 + 30 * M, "live": True, "cost": 1.0, "tokens": 5, "unpriced": []}
    j = job("build", [("build", 1, 0)], now=0, round=1, passes=[live])
    j.now = T0 + 40 * M
    assert j.needs() is None


# ---- what it needs from a person -----------------------------------------------------------------------------------


def test_an_approved_job_says_what_the_factory_could_not_check_and_how_to_merge(job):
    files = {"decision.md": "APPROVE\nHead: abcdef1\n\n## Summary\n- Good.\n", "build.md": "STATUS: READY\n\n## Acceptance criteria\n1. [x] a\n2. [ ] on a real phone\n   in both themes\n"}
    n = job("awaiting-merge", [("awaiting-merge", 1, 0)], files, round=1, pr=5, pr_url="https://example.com/5").needs()
    assert n["why"] == ["Good."] and n["check"] == ["on a real phone in both themes"]
    assert n["do"] == [{"say": "/factory merge 1"}, {"open": "https://example.com/5", "label": "Pull request #5"}]


def test_a_job_the_factory_did_not_merge_by_itself_says_why(job):
    files = {"decision.md": "APPROVE\nHead: abcdef1\n\n## Summary\n- Good.\n"}
    j = job("awaiting-merge", [("awaiting-merge", 1, 0)], files, round=1, held_because="it changes held paths (db/1.sql)")
    why = "The factory didn't merge it by itself: it changes held paths (db/1.sql)."
    assert j.needs()["why"] == [why, "Good."] and j.sentence() == f"Approved. It waits for you to merge it. {why}"


def test_a_stopped_job_offers_the_merge_only_when_the_approver_left_a_commit(job):
    steps = [("approve", 1, 0), ("needs-human", 1, 5)]
    n = job("needs-human", steps, {"decision.md": "ESCALATE\n\n## Why\nToo risky.\n\nAsk legal.\n"}, round=1).needs()
    assert n["ask"]["text"] == "## Why\nToo risky.\n\nAsk legal." and n["why"] == n["do"] == [] and not n["ask"]["mergeable"]
    n = job("needs-human", steps, {"decision.md": "ESCALATE\nHead: abcdef1\n\n## Why\nToo risky.\n"}, round=1).needs()
    assert [d.get("say") for d in n["do"]] == ["/factory merge 1"] and n["ask"]["mergeable"]


def test_a_stopped_job_shows_why_and_then_its_questions(job):
    text = "ESCALATE\nHead: abcdef1\n\n## Why\nIt touches sign-in.\n\n## For the human\n1. **Is this the access you want?**\n   - Yes (recommended): as the ticket says.\n   - Staff only (needs a change).\n"
    files = {"decision.md": text, "build.md": "STATUS: READY\n\n## Acceptance criteria\n1. [ ] on a phone\n"}
    n = job("needs-human", [("needs-human", 1, 5)], files, round=1).needs()
    assert n["why"] == ["It touches sign-in."] and n["check"] == ["on a phone"] and n["ask"]["questions"][0]["title"] == "Is this the access you want?"
    files["decision.md"] = text + "2. [ ] **Look at it on a phone.**\n"  # the approver asks for it itself
    assert job("needs-human", [("needs-human", 1, 5)], files, round=1).needs()["check"] == []


def test_after_answers_without_a_change_only_the_merge_is_left(job):
    files = {"decision.md": "ESCALATE\nHead: abcdef1\n\n## Summary\n- Good.\n", "build.md": "STATUS: READY\n\n## Acceptance criteria\n1. [ ] on a phone\n"}
    j = job("awaiting-merge", [("needs-human", 1, 5), ("awaiting-merge", 1, 9)], files, round=1)
    assert j.needs()["what"].startswith("Your answers ask for no change.") and j.needs()["check"] == [] and j.needs()["do"] == [{"say": "/factory merge 1"}]
    assert j.sentence().startswith("Your answers ask for no change.")


def test_a_reason_is_shown_whole_with_its_paragraphs_and_steps():
    text = "The builder is blocked:\n\nThe queue gave up\nafter 30 minutes.\n\nTo finish:\n1. Run it\n   again.\n2. Push.\n\nThat is all."
    assert board.blocks(text) == ["The builder is blocked: The queue gave up after 30 minutes.", "To finish:", "Run it again.", "Push.", "That is all."]
    assert board.blocks("") == [] and board.blocks("- a\n- b") == ["a", "b"]


def test_a_question_is_shown_with_its_issue(job):
    files = {"intake.md": "DECISION: NEEDS-INFO\n\n## Questions\n1. Which one?\n"}
    n = job("needs-info", [("needs-info", 0, 0)], files, issue_url="https://example.com/1").needs()
    assert [q["title"] for q in n["ask"]["questions"]] == ["Which one?"] and n["do"] == [{"open": "https://example.com/1", "label": "Issue #1"}]


# ---- the job's page ------------------------------------------------------------------------------------------------


def test_the_story_tells_each_step_with_its_findings_agents_and_cost(job):
    files = {"intake.md": "DECISION: ACCEPT\nRISK: high\n\n## Summary\n- Clear.\n", "round-1/checks.md": "GATE: PASS\n",
             "round-1/checks.log": "== unit: exit 0 in 40s\n== types: exit 0 in 0s (kept result of the same content)\n",
             "round-1/review-code.md": "VERDICT: CHANGES\n\n## Findings\n1. a.py:1 an error is lost\n"}
    spent = {"agent": "reviewer-code", "model": "Sonnet 5.6", "spans": [[T0 + 12 * M, T0 + 13 * M]], "last": T0 + 13 * M, "live": False, "cost": 0.5,
             "tokens": 9, "unpriced": []}
    j = job("build", [("intake", 0, 0), ("build", 1, 2), ("gate", 1, 10), ("review", 1, 12), ("build", 2, 15)], files, now=16, round=2, passes=[spent],
            intake={"risk": "high", "surfaces": ["ui"]}, tasks=[task("merged", 3, ended=T0 + 5 * M, outcome="done")])
    d = j.detail()
    told = {(e["step"], e["round"]): e for e in d["events"]}
    assert told["intake", 0]["title"] == "Accepted: high risk, touches UI" and told["intake", 0]["points"] == [{"text": "Clear."}]
    assert [(p["seconds"], p["kept"]) for p in told["gate", 1]["points"]] == [(40, False), (None, True)]
    review = told["review", 1]
    assert review["tone"] == "bad" and review["points"][0]["more"] == ["a.py:1 an error is lost"] and review["cost"] == 0.5 and review["by"] == ["Sonnet 5.6"]
    assert review["worked"] == M  # the reviewer was at it for one of the three minutes
    assert told["build", 2]["to"] is None and told["build", 2]["points"][0]["text"] == "Sent back: code review asked for 1 change."
    assert {(l["name"], l["kind"]) for l in d["lanes"]} == {("Code review", "agent"), ("Worker w1", "worker"), ("The change's tests", "test")}
    json.dumps(d)  # all of it can be sent


def test_the_usual_full_run_leaves_out_answers_from_kept_results(project):
    for i, s in enumerate((3, 900, 1000, 1100)):
        d = project.jobs / f"00{i}-x" / "round-1"
        d.mkdir(parents=True)
        (d / "full-checks.md").write_text(f"GATE: PASS\n\n- factory-full-checks passed in {s}s\n")
    assert board.usual_full_run(project.jobs.iterdir()) == 1000
    assert board.usual_full_run([]) is None


def test_the_steps_name_who_does_them_in_this_project(project):
    project.config(workers={"sources": ["claude", "opencode"]}, merge={"auto": True})
    by = {s["key"]: s for s in board.steps(common.load_config(project.path, validate=False), hosted=True)}
    assert list(by) == board.STEPS and by["build"]["who"] == "foreman and workers" and by["merge"]["who"] == "script"
    project.config()
    by = {s["key"]: s for s in board.steps(common.load_config(project.path, validate=False), hosted=False)}
    assert by["merge"]["who"] == "you" and "pull request" not in by["merge"]["what"] and "pull request" not in by["build"]["what"]


# ---- a job that a failure of someone else's pauses ------------------------------------------------------------------


@pytest.mark.parametrize("kind, what", [("broken", "red on main too"), ("timeout", "ran out of time twice")])
def test_a_held_job_says_which_suite_holds_it_and_how_to_try_again(job, kind, what):
    j = job("review", [("review", 1, 0), ("full", 1, 5)], round=1, now=500, agents={"reviewers": {}},
            paused={"kind": kind, "mode": "full", "base": "abc", "why": "front end fails on the base too (a.test.ts > x)", "at": "x"})
    row = j.row()
    assert row["paused"] and "a.test.ts > x" in row["text"] and "keeps its round" in row["text"]
    assert what in row["needs"]["what"] and row["needs"]["do"] == [{"say": "/factory run 1", "label": "Try again"}] and j.quiet() is None


def test_a_job_paused_on_purpose_says_why_and_since_when_and_asks_nothing_of_a_person(job):
    j = job("review", [("review", 1, 0)], round=1, now=500, agents={"reviewers": {}}, paused={"kind": "asked", "why": "the dev server restarts", "at": iso(T0 + 60)})
    j.now += 10 * 3600
    row = j.row()
    assert row["text"] == f"Paused on purpose since {board.clock(T0 + 60)}: the dev server restarts. It keeps its round and its place."
    assert row["needs"] is None and j.quiet() is None and "wait" in states(j) and not board.gave_up_place(j.data)


def test_a_test_of_the_job_on_another_machine_is_a_sign_of_work(job):
    def j(*remote):
        made = job("review", [("review", 1, 0)], round=1, now=500, agents={"reviewers": {}})
        made.now += 10 * 3600
        made.remote = [{"job": "001-a", "host": "dev", "running": r} for r in remote]
        return made
    assert j().quiet() and not j(True).quiet() and not j(False).quiet()
    assert j(False).queue_wait() == "Its tests wait for a free place on dev." and j(True, False).queue_wait() is None


def test_the_history_tells_that_a_suite_passed_only_the_second_time(job):
    judged = {"base": "abc", "suites": [{"suite": "front end", "verdict": "intermittent", "tests": ["a.test.ts > x"], "why": "w"}]}
    j = job("approve", [("review", 1, 0), ("full", 1, 5), ("approve", 1, 9)], round=1, files={
        "round-1/full-checks.md": "GATE: PASS\n", "round-1/full-checks.log": "== front end: exit 0 in 9s\n", "round-1/full-checks.json": json.dumps(judged)})
    told = j._told_full({"round": 1, "to": 1})
    assert told["title"] == "Every suite passed" and any("passed when run again" in p["text"] and p["more"] == ["a.test.ts > x"] for p in told["points"])
