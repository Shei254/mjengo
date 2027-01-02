import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import common
import tracker
from conftest import PLUGIN, STATES, spec_with


@pytest.fixture
def dash(load, project, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"})
    mod = load("factory-dashboard", project)
    mod.setup()
    return mod


def wait_for(section):
    for _ in range(250):
        if section.get() != {"loading": True}:
            return section.get()
        time.sleep(0.02)
    raise AssertionError("the section never came")


def test_every_job_is_listed_an_unreadable_one_left_out_and_a_broken_one_named(dash, project):
    project.make_job("001-a", stage="build", worktree=False, round=1, spec=spec_with("src/x.py"))
    project.make_job("002-b", stage="queued", worktree=False, waiting_for="001-a: src/x.py", spec=spec_with("src/x.py"))
    project.make_job("004-d", stage="build", worktree=False, round="two")
    (project.jobs / "003-bad").mkdir()
    (project.jobs / "003-bad" / "job.json").write_text("{nope")
    rows = {j["id"]: j for j in dash.jobs_section()}
    assert list(rows) == ["001-a", "002-b", "004-d"]
    assert rows["002-b"]["text"] == "It waits for the job for #1, which changes the same file: src/x.py."
    assert rows["004-d"]["error"] == "TypeError" and rows["004-d"]["stage"] == "build"


def test_one_failing_section_does_not_blank_the_page(dash, monkeypatch):
    monkeypatch.setitem(dash.SECTIONS, "broken", dash.Kept(lambda: 1 / 0, 3))
    state = dash.state()
    assert state["broken"] == {"error": "ZeroDivisionError"}
    assert state["jobs"] == [] and state["workers"] is None and len(state["steps"]) == 8


def test_only_jobs_that_are_moving_take_a_place(dash, project):
    for i, stage in enumerate(("build", "gate", "queued", "awaiting-merge", "needs-info", "rejected"), 1):
        project.make_job(f"00{i}-x", stage=stage, worktree=False, round=1)
    assert dash.state()["busy"] == 2


def test_a_slow_section_answers_at_once_and_fills_in_later(dash):
    go = threading.Event()
    kept = dash.Kept(lambda: go.wait(5) and ["there"], 60, slow=True)
    assert kept.get() == {"loading": True}
    go.set()
    assert wait_for(kept) == ["there"]


def test_up_next_says_what_can_start_and_what_cannot(dash, project):
    t = tracker.get_tracker(dash.CONFIG, project.path)
    first, second, third = (t.create_issue(title, "Body", labels=["factory"]) for title in ("One", "Two", "Three"))
    path = next(p for p in (project.path / ".factory" / "issues").glob("*.md") if "# Two" in p.read_text())
    path.write_text(path.read_text().replace("status: open", f"status: open\nblocked_by: {first}", 1))
    project.make_job(f"00{third}-three", stage="build", worktree=False, issue=third)
    assert wait_for(dash.SECTIONS["next"]) == [
        {"issue": first, "title": "One", "state": "ready", "why": None},
        {"issue": second, "title": "Two", "state": "blocked", "why": f"blocked by #{first}"}]


def test_the_workers_table_counts_this_project_only_and_no_rate_limits(load, project, tmp_path, monkeypatch):
    import taskqueue
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(workers={"sources": ["claude", "opencode"]}, tracker={"type": "markdown"}, code_host={"type": "none"})
    mod = load("factory-dashboard", project)
    mod.setup()
    here = {"repo": str(mod.REPO), "job": "001-a", "model": "opencode/m1"}
    for row in ({"kind": "attempt", "outcome": "done", "seconds": 60}, {"kind": "attempt", "outcome": "rate-limited", "seconds": 5},
                {"kind": "attempt", "outcome": "blocked", "seconds": 30}, {"kind": "verdict", "outcome": "accepted"}, {"kind": "verdict", "outcome": "rework"}):
        taskqueue.ledger_add(**here, **row)
    taskqueue.ledger_add(**{**here, "repo": "/elsewhere"}, kind="verdict", outcome="accepted")
    assert mod.workers_section() == {"tasks": [], "usual": None, "models": [{"model": "m1", "tries": 2, "accepted": 1, "sent_back": 1, "failed": 1, "seconds": 90}]}


def test_the_worker_tasks_that_wait_say_what_for_and_a_slow_one_is_marked(load, project, tmp_path, monkeypatch):
    import taskqueue
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("TEST_QUEUE_DIR", str(tmp_path / "queue"))
    project.config(workers={"sources": ["claude", "opencode"]}, tracker={"type": "markdown"}, code_host={"type": "none"})
    project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    mod = load("factory-dashboard", project)
    mod.setup()
    first = taskqueue.add(mod.REPO, mod.CONFIG, "001-a", "one", "One", "b\n" + STATES, ["src/a.py"])
    taskqueue.add(mod.REPO, mod.CONFIG, "001-a", "two", "Two", "b\n" + STATES, ["src/a.py"])
    taskqueue.add(mod.REPO, mod.CONFIG, "001-a", "three", "Three", "b\n" + STATES, ["src/b.py"], after=[first])
    taskqueue.add(mod.REPO, mod.CONFIG, "001-a", "four", "Four", "b\n" + STATES, ["src/c.py"])
    for _ in range(3):
        taskqueue.ledger_add(kind="attempt", repo=str(mod.REPO), job="001-a", model="m", outcome="done", seconds=60)
    claim = taskqueue.claim(mod.REPO, mod.CONFIG, "w1")
    t = taskqueue.load(claim["id"])
    t["tries"][-1]["started"] -= 900
    taskqueue.save(t)
    rows = mod.workers_section()["tasks"]
    assert [(r["title"], r["state"]) for r in rows] == [("One", "claimed"), ("Two", "ready"), ("Three", "ready"), ("Four", "ready")]
    assert rows[0]["slow"] and not rows[0]["test_waits"]
    assert rows[1]["waits_for"] == ["an earlier task that changes the same files"] and rows[2]["after"] == ["One"] and rows[3]["waits_for"] == rows[3]["after"] == []


@pytest.fixture
def site(dash):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def get(path, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    get.base = f"http://127.0.0.1:{srv.server_port}"
    yield get
    srv.shutdown()
    srv.server_close()


def test_the_server_answers_for_a_job_and_for_nothing_outside_the_job_folders(site, project):
    project.make_job("001-a", stage="build", worktree=False, round=1)
    (project.path / "secret.txt").write_text("s")
    code, _, body = site("/api/job/001-a")
    assert code == 200 and json.loads(body)["events"]
    assert site("/api/job/002-b")[0] == 404 and site("/api/job/../001-a")[0] == 404
    assert site("/jobs/001-a/job.json")[0] == 200
    assert site("/jobs/../../secret.txt")[0] == 404 and site("/jobs/%2e%2e/%2e%2e/secret.txt")[0] == 404
    assert site("/api/state", Host="evil.example")[0] == 403 and site("/api/tests", Host="evil.example")[0] == 403


def test_the_tests_view_answers_on_a_machine_where_nothing_ran_yet(site, tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_QUEUE_DIR", str(tmp_path / "no-queue"))
    code, _, body = site("/api/tests")
    got = json.loads(body)
    assert code == 200 and got["commands"] == got["latest"] == got["shares"] == [] and got["files"] in ([], {"loading": True})


# ---- what the page can change --------------------------------------------------------------------------------


@pytest.fixture
def answer(dash, project):
    """answer(body, job="001-a", **headers) → (status, text): a POST as the page sends it, with some headers changed or, with None, left out."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    project.make_job("001-a", stage="needs-human", worktree=False, round=1)
    (project.jobs / "001-a" / "decision.md").write_text("ESCALATE\nHead: abcdef1\n\n## For the human\n1. **Which?**\n   - A (recommended): x\n   - B (needs a change): y\n")

    def _answer(body, job="001-a", path=None, **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        sent = {"Origin": f"http://127.0.0.1:{srv.server_port}", "Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/api/{path or f'job/{job}'}/answer", data=data, headers={k: v for k, v in sent.items() if v is not None})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    yield _answer
    srv.shutdown()
    srv.server_close()


def asked_of(dash):
    return dash.jobs_section()[0]["needs"]["ask"]


def test_the_page_offers_no_merge_where_dropping_the_job_is_recommended(answer, dash, project):
    says = lambda: [d["say"] for d in dash.jobs_section()[0]["needs"]["do"] if "say" in d]
    assert says() == ["/factory merge 1"]
    path = project.jobs / "001-a" / "decision.md"
    path.write_text(path.read_text().replace("A (recommended)", "A (recommended, drops the job)"))
    assert says() == []


def test_answers_sent_by_the_page_are_kept_for_the_factory_and_shown(answer, dash, project):
    before = (project.jobs / "001-a" / "job.json").read_text()
    ask = asked_of(dash)
    assert ask["given"] is None and dash.state()["listening"] == {"now": False, "told": None}
    assert answer({"asked": ask["id"], "answers": [{"n": 1, "option": 1}]}) == (200, "Kept.")
    assert asked_of(dash)["given"]["answers"] == [{"option": 1}]
    assert (project.jobs / "001-a" / "job.json").read_text() == before  # the job itself is factory-job's to move
    assert sorted(p.name for p in (project.jobs / "001-a").iterdir()) == ["answers.json", "decision.md", "job.json"]


@pytest.mark.parametrize("headers, status", [
    ({"Origin": None}, 403), ({"Origin": "https://evil.example"}, 403), ({"Origin": "null"}, 403), ({"Origin": "http://127.0.0.1:1"}, 403),
    ({"Host": "evil.example", "Origin": "http://evil.example"}, 403), ({"Content_Type": "text/plain"}, 415),
    ({"Content_Type": "application/x-www-form-urlencoded"}, 415)])
def test_no_other_website_can_send_an_answer(answer, dash, project, headers, status):
    assert answer({"asked": asked_of(dash)["id"], "answers": [{"n": 1, "option": 0}]}, **headers)[0] == status
    assert not (project.jobs / "001-a" / "answers.json").exists()


def test_what_is_no_answer_to_an_open_question_is_refused(answer, dash, project):
    ask = asked_of(dash)["id"]
    good = {"asked": ask, "answers": [{"n": 1, "option": 0}]}
    assert answer({**good, "asked": "old"})[0] == 409
    assert answer({**good, "answers": []}) == (400, "Not sent: still to answer: your answer.")
    assert answer(b"{nope")[0] == 400 and answer([1])[0] == 400 and answer({**good, "more": "x" * 200_001})[0] == 413
    assert answer(good, job="002-b")[0] == 404 and answer(good, job="..%2f001-a")[0] == 404
    project.make_job("001-a", stage="build", worktree=False, round=2)  # someone answered in Claude meanwhile
    assert answer(good) == (409, "The job has moved on, and no longer asks this.")
    assert not (project.jobs / "001-a" / "answers.json").exists()


def test_a_job_file_can_run_nothing_and_the_page_talks_to_this_server_only(site, project):
    project.make_job("001-a", stage="build", worktree=False, round=1)
    (project.jobs / "001-a" / "x.html").write_text("<script>alert(1)</script>")
    _, headers, _ = site("/jobs/001-a/x.html")
    assert headers["Content-Security-Policy"].startswith("sandbox;") and headers["X-Content-Type-Options"] == "nosniff"
    _, headers, page = site("/")
    assert "connect-src 'self'" in headers["Content-Security-Policy"]
    assert not re.search(r"(?:src|href)=[\"']https?:|url\((?!/fonts/)|@import", page)  # nothing is loaded from elsewhere
    assert "font-src 'self'" in headers["Content-Security-Policy"]
    for address in re.findall(r"url\((/fonts/[^)]+)\)", page):
        with urllib.request.urlopen(site.base + address, timeout=10) as r:
            assert r.headers["Content-Type"].startswith("font/woff2") and r.read(4) == b"wOF2"
    assert (PLUGIN / "dashboard" / "fonts" / "OFL.txt").exists()  # the font's licence goes with it


def test_the_page_never_builds_html_out_of_text():
    page = (PLUGIN / "dashboard" / "dashboard.html").read_text()
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", page)


def test_tracker_seam_refuses_unknown_types_and_builds_github_lazily(project):
    with pytest.raises(common.ConfigError, match="must be"):
        tracker.get_tracker({"tracker": {"type": "jira"}}, project.path)
    lazy = tracker.Lazy(tracker.get_tracker, {"tracker": {"type": "github"}}, project.path)
    assert lazy._real is None  # building it needs nothing until a method is used


def test_closes_finds_every_issue_a_pr_body_closes():
    assert tracker.closes("Summary\n\nCloses #7, closes #8\nFixes: #9") == {7, 8, 9}
    assert tracker.closes(None) == set()


def test_the_causes_view_answers_without_a_record_and_with_one(site, project):
    import causes
    empty = json.loads(site("/api/causes")[2])
    assert empty["causes"] == [] and empty["lost"] == 0
    for job in ("001-a", "002-b"):
        causes.add(project.jobs, causes.failure({"id": job, "issue": int(job[:3]), "round": 1}, "full", "e2e", "intermittent", []))
    assert causes.summary(project.jobs)["causes"][0]["repeats"] and causes.summary(project.jobs)["spared"] == 2


def test_a_paused_job_takes_no_place(dash, project):
    project.make_job("001-a", stage="review", worktree=False, round=1, agents={"reviewers": {}},
                     paused={"kind": "timeout", "mode": "full", "base": "x", "why": "e2e ran out of time twice", "at": "x"})
    assert dash.state()["busy"] == 0


def test_a_job_paused_on_purpose_keeps_its_place(dash, project):
    project.make_job("001-a", stage="review", worktree=False, round=1, paused={"kind": "asked", "why": "x", "at": "2026-01-01T00:00:00Z"})
    assert dash.state()["busy"] == 1


def test_a_queued_job_names_the_job_that_blocks_it_now(dash, project):
    """It was queued behind #1, which has merged; #3 still holds one of its files."""
    project.make_job("001-a", stage="merged", worktree=False, round=1, spec=spec_with("src/x.py"))
    project.make_job("002-b", stage="queued", worktree=False, waiting_for="001-a: src/x.py", spec=spec_with("src/x.py", "src/y.py"))
    project.make_job("003-c", stage="build", worktree=False, round=1, spec=spec_with("src/y.py"))
    text = lambda: next(j for j in dash.jobs_section() if j["id"] == "002-b")["text"]
    assert text() == "It waits for the job for #3, which changes the same file: src/y.py."
    assert dash.job_detail("002-b")["text"] == text()
    project.make_job("003-c", stage="needs-human", worktree=False, round=1, spec=spec_with("src/y.py"))
    dash._blockers.at = 0
    assert text() == "The files it waited for are free. It starts when there is a place for it."
    dash._blockers.compute, dash._blockers.at = lambda: 1 / 0, 0
    assert text() == "It waits for another job, which changes the same files."


def test_a_command_that_hangs_neither_holds_up_the_page_nor_breaks_it(load, project, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"}, dashboard={"remote_runs": "sleep 30"})
    mod = load("factory-dashboard", project)
    mod.setup()
    monkeypatch.setattr(mod.remoteruns.ask, "__defaults__", (0.5,))
    began = time.monotonic()
    assert mod.state()["remote"] == {"runs": [], "trouble": None} and time.monotonic() - began < 0.4
    while not mod._asked.value.get("trouble"):
        assert time.monotonic() - began < 10
        time.sleep(0.02)
    mod.SECTIONS["remote"].at = 0
    assert "no answer within 0.5 seconds" in mod.state()["remote"]["trouble"] and mod.state()["jobs"] == []
    assert "error" not in mod.tests_detail()
