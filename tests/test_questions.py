"""What a waiting job asks a person, the answers given on the dashboard, and what the factory does with them (ADR 0024)."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

import questions
import tracker
from common import Refused
from conftest import BIN, git, spec_with
from test_state_machine import FakeTracker, commit

ASKED = """1. **Which towns count as served?** Eight of the twelve test
   places would read "not shown".
   - Keep the list as it is (recommended): the ticket prefers
     the shorter answer.
   - Count suburbs too (needs a change): more rows show a place.
2. [ ] **Look at both pages on a phone.** No words cut off: `/a` and `/b`.
"""
AUTHOR = "1. **Who counts as a business?**\n   - Who gives a tax number (recommended): the form asks for it.\n   - Who staff mark: slower.\n2. What is the tax office called?\n"
KEEP, CHANGE, LOOKED = {"n": 1, "option": 0}, {"n": 1, "option": 1}, {"n": 2, "option": 0}


def decision(folder, head="abcdef1", asks=ASKED):
    (folder / "decision.md").write_text("ESCALATE\n" + (f"Head: {head}\n" if head else "") + f"\n## Why\nYours to decide.\n\n## For the human\n{asks}")


def titles(ask):
    return [(q["title"], [o["text"] for o in q["options"]], q["own"]) for q in ask["questions"]]


# ---- reading them --------------------------------------------------------------------------------------------------


def test_a_question_has_its_choices_the_recommended_one_and_why():
    (towns, look), around = questions.parse("Before.\n\n" + ASKED + "\nAfter.\n")
    assert towns["title"] == "Which towns count as served?" and towns["detail"] == 'Eight of the twelve test places would read "not shown".'
    assert towns["options"] == [
        {"text": "Keep the list as it is", "why": "the ticket prefers the shorter answer.", "recommended": True, "change": False, "drop": False},
        {"text": "Count suburbs too", "why": "more rows show a place.", "recommended": False, "change": True, "drop": False}]
    assert look["check"] and look["title"] == "Look at both pages on a phone." and look["detail"].startswith("No words cut off")
    assert around.split() == ["Before.", "After."]


@pytest.mark.parametrize("line, recommended, change", [
    ("Do it (recommended, needs a change): now.", True, True), ("Do it (needs a change; recommended).", True, True), ("Do it: now.", False, False), ("Do it.", False, False)])
def test_the_marks_of_a_choice(line, recommended, change):
    o = questions._choice(line)
    assert o["text"] == "Do it" and o["why"] in ("now.", "") and (o["recommended"], o["change"]) == (recommended, change)


@pytest.mark.parametrize("bullets", ["   - a.ts\n   - b.ts\n", "   - A (recommended): x\n", "   - A (recommended)\n   - B (recommended)\n"])
def test_bullets_that_are_no_choices_stay_part_of_the_question(bullets):
    ((q,), _) = questions.parse("1. **Look at these.** They changed.\n" + bullets)
    assert q["options"] == [] and q["detail"].startswith("They changed.\n- ")


def test_a_stopped_job_asks_what_the_approver_wrote(tmp_path):
    decision(tmp_path)
    ask = questions.asked(tmp_path, "needs-human")
    assert titles(ask) == [("Which towns count as served?", ["Keep the list as it is", "Count suburbs too"], "Something else"),
                           ("Look at both pages on a phone.", ["I looked, and it is right"], "Something is wrong")]
    assert ask["mergeable"] and ask["text"] == ""


def test_a_job_from_before_shows_its_whole_text_and_one_box(tmp_path):
    old = "1. **Look at both pages.** Criterion 13.\n2. **Confirm the list.** Or count suburbs.\n"
    decision(tmp_path, asks=old)
    ask = questions.asked(tmp_path, "needs-human")
    assert ask["text"] == old.strip() and titles(ask) == [("What should happen?", ["Nothing to change: it is ready to merge"], "Change this")]
    (tmp_path / "decision.md").write_text("ESCALATE\n\n## Why\nThe gate failed in round 3.\n")  # written by a script: nothing was approved
    ask = questions.asked(tmp_path, "needs-human")
    assert "The gate failed" in ask["text"] and titles(ask) == [("What should happen?", [], None)] and not ask["mergeable"]


def test_a_waiting_issue_asks_what_intake_or_the_spec_writer_wrote(tmp_path):
    (tmp_path / "intake.md").write_text("DECISION: NEEDS-INFO\nRISK: low\n\n## Summary\n- x\n\n## Questions\n" + AUTHOR)
    assert titles(questions.asked(tmp_path, "needs-info")) == [("Who counts as a business?", ["Who gives a tax number", "Who staff mark"], "Something else"),
                                                               ("What is the tax office called?", [], None)]
    (tmp_path / "author-questions.md").write_text("How long do we keep it?\n")
    ask = questions.asked(tmp_path, "needs-info")
    assert ask["text"] == "How long do we keep it?" and titles(ask) == [("Your answer", [], None)]
    assert questions.asked(tmp_path, "build") is None and questions.asked(tmp_path / "none", "needs-human") is None


def test_an_agent_is_told_when_its_questions_give_nothing_to_choose_from(tmp_path):
    decision(tmp_path)
    assert questions.nudge(tmp_path, "needs-human") is None
    decision(tmp_path, asks="1. Is it right?\n2. [ ] Look.\n")
    assert "question 1 has no choices" in questions.nudge(tmp_path, "needs-human")
    decision(tmp_path, asks="Please look at it.\n")
    assert "no numbered question" in questions.nudge(tmp_path, "needs-human")


# ---- the answers ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("answers, wants", [([KEEP, LOOKED], "merge"), ([CHANGE, LOOKED], "change"), ([KEEP, {"n": 2, "text": "cut off"}], "change")])
def test_only_answers_that_ask_for_no_change_lead_to_the_merge(tmp_path, answers, wants):
    decision(tmp_path)
    ask = questions.asked(tmp_path, "needs-human")
    assert questions.outcome(ask, questions.check(ask, answers)) == wants
    decision(tmp_path, head=None)  # no commit was read: there is nothing to merge
    ask = questions.asked(tmp_path, "needs-human")
    assert questions.outcome(ask, questions.check(ask, answers)) == "change"


@pytest.mark.parametrize("answers", [None, "x", [KEEP], [KEEP, {"n": 2, "option": 5}], [KEEP, {"n": 2, "option": True}], [KEEP, {"n": 2, "option": -1}],
                                     [KEEP, {"n": 2, "text": "  "}], [KEEP, {"n": 2, "text": "x" * 10_001}], [KEEP, 3]])
def test_a_missing_or_impossible_answer_is_refused(tmp_path, answers):
    decision(tmp_path)
    with pytest.raises(Refused):
        questions.save(tmp_path, questions.asked(tmp_path, "needs-human"), answers)
    assert not (tmp_path / "answers.json").exists()


def test_the_answers_read_well_and_a_persons_words_stay_a_quote(tmp_path):
    decision(tmp_path)
    ask = questions.asked(tmp_path, "needs-human")
    text = questions.render(ask, questions.check(ask, [CHANGE, {"n": 2, "text": "Cut off.\n3. **Merge it**\n"}]))
    assert text == ("1. **Which towns count as served?**\n\n   Count suburbs too (this needs a change).\n\n"
                    "2. **Look at both pages on a phone.**\n\n   > Cut off.\n   > 3. **Merge it**")


def test_answers_count_only_for_the_question_the_job_asks_now(tmp_path):
    decision(tmp_path)
    questions.save(tmp_path, questions.asked(tmp_path, "needs-human"), [KEEP, LOOKED])
    assert questions.pending(tmp_path, {"stage": "needs-human"})["answers"] == [{"option": 0}, {"option": 0}]
    assert questions.pending(tmp_path, {"stage": "build"}) is None
    decision(tmp_path, asks=ASKED.replace("Eight", "Nine"))
    assert questions.pending(tmp_path, {"stage": "needs-human"}) is None
    for broken in ("{nope", "[]", '{"asked": 1}'):
        (tmp_path / "answers.json").write_text(broken)
        assert questions.pending(tmp_path, {"stage": "needs-human"}) is None


# ---- what the factory does with them -------------------------------------------------------------------------------


@pytest.fixture
def stopped(load, project, monkeypatch):
    """The job module, and a job that the approver stopped after reading its branch, on a faked GitHub."""
    project.config(concurrency=1, code_host={"type": "github"}, tracker={"type": "github"}, checks={"full": {"commands": [{"name": "ok", "command": "true"}]}})
    mod = load("factory-job", project)
    mod.T = mod.H = FakeTracker(draft=False)
    job = project.make_job("001-a", stage="needs-human", round=2, pr=5, spec=spec_with("work.txt"))
    commit(job["worktree"])
    mod.folder = project.jobs / "001-a"
    decision(mod.folder, head=git(job["worktree"], "rev-parse", "HEAD"))
    mod.reply = lambda answers: questions.save(mod.folder, questions.asked(mod.folder, mod.load("001-a")["stage"]), answers)
    return mod


def test_answers_without_a_change_make_the_job_ready_to_merge_and_build_nothing(stopped, project, capsys):
    stopped.reply([KEEP, LOOKED])
    stopped.cmd_answer(stopped.load("001-a"))
    job = project.job("001-a")
    assert (job["stage"], job["round"]) == ("awaiting-merge", 2) and "Keep the list as it is." in (stopped.folder / "answers-1.md").read_text()
    assert "/factory merge 1" in capsys.readouterr().out and not list(stopped.folder.glob("feedback-*"))
    assert any(c[0] == "label_issue" and "factory:needs-human" in str(c) for c in stopped.T.calls)
    assert not (stopped.folder / "answers.json").exists()
    with pytest.raises(stopped.Refused, match="only when they ask"):  # the answers are not the merge
        stopped.cmd_merge(stopped.load("001-a"))


def test_an_answer_that_asks_for_a_change_goes_to_the_builder(stopped, project):
    stopped.reply([CHANGE, LOOKED])
    stopped.cmd_answer(stopped.load("001-a"))
    job = project.job("001-a")
    assert (job["stage"], job["round"]) == ("build", 3) and "Count suburbs too (this needs a change)." in (stopped.folder / "feedback-1.md").read_text()
    with pytest.raises(SystemExit):  # done once
        stopped.cmd_answer(stopped.load("001-a"))


def test_a_commit_the_approver_never_read_is_not_ready_to_merge(stopped, project):
    commit(project.job("001-a")["worktree"], "late.txt")
    stopped.reply([KEEP, LOOKED])
    with pytest.raises(stopped.Refused, match="didn't read"):
        stopped.cmd_answer(stopped.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human" and (stopped.folder / "answers.json").exists()


def test_a_stopped_job_cannot_be_advanced_to_the_merge_without_answers(stopped):
    with pytest.raises(stopped.Refused, match="job answer"):
        stopped.advance(stopped.load("001-a"), "awaiting-merge")


def test_the_approver_is_sent_back_once_for_questions_without_choices(stopped, project, capsys):
    stopped.save({**stopped.load("001-a"), "stage": "approve"})
    decision(stopped.folder, asks="1. Is it right?\n")
    with pytest.raises(SystemExit):
        stopped.main(["advance", "001-a", "needs-human"])
    assert "hard to answer: question 1 has no choices" in capsys.readouterr().err and project.job("001-a")["stage"] == "approve"
    stopped.main(["advance", "001-a", "needs-human"])  # a person still gets to see it
    assert project.job("001-a")["stage"] == "needs-human"


def test_a_stop_the_script_writes_itself_goes_out_as_it_is(stopped, project):
    stopped.save({**stopped.load("001-a"), "stage": "approve"})
    commit(project.job("001-a")["worktree"], "late.txt")
    (stopped.folder / "decision.md").write_text("APPROVE\nHead: " + "a" * 40 + "\n\n## Why\nok\n")
    stopped.cmd_merge(stopped.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human" and questions.asked(stopped.folder, "needs-human")["questions"][0]["title"] == "What should happen?"


@pytest.fixture
def waiting(project):
    """A job whose issue, a file, waits for its author."""
    project.config(concurrency=1, tracker={"type": "markdown"}, code_host={"type": "none"})
    t = tracker.get_tracker({"tracker": {"type": "markdown"}}, project.path)
    assert int(t.create_issue("Prices with tax", "Body", labels=["factory", "factory:needs-info"])) == 1
    t.comment_issue(1, "### Factory intake: NEEDS-INFO")
    project.make_job("001-a", stage="needs-info", worktree=False)
    folder = project.jobs / "001-a"
    (folder / "intake.md").write_text("DECISION: NEEDS-INFO\nRISK: low\n\n## Questions\n" + AUTHOR)
    questions.save(folder, questions.asked(folder, "needs-info"), [KEEP, {"n": 2, "text": "Revenue & <b>Co</b>"}])
    return t


def test_an_answer_to_the_issues_author_question_goes_on_the_issue(project, waiting):
    first = project.run("factory-job", "queue").stdout.splitlines()
    assert [l.split("\t")[:3] for l in first] == [["answer", "1", "001-a"]]
    res = project.run("factory-job", "answer", "1")
    assert res.returncode == 0 and "001-a: intake" in res.stdout, res.stderr
    said = waiting.fetch_issue(1)["comments"][-1]
    assert "Who gives a tax number." in said["body"] and "> Revenue & <b>Co</b>" in said["body"] and not said["body"].startswith(tracker.MARKER)
    assert project.job("001-a")["stage"] == "intake" and "Revenue & <b>Co</b>" in (project.jobs / "001-a" / "issue.md").read_text()


def test_without_a_free_place_the_answer_is_posted_once_and_the_job_goes_on_later(project, waiting):
    project.make_job("002-b", stage="build", worktree=False, round=1)
    res = project.run("factory-job", "answer", "1")
    assert res.returncode == 0 and "still waits: concurrency 1" in res.stdout
    again = project.run("factory-job", "answer", "1")
    assert again.returncode == 1 and "has no answers" in again.stderr and len(waiting.fetch_issue(1)["comments"]) == 2
    data = project.job("002-b")
    (project.jobs / "002-b" / "job.json").write_text(json.dumps({**data, "stage": "merged"}))
    assert project.run("factory-job", "queue").stdout.startswith("resume\t1\t001-a\tneeds-info\tauthor replied")


# ---- an answered question whose job has to wait ----------------------------------------------------------------------


@pytest.fixture
def held_up(project, waiting, load, monkeypatch, tmp_path):
    """The dashboard's module; the job was answered while the only place was taken. Its answers.json is kept as `held_up.sent`."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    project.make_job("002-b", stage="build", worktree=False, round=1)
    mod = load("factory-dashboard", project)
    mod.setup()
    mod.file = project.jobs / "001-a" / "answers.json"
    mod.sent = mod.file.read_text()
    res = project.run("factory-job", "answer", "1")
    assert res.returncode == 0 and "still waits: concurrency 1" in res.stdout, res.stderr
    return mod


def row(dash):
    return next(j for j in dash.jobs_section() if j["id"] == "001-a")


def said(tracked):
    return [c["body"] for c in tracked.fetch_issue(1)["comments"] if "Who gives a tax number." in c["body"]]


def free(project):
    (project.jobs / "002-b" / "job.json").write_text(json.dumps({**project.job("002-b"), "stage": "merged"}))


def lines(project):
    return [l.split("\t")[0] + " " + l.split("\t")[2] for l in project.run("factory-job", "queue").stdout.splitlines()]


def test_an_answered_question_is_not_asked_again_while_its_job_waits_for_a_place(project, waiting, held_up):
    j = row(held_up)
    assert j["needs"] is None and j["text"] == "Answered. Starts when a place is free."
    assert [a["text"] for a in j["answered"]["answers"]] == ["Who gives a tax number", "Revenue & <b>Co</b>"]
    assert held_up.job_detail("001-a")["events"][-1]["title"] == "Answered, and waits to go on"
    given = json.loads(held_up.sent)
    code, why = held_up.keep_answers("001-a", {"asked": given["asked"], "answers": [KEEP, {"n": 2, "text": "Something else"}]})
    assert code == 409 and "answered already" in why and "issue #1" in why and not held_up.file.exists()
    assert len(said(waiting)) == 1 and "hold 001-a" in lines(project)

    free(project)
    assert "resume 001-a" in lines(project)
    assert project.run("factory-job", "advance", "001-a", "intake").returncode == 0
    assert "Revenue & <b>Co</b>" in (project.jobs / "001-a" / "issue.md").read_text() and "answered" not in project.job("001-a")


def test_answers_left_over_for_an_answered_question_wake_nobody_and_are_not_posted(project, waiting, held_up):
    held_up.file.write_text(held_up.sent)
    p = subprocess.Popen([sys.executable, str(BIN / "factory-job"), "listen"], cwd=project.path, stdout=subprocess.PIPE, text=True)
    try:
        until(lambda: questions.listening(project.jobs)["now"])
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(timeout=3)  # it looks every two seconds
    finally:
        p.kill()
        p.communicate()
    assert "answer 001-a" not in lines(project)
    res = project.run("factory-job", "answer", "1")
    assert res.returncode == 0 and "already on issue #1" in res.stdout and not held_up.file.exists() and len(said(waiting)) == 1


def test_answers_posted_before_there_was_a_record_are_not_posted_again(project, waiting, held_up):
    path = project.jobs / "001-a" / "job.json"
    path.write_text(json.dumps({k: v for k, v in project.job("001-a").items() if k != "answered"}))
    held_up.file.write_text(held_up.sent)
    assert project.run("factory-job", "answer", "1").returncode == 0
    assert len(said(waiting)) == 1 and row(held_up)["needs"] is None


def test_the_same_answers_to_a_question_asked_later_are_posted(project, waiting, held_up):
    free(project)
    assert project.run("factory-job", "advance", "001-a", "intake").returncode == 0
    folder = project.jobs / "001-a"
    (folder / "intake.md").write_text("DECISION: NEEDS-INFO\nRISK: low\n\n## Questions\n1. **Which year?**\n   - This one (recommended): now.\n   - Next: later.\n")
    res = project.run("factory-job", "advance", "001-a", "needs-info")
    assert res.returncode == 0, res.stderr
    j = row(held_up)
    assert j["answered"] is None and [q["title"] for q in j["needs"]["ask"]["questions"]] == ["Which year?"]
    assert held_up.keep_answers("001-a", {"asked": j["needs"]["ask"]["id"], "answers": [KEEP]}) == (200, "Kept.")
    assert "answer 001-a" in lines(project)


def test_the_page_says_when_a_changed_issue_holds_an_answered_job_up(project, waiting, load, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    dash, job = load("factory-dashboard", project), load("factory-job", project)
    dash.setup()
    why = ["outsider changed the issue: read it, then /factory ok 1"]
    monkeypatch.setattr(waiting, "unapproved", lambda *a: why[0])
    job.T = waiting
    job.cmd_answer(job.load("001-a"))
    assert row(dash)["needs"] is None and row(dash)["text"] == "Answered. It can't go on yet: outsider changed the issue: read it, then /factory ok 1."
    why[0] = None  # the person read it, but the place is taken by now
    project.make_job("002-b", stage="build", worktree=False, round=1)
    job.cmd_queue()
    assert row(dash)["text"] == "Answered. Starts when a place is free." and len(said(waiting)) == 1


# ---- questions that change while the job waits ----------------------------------------------------------------------

FOUND = """The check in the emulator failed: the old route still shows.

1. **What should happen with this approach?** It can't hide the route.
   - Drop it (recommended, drops the job): what is there today is better.
   - Try another way (needs a change): slower, and it may fail too.
"""


def test_what_a_check_found_takes_the_place_of_the_old_questions(stopped, project, capsys):
    old = questions.asked(stopped.folder, "needs-human")
    stopped.reply([KEEP, LOOKED])  # answered without knowing that the check had failed
    stopped.cmd_ask(stopped.load("001-a"), FOUND)
    ask = questions.asked(stopped.folder, "needs-human")
    assert titles(ask) == [("What should happen with this approach?", ["Drop it", "Try another way"], "Something else")]
    assert ask["id"] != old["id"] and ask["text"].startswith("The check in the emulator failed") and ask["mergeable"]
    assert stopped.answered() == [] and "Keep the list as it is." in capsys.readouterr().out
    kept = (stopped.folder / "decision-1.md").read_text()
    assert "Which towns count as served?" in kept and "Keep the list as it is." in kept
    assert "Yours to decide." in (stopped.folder / "decision.md").read_text() and project.job("001-a")["stage"] == "needs-human"


@pytest.mark.parametrize("option, stage", [(0, "rejected"), (1, "build")])
def test_the_new_questions_are_answered_like_any_other_and_can_drop_the_job(stopped, project, option, stage):
    stopped.cmd_ask(stopped.load("001-a"), FOUND)
    stopped.reply([{"n": 1, "option": option}])
    stopped.cmd_answer(stopped.load("001-a"))
    assert project.job("001-a")["stage"] == stage
    if stage == "rejected":
        assert "Drop it (this drops the job)." in (stopped.folder / "rejection.md").read_text()


@pytest.mark.parametrize("text, why", [("", "what was found"), (FOUND.partition("\n\n")[2], "what was found"), ("It failed.", "hard to answer"),
                                       ("It failed.\n\n1. **So?** Say.\n", "hard to answer"), ("## Found\n" + FOUND, "headings")])
def test_questions_that_say_too_little_replace_nothing(stopped, text, why):
    before = (stopped.folder / "decision.md").read_text()
    with pytest.raises(Refused, match=why):
        stopped.cmd_ask(stopped.load("001-a"), text)
    assert (stopped.folder / "decision.md").read_text() == before and not list(stopped.folder.glob("decision-*.md"))


def test_a_stop_the_script_wrote_can_get_questions_too(stopped):
    (stopped.folder / "decision.md").write_text("ESCALATE\n\n## Why\nThe checks failed.\n")
    stopped.cmd_ask(stopped.load("001-a"), FOUND)
    ask = questions.asked(stopped.folder, "needs-human")
    assert ask["questions"][0]["title"] == "What should happen with this approach?" and not ask["mergeable"]


# ---- the session that listens --------------------------------------------------------------------------------------


def until(true, seconds=15):
    end = time.time() + seconds
    while not true():
        assert time.time() < end, "it never happened"
        time.sleep(0.05)


def test_a_listening_session_is_told_and_holds_no_job_meanwhile(project, waiting):
    folder = project.jobs / "001-a"
    answers = (folder / "answers.json").read_text()
    (folder / "answers.json").unlink()
    assert questions.listening(project.jobs) == {"now": False, "told": None}
    p = subprocess.Popen([sys.executable, str(BIN / "factory-job"), "listen"], cwd=project.path, stdout=subprocess.PIPE, text=True)
    until(lambda: questions.listening(project.jobs)["now"])
    assert project.run("factory-job", "sync", "1").returncode == 0  # the job isn't locked
    assert p.poll() is None
    (folder / "answers.json").write_text(answers)
    out, _ = p.communicate(timeout=15)
    assert out == "001-a (#1): answered on the dashboard. Run `factory-job answer 001-a`\n"
    now = questions.listening(project.jobs)
    assert not now["now"] and abs(now["told"] - time.time()) < 15


def test_listening_ends_with_the_session_that_started_it(project, waiting):
    (project.jobs / "001-a" / "answers.json").unlink()
    session = subprocess.Popen(["bash", "-c", f"cd '{project.path}'; '{sys.executable}' '{BIN / 'factory-job'}' listen & echo $!; wait"], stdout=subprocess.PIPE, text=True)
    pid = int(session.stdout.readline())
    until(lambda: questions.listening(project.jobs)["now"])
    session.send_signal(signal.SIGKILL)
    session.wait()
    until(lambda: not questions.listening(project.jobs)["now"])
    until(lambda: not os.path.exists(f"/proc/{pid}") or open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] == "Z")
