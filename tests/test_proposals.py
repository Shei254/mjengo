"""What the retro proposes, what a person says to it, and that nothing leaves the machine before (lib/proposals.py, ADR 0027)."""

import json
import os
import subprocess
import sys

import pytest

import causes
import common
import proposals
import tracker
from common import Refused
from conftest import BIN, git
from test_causes import failure
from test_dashboard_tracker import answer, dash  # noqa: F401  (fixtures)
from test_questions import until

FLAKY = "suite:front end:intermittent"
TEST = "test:a.test.ts > x"


def hit(project, *jobs, **kw):
    causes.add(project.jobs, *(failure(j, **kw) for j in jobs))


@pytest.fixture
def two(project):
    """A project whose front end failed now and then in two jobs, in another test each time, so that there is one cause."""
    project.config(retro={"enabled": True}, tracker={"type": "markdown"}, code_host={"type": "none"})
    hit(project, "001-a", tests=["a.test.ts > x"])
    hit(project, "002-b", tests=["b.test.ts > y"])
    return project


def propose(project, kind="issue", title="Fix the test", text="It fails now and then.", keys=(FLAKY,), patch=None):
    return proposals.propose(project.path, common.load_config(project.path), kind, title, text, list(keys), patch)["id"]


def carry(project, pid, **kw):
    return proposals.carry_out(project.path, common.load_config(project.path), pid, **kw)


def states(project):
    return {p["id"]: p["state"] for p in proposals.listed(project.jobs)}


def keys(found):
    return [g["key"] for g in found]


# ---- when a retro starts ---------------------------------------------------------------------------------------------


def test_a_cause_is_due_once_it_hits_a_second_job(project):
    hit(project, "001-a")
    assert proposals.due(project.jobs) == []
    hit(project, "002-b")
    assert set(keys(proposals.due(project.jobs))) == {FLAKY, TEST}


def test_old_jobs_alone_start_nothing_unless_a_person_asks(project):
    hit(project, "001-a", "002-b", source="import")
    assert proposals.due(project.jobs) == [] and len(proposals.due(project.jobs, asked=True)) == 2


def test_a_cause_that_was_looked_into_is_due_again_only_when_it_hits_another_job(two):
    got = proposals.start(two.jobs)
    assert (got["run"], keys(got["causes"])) == ("r1", [FLAKY]) and [e["job"] for e in got["causes"][0]["events"]] == ["001-a", "002-b"]
    assert proposals.start(two.jobs)["causes"] == [] and len(proposals.start(two.jobs, asked=True)["causes"]) == 1
    hit(two, "002-b", rnd=2, tests=[])
    assert proposals.due(two.jobs) == []
    hit(two, "003-c", tests=[])
    assert keys(proposals.due(two.jobs)) == [FLAKY]


def test_what_did_not_fit_in_one_run_is_due_in_the_next(project):
    hit(project, "001-a", "002-b", tests=[f"a.test.ts > {n}" for n in range(4)])
    first, second = proposals.start(project.jobs)["causes"], proposals.start(project.jobs)["causes"]
    assert (len(first), len(second)) == (3, 2) and not set(keys(first)) & set(keys(second))


# ---- proposing -------------------------------------------------------------------------------------------------------


def test_three_proposals_at_most_wait_and_a_cause_has_one(project):
    project.config(retro={"enabled": True})
    hit(project, "001-a", "002-b", tests=[f"a.test.ts > {n}" for n in range(4)])
    for n in range(3):
        propose(project, keys=[f"test:a.test.ts > {n}"])
        if n == 0:
            with pytest.raises(Refused, match="p1 is already about"):
                propose(project, keys=["test:a.test.ts > 0"])
    with pytest.raises(Refused, match="3 proposals are open"):
        propose(project, keys=["test:a.test.ts > 3"])
    assert proposals.due(project.jobs) == [] and proposals.due(project.jobs, asked=True) == []


@pytest.mark.parametrize("bad, why", [({"title": " "}, "title"), ({"text": ""}, "text"), ({"text": "x" * 10_001}, "text"), ({"keys": ["test:nope"]}, "no such cause"),
                                      ({"keys": []}, "names the causes"), ({"patch": "x"}, "patch"), ({"kind": "settings"}, "patch")])
def test_what_is_no_proposal(two, bad, why):
    with pytest.raises(Refused, match=why):
        propose(two, **bad)
    assert states(two) == {}


@pytest.mark.parametrize("text", ["See #12.", "In 001-a-guardian-who it failed.", "At https://example.com/x", "Ask me@example.com", "In /home/someone/x", "The Kindergarten app"])
def test_a_text_for_mjengos_public_repository_must_not_name_the_project(two, text):
    git(two.path, "remote", "set-url", "origin", "git@github.com:acme/kindergarten.git")
    with pytest.raises(Refused, match="public"):
        propose(two, "mjengo", text=text)
    assert propose(two, "mjengo", text="The reviewer isn't told to look at every width.") == "p1"


# ---- a person answers ------------------------------------------------------------------------------------------------


def test_only_an_accepted_proposal_is_carried_out_and_only_once(two):
    t = tracker.get_tracker(common.load_config(two.path), two.path)
    pid = propose(two)
    with pytest.raises(Refused, match="only a person accepts"):
        carry(two, pid)
    assert t.list_queue("factory") == []
    proposals.answer(two.jobs, pid, "accept")
    assert states(two) == {pid: "accepted"} and carry(two, pid) == "issue #1"
    issue = t.fetch_issue(1)
    assert issue["title"] == "Fix the test" and [i["number"] for i in t.list_queue("factory")] == [1]
    with pytest.raises(Refused, match="is done"):
        carry(two, pid)
    with pytest.raises(Refused, match="done already"):
        proposals.answer(two.jobs, pid, "decline")


def test_one_that_was_begun_and_never_finished_is_not_done_twice_by_itself(two):
    pid = propose(two)
    proposals.answer(two.jobs, pid, "accept")
    causes.add(two.jobs, {"on": pid, "started": 1.0}, file=proposals.FILE)  # the session died after this
    assert proposals.accepted(two.jobs) == []
    with pytest.raises(Refused, match="never finished"):
        carry(two, pid)
    assert carry(two, pid, again=True) == "issue #1"


def test_a_declined_cause_stays_quiet_until_a_person_asks(two):
    proposals.answer(two.jobs, propose(two), "decline")
    hit(two, "003-c", tests=[])
    assert proposals.due(two.jobs) == [] and keys(proposals.due(two.jobs, asked=True)) == [FLAKY]


def test_later_comes_back_when_the_cause_hits_another_job(two):
    pid = propose(two)
    proposals.answer(two.jobs, pid, "later")
    assert states(two) == {pid: "later"} and proposals.due(two.jobs) == []
    hit(two, "003-c", tests=[])
    assert states(two) == {pid: "open"}
    proposals.answer(two.jobs, pid, "later")
    assert states(two) == {pid: "later"}


# ---- a change of the settings ----------------------------------------------------------------------------------------


def patch_for(project, name, text):
    """What `git diff --cached` prints for one new or changed file, made without touching the checkout's own state."""
    path = project.path / name
    old = path.read_text() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(project.path, "add", "-f", name)
    diff = subprocess.run(["git", "diff", "--cached"], cwd=project.path, capture_output=True, text=True).stdout
    git(project.path, "reset", "-q")
    path.unlink() if old is None else path.write_text(old)
    return diff


def test_a_settings_change_is_exactly_the_patch_on_a_branch_of_its_own(two):
    pid = propose(two, "settings", "Name the browser", patch=patch_for(two, ".factory/checks/note.txt", "hello\n"))
    assert proposals.find(two.jobs, pid)["files"] == [".factory/checks/note.txt"]
    proposals.answer(two.jobs, pid, "accept")
    head = git(two.path, "rev-parse", "HEAD")
    assert "factory/retro-p1" in carry(two, pid)
    assert git(two.path, "diff", "--name-only", "main", "factory/retro-p1") == ".factory/checks/note.txt"
    assert git(two.path, "rev-parse", "HEAD") == head and not (common.worktrees_dir(two.path) / "retro-p1").exists()


@pytest.mark.parametrize("name", ["src/app.py", ".github/workflows/ci.yml", ".factory/jobs/x.json"])
def test_a_settings_change_touches_nothing_else(two, name):
    with pytest.raises(Refused, match="not a setting"):
        propose(two, "settings", patch=patch_for(two, name, "x\n"))


def test_a_patch_that_no_longer_applies_leaves_nothing_behind_and_says_so(two):
    (two.path / "AGENTS.md").write_text("one\n")
    git(two.path, "add", "AGENTS.md")
    git(two.path, "commit", "-q", "-m", "agents")
    two.config(retro={"enabled": True}, context_files=["AGENTS.md"], tracker={"type": "markdown"}, code_host={"type": "none"})
    pid = propose(two, "settings", patch=patch_for(two, "AGENTS.md", "two\n"))
    proposals.answer(two.jobs, pid, "accept")
    (two.path / "AGENTS.md").write_text("three\n")
    git(two.path, "commit", "-q", "-am", "moved on")
    with pytest.raises(Refused):
        carry(two, pid)
    p = proposals.find(two.jobs, pid)
    assert p["state"] == "stuck" and p["failed"] and git(two.path, "branch", "--list", "factory/*") == "" and proposals.accepted(two.jobs) == []


# ---- a flaw of mjengo ------------------------------------------------------------------------------------------------


def test_a_flaw_of_mjengo_goes_to_its_own_repository_word_for_word(two, tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "gh").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/args\ncat > {tmp_path}/body\necho https://github.com/x/y/issues/7\n')
    (fake / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    pid = propose(two, "mjengo", "Look at every width", "The UI reviewer checks one width only.")
    assert not (tmp_path / "args").exists()
    proposals.answer(two.jobs, pid, "accept")
    assert carry(two, pid) == "https://github.com/x/y/issues/7"
    assert (tmp_path / "args").read_text().split("\n")[:4] == ["issue", "create", "-R", proposals.mjengo_repo()]
    assert (tmp_path / "body").read_text() == "The UI reviewer checks one width only."


# ---- the commands, the session and the page ----------------------------------------------------------------------------


def test_the_retro_works_from_the_command_line(two):
    assert two.run("factory-retro", "due").stdout == f"{FLAKY}\t2 jobs: 001-a, 002-b\n"
    assert keys(json.loads(two.run("factory-retro", "start").stdout)["causes"]) == [FLAKY]
    res = two.run("factory-retro", "propose", "issue", "--title", "Fix it", "--cause", FLAKY, stdin="Why and how.")
    assert res.stdout == "p1: waits on the dashboard\n", res.stderr
    assert two.run("factory-retro", "proposals").stdout == "p1\topen\tissue\tFix it\n"
    assert two.run("factory-retro", "carry-out", "p1").returncode == 1


def test_with_the_retro_off_nothing_is_due_or_written(project):
    project.config()
    hit(project, "001-a", "002-b")
    for args in (("due",), ("start",), ("propose", "issue", "--title", "x", "--cause", FLAKY), ("carry-out", "p1")):
        assert project.run("factory-retro", *args, stdin="x").returncode == 1
    assert not (project.jobs / proposals.FILE).exists()


def test_a_listening_session_and_the_queue_hear_of_an_accepted_proposal(two):
    pid = propose(two)
    p = subprocess.Popen([sys.executable, str(BIN / "factory-job"), "listen"], cwd=two.path, stdout=subprocess.PIPE, text=True)
    until(lambda: (two.jobs / ".listening").exists())
    assert p.poll() is None
    proposals.answer(two.jobs, pid, "accept")
    assert p.communicate(timeout=15)[0] == "proposal p1: accepted on the dashboard. Run `factory-retro carry-out p1`\n"
    assert two.run("factory-job", "queue").stdout == "answer\t-\tp1\tproposal\taccepted on the dashboard: factory-retro carry-out p1\n"
    two.run("factory-retro", "carry-out", pid)
    assert "proposal" not in two.run("factory-job", "queue").stdout


def test_the_page_shows_proposals_and_keeps_what_a_person_says(answer, dash, project):  # noqa: F811
    dash.CONFIG["retro"]["enabled"] = True
    hit(project, "001-a", "002-b")
    pid = propose(project)
    assert dash.state()["proposals"] == 1
    [p] = dash.causes_view()["proposals"]
    assert (p["state"], p["causes"]) == ("open", ["front end fails now and then"])

    def say(what, **kw):
        return answer({"answer": what}, path=f"proposal/{pid}", **kw)
    assert say("accept", Origin="https://evil.example")[0] == 403 and say("merge")[0] == 409 and states(project) == {pid: "open"}
    assert say("accept") == (200, "Kept.") and dash.state()["proposals"] == 0 and states(project) == {pid: "accepted"}
    assert say("decline")[0] == 409


def test_with_the_retro_off_the_page_shows_and_keeps_none(answer, dash, project):  # noqa: F811
    assert dash.state()["proposals"] == 0 and "proposals" not in dash.causes_view()
    assert answer({"answer": "accept"}, path="proposal/p1")[0] == 409 and not (project.jobs / proposals.FILE).exists()
