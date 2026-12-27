"""Who merges an approved job, and what a merge waits for on GitHub (ADR 0025)."""

import json
from pathlib import Path

import pytest

import common
import init_config
import tracker
from conftest import git, spec_with
from test_state_machine import FakeTracker, approval, commit


class Host(FakeTracker):
    """GitHub's answers about one PR, one per poll; the last one stays. checks: the required ones; every: what each look at all of
    them finds; red: what each look at the base's CI finds. Their last one stays too."""

    def __init__(self, project, *answers, checks=(), every=(), red=()):
        super().__init__(draft=True)
        self.repo, self.answers, self.checks, self.polls = project.path, list(answers) or [{}], list(checks), 0
        self.every, self.red = list(every) or [[]], list(red) or [[]]

    @staticmethod
    def _next(answers):
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return answer() if callable(answer) else answer

    def pr_checks(self, n):
        return self._next(self.every)

    def red_runs(self, base, ref):
        assert (base, ref) == ("main", "origin/main")
        return self._next(self.red)

    def pr_gate(self, n):
        self.polls += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return {**super().pr_gate(n), **(answer() if callable(answer) else answer)}

    def required_checks(self, n):
        return self.checks

    def merges(self):
        return [c for c in self.calls if c[0] == "pr_merge"]


@pytest.fixture
def make(load, project, monkeypatch):
    """make(auto, stage, host) → the job module with a clock that only sleeping moves, and an approved job."""

    def _make(auto, stage="approve", host=None, hosted=True, held=(), **config):
        project.config(concurrency=1, code_host={"type": "github" if hosted else "none"},
                       merge={"auto": auto, "checks_minutes": 10, "held_paths": list(held)},
                       tracker={"type": "github" if hosted else "markdown"},
                       checks={"full": {"commands": [{"name": "ok", "command": "true"}]}}, **config)
        mod = load("factory-job", project)
        if hosted:
            mod.T = mod.H = host or Host(project)
        now = [0.0]
        monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(mod.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
        mod.clock = now
        job = project.make_job("001-a", stage=stage, round=1, pr=5 if hosted else None, spec=spec_with("work.txt"))
        (project.jobs / "001-a" / "round-1").mkdir(exist_ok=True)
        commit(job["worktree"])
        approval(project, job, git(job["worktree"], "rev-parse", "HEAD"), first="ESCALATE" if stage == "needs-human" else "APPROVE")
        return mod

    return _make


# ---- who merges ------------------------------------------------------------------------------------------


def test_by_default_a_person_merges_and_the_job_waits_for_them(make, project):
    assert common.DEFAULTS["merge"]["auto"] is False
    mod = make(auto=False)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "awaiting-merge" and mod.H.merges() == []
    (comment,) = [c for c in mod.H.calls if c[0] == "comment_pr"]
    assert "waiting for a person to merge" in comment[1][1] and "/factory merge 1" in comment[1][1]
    assert [c for c in mod.H.calls if c[0] == "pr_ready"]
    with pytest.raises(mod.Refused, match="only when they ask"):
        mod.cmd_merge(mod.load("001-a"))
    assert mod.H.merges() == []
    mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "merged" and len(mod.H.merges()) == 1


def test_the_automatic_merge_cannot_be_reached_by_a_plain_advance_when_it_is_off(make):
    mod = make(auto=False)
    with pytest.raises(mod.Refused, match="merge.auto is off"):
        mod.advance(mod.load("001-a"), "merging")


def test_waiting_for_a_merge_frees_the_place_but_not_the_files(make, project):
    mod = make(auto=False, stage="awaiting-merge")
    assert mod.running(mod.all_jobs()) == []
    mod.require_slot(None)
    other = project.make_job("002-b", stage="spec", worktree=False, spec=spec_with("work.txt"))
    assert mod.file_conflict(other) == ("001-a", "work.txt")


def test_a_persons_merge_catches_up_and_merges_the_tested_commit(make, project):
    mod = make(auto=False, stage="awaiting-merge")
    project.push_to_main("moved.txt")
    mod.cmd_merge(mod.load("001-a"), asked=True)
    ((_, _, _, head),) = mod.H.merges()
    assert "moved.txt" in git(project.path, "ls-tree", "--name-only", head).split()


def test_a_commit_the_approver_never_read_does_not_wait_for_a_merge(make, project):
    mod = make(auto=False)
    commit(project.job("001-a")["worktree"], "late.txt")
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human"


def test_a_person_can_merge_an_escalated_job_the_approver_had_read(make, project):
    mod = make(auto=False, stage="needs-human")
    with pytest.raises(mod.Refused, match="only when they ask"):
        mod.cmd_merge(mod.load("001-a"))
    mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "merged"
    assert any(c[0] == "label_issue" and c[2].get("remove") == "factory:needs-human" for c in mod.H.calls)


def test_an_escalation_nobody_read_a_commit_for_cannot_be_merged(make, project):
    mod = make(auto=False, stage="needs-human")
    mod.escalate(project.job("001-a"), "The gate failed in round 3")
    with pytest.raises(mod.Refused, match="names no commit"):
        mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "needs-human"


def test_feedback_and_rejection_work_while_a_job_waits_for_its_merge(make, project):
    mod = make(auto=False, stage="awaiting-merge")
    decision = project.jobs / "001-a" / "decision.md"
    __import__("os").utime(decision, (1, 1))
    mod.cmd_feedback(mod.load("001-a"), "smaller, please")
    job = project.job("001-a")
    assert job["stage"] == "build" and job["round"] == 2 and job["round_limit"] == 4
    assert not [c for c in mod.H.calls if c[0] == "label_issue"]  # it never had a needs-human label to take off
    job["stage"] = "awaiting-merge"
    (project.jobs / "001-a" / "job.json").write_text(json.dumps(job))
    mod.cmd_reject(mod.load("001-a"), "not now")
    assert project.job("001-a")["stage"] == "rejected"
    assert [c[2] for c in mod.H.calls if c[0] == "label_issue"] == [{"remove": "factory"}]
    assert [c for c in mod.H.calls if c[0] == "pr_close"]


def test_without_a_code_host_the_person_merges_too(make, project):
    n = tracker.MarkdownTracker(project.path).create_issue("Work", "b", ["factory"])
    mod = make(auto=False, hosted=False)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "awaiting-merge"
    issue = tracker.MarkdownTracker(project.path).fetch_issue(n)
    assert "/factory merge 1" in issue["comments"][-1]["body"] and "Merging it here" not in issue["comments"][-1]["body"]
    mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "merged" and (project.path / "work.txt").exists()


def test_init_records_the_answer_either_way():
    for answer in (True, False):
        assert init_config.config_from_answers({"merge_auto": answer})["merge"] == {"auto": answer}
    assert "merge" not in init_config.config_from_answers({})


@pytest.mark.parametrize("merge, message", [
    ({"auto": "yes"}, "merge.auto"), ({"checks_minutes": 0}, "checks_minutes"), ({"held_paths": "db/"}, "held_paths must be a list"),
    ({"held_paths": [""]}, "held_paths must be a list"), ({"auto": True, "held_path": ["db/"]}, "merge.held_path is not a setting")])
def test_merge_settings_that_cannot_work_are_refused(merge, message):
    (problem,) = common.problems(common.merge_config({"merge": merge}))
    assert message in problem


# ---- what the factory never merges by itself -------------------------------------------------------------


def waits(project, why):
    """The job waits for a person, and job.json says why."""
    job = project.job("001-a")
    return job["stage"] == "awaiting-merge" and why in job["held_because"]


@pytest.mark.parametrize("pattern", ["work.txt", "*.txt", "wor*"])
def test_a_held_path_waits_for_a_person_although_the_approver_said_yes(make, project, pattern):
    mod = make(auto=True, held=["db/", pattern])
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "it changes held paths (work.txt)") and mod.H.merges() == []
    (comment,) = [c for c in mod.H.calls if c[0] == "comment_pr"]
    assert "didn't merge it by itself: it changes held paths (work.txt)" in comment[1][1]
    with pytest.raises(mod.Refused, match="only when they ask"):
        mod.cmd_merge(mod.load("001-a"))
    mod.cmd_merge(mod.load("001-a"), asked=True)
    job = project.job("001-a")
    assert job["stage"] == "merged" and len(mod.H.merges()) == 1 and "held_because" not in job


def test_a_plain_advance_does_not_get_past_a_held_path(make):
    mod = make(auto=True, held=["work.txt"])
    with pytest.raises(mod.Refused, match="held paths"):
        mod.advance(mod.load("001-a"), "merging")


def test_new_moved_and_deleted_files_are_held_and_what_the_base_brought_is_not(make, project):
    mod = make(auto=True, held=["db/migration/", "é.txt"])
    wt = project.job("001-a")["worktree"]
    project.push_to_main("db/migration/V1.sql")
    git(wt, "fetch", "-q", "origin")
    git(wt, "merge", "-q", "--no-edit", "origin/main")
    assert mod.held(mod.load("001-a")) is None
    git(wt, "mv", "db/migration/V1.sql", "V1.sql")
    git(wt, "commit", "-q", "-m", "move")
    assert "db/migration/V1.sql" in mod.held(mod.load("001-a"))
    git(wt, "reset", "-q", "--hard", "HEAD~1")
    commit(wt, "é.txt")
    assert "é.txt" in mod.held(mod.load("001-a"))
    for n in range(2, 7):
        commit(wt, f"db/migration/V{n}.sql")
    assert "and 3 more" in mod.held(mod.load("001-a"))


def test_without_a_code_host_held_paths_wait_too(make, project):
    tracker.MarkdownTracker(project.path).create_issue("Work", "b", ["factory"])
    mod = make(auto=True, hosted=False, held=["work.txt"])
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "held paths") and not (project.path / "work.txt").exists()


CI_RED = [{"name": "CI", "link": "https://ci/9"}]


def test_nothing_merges_by_itself_on_a_red_base(make, project):
    mod = make(auto=True, host=Host(project, red=[CI_RED]))
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "CI on main is red (CI: https://ci/9)") and mod.H.merges() == [] and mod.H.polls == 0
    mod.cmd_merge(mod.load("001-a"), asked=True)  # the person may merge the very fix
    assert project.job("001-a")["stage"] == "merged"


def test_a_base_that_turns_red_during_the_wait_stops_the_merge(make, project):
    mod = make(auto=True, host=Host(project, red=[[], CI_RED]))
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "is red") and mod.H.merges() == [] and mod.H.polls > 0
    assert [s["step"] for s in project.job("001-a")["steps"]][-2:] == ["merging", "awaiting-merge"]


def test_a_base_whose_ci_cannot_be_read_counts_as_red(make, project):
    def lose():
        raise common.Refused("HTTP 403")

    mod = make(auto=True, host=Host(project, red=[lose]))
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "CI on main could not be read: HTTP 403") and mod.H.merges() == []


def test_a_persons_merge_cut_short_goes_on_as_theirs(make, project):
    mod = make(auto=True, held=["work.txt"], host=Host(project, red=[CI_RED]))
    mod.cmd_merge(mod.load("001-a"))
    job = mod.load("001-a")
    job["merge_asked"] = True
    mod.save(mod.advance(job, "merging"))  # they asked, and then the session ended
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged"


def test_a_merge_cut_short_waits_when_the_project_turned_auto_merge_off_meanwhile(make, project):
    mod = make(auto=False, stage="merging")
    job = mod.load("001-a")
    job["merge_asked"] = False
    mod.save(job)
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, "merge.auto is off") and mod.H.merges() == []


def test_the_queue_says_why_an_approved_job_was_not_merged(make, project, capsys):
    mod = make(auto=True, held=["work.txt"])
    mod.cmd_merge(mod.load("001-a"))
    mod.H.list_queue = lambda label: [{"number": 1, "title": "Work"}]
    mod.H.in_flight_prs = lambda: []
    capsys.readouterr()
    mod.cmd_queue()
    assert "not merged by itself: it changes held paths (work.txt)" in capsys.readouterr().out


# ---- what a merge waits for on GitHub --------------------------------------------------------------------

BLOCKED = {"mergeStateStatus": "BLOCKED"}


def check(bucket, name="test"):
    return {"name": name, "bucket": bucket, "link": "https://ci/1"}


def test_a_merge_waits_until_the_required_checks_pass(make, project):
    host = Host(project, {"headRefOid": "0" * 40}, {"mergeStateStatus": "UNKNOWN"}, BLOCKED, BLOCKED, {}, checks=[check("pending")])
    mod = make(auto=True, host=host)
    mod.cmd_merge(mod.load("001-a"))
    quiet = mod.QUIET_SECONDS // mod.POLL_SECONDS
    assert project.job("001-a")["stage"] == "merged" and host.polls == 5 + quiet and mod.clock[0] == (4 + quiet) * mod.POLL_SECONDS


def test_a_required_check_that_has_not_started_is_waited_for(make, project):
    host = Host(project, *[BLOCKED] * 20, {}, checks=[])
    mod = make(auto=True, host=host)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged"


def test_checks_nobody_requires_never_hold_a_persons_merge(make, project):
    host = Host(project, {"mergeStateStatus": "UNSTABLE"}, every=[[check("fail")]])
    mod = make(auto=False, stage="awaiting-merge", host=host)
    mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "merged" and host.polls == 1


def test_the_factorys_own_merge_waits_for_checks_nobody_requires(make, project):
    late = [[], [check("pass", "a"), check("pending", "b")], [check("pass", "a"), check("skipping", "b")]]
    host = Host(project, {"mergeStateStatus": "UNSTABLE"}, every=late)  # the first look comes before GitHub shows any
    mod = make(auto=True, host=host)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged" and mod.clock[0] == 2 * mod.POLL_SECONDS + mod.QUIET_SECONDS


def test_a_red_check_nobody_requires_goes_back_to_the_builder(make, project):
    mod = make(auto=True, host=Host(project, {"mergeStateStatus": "UNSTABLE"}, every=[[check("pending")], [check("fail", "e2e")]]))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "build" and mod.H.merges() == []
    assert "- e2e: https://ci/1" in (project.jobs / "001-a" / "round-1" / "merge-failed.md").read_text()


@pytest.mark.parametrize("bucket, why", [("cancel", "A check was cancelled: test"), ("pending", "still running: test")])
def test_a_check_nobody_requires_that_gives_no_answer_leaves_the_merge_to_a_person(make, project, bucket, why):
    mod = make(auto=True, host=Host(project, every=[[check(bucket)]]))
    mod.cmd_merge(mod.load("001-a"))
    assert waits(project, why) and mod.H.merges() == []
    mod.cmd_merge(mod.load("001-a"), asked=True)
    assert project.job("001-a")["stage"] == "merged"


def test_a_red_required_check_goes_back_to_the_builder(make, project):
    mod = make(auto=True, host=Host(project, BLOCKED, checks=[check("fail", "lint"), check("pending")]))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "build" and mod.H.merges() == []
    text = (project.jobs / "001-a" / "round-1" / "merge-failed.md").read_text()
    assert "- lint: https://ci/1" in text


@pytest.mark.parametrize("answer, checks, why", [
    ({**BLOCKED, "reviewDecision": "REVIEW_REQUIRED"}, [check("pass")], "requires a person's review"),
    (BLOCKED, [check("cancel")], "was cancelled: test"),
    (BLOCKED, [check("pending")], "within 10 minutes (merge.checks_minutes): still running: test"),
    ({"state": "CLOSED"}, [], "closed without merging"),
])
def test_what_only_a_person_can_settle_goes_to_a_person_who_can_still_merge_it(make, project, answer, checks, why):
    mod = make(auto=True, host=Host(project, answer, checks=checks))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human" and mod.H.merges() == []
    decision = (project.jobs / "001-a" / "decision.md").read_text()
    assert why in decision
    mod.H.answers, mod.H.checks = [{}], []
    if answer.get("state") != "CLOSED":  # the review was given, the check run again
        mod.cmd_merge(mod.load("001-a"), asked=True)
        assert project.job("001-a")["stage"] == "merged"


def test_a_cancelled_check_that_runs_again_is_not_taken_as_the_last_word(make, project):
    host = Host(project, BLOCKED, BLOCKED, {}, checks=[check("cancel")])
    mod = make(auto=True, host=host)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged"


def test_a_base_that_moves_while_the_checks_run_is_caught_up_with_and_tested_again(make, project):
    moved = []

    def move():
        if not moved:
            moved.append(project.push_to_main("moved.txt"))
        return {}

    mod = make(auto=True, host=Host(project, move))
    mod.cmd_merge(mod.load("001-a"))
    ((_, _, _, head),) = mod.H.merges()
    assert "moved.txt" in git(project.path, "ls-tree", "--name-only", head).split()
    assert mod.H.polls == 2 * (1 + mod.QUIET_SECONDS // mod.POLL_SECONDS)


def test_a_base_that_moves_every_time_goes_to_a_person(make, project):
    mod = make(auto=True, host=Host(project, {"mergeStateStatus": "BEHIND"}))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human" and mod.H.polls == common.DEFAULTS["sync"]["max_attempts"]


def test_a_pr_a_person_merges_during_the_wait_ends_the_job(make, project):
    mod = make(auto=True)

    def merged():
        mod.H._state = "MERGED"
        return {"state": "MERGED"}

    mod.H.answers = [BLOCKED, merged]
    mod.H.checks = [check("pending")]
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged" and mod.H.merges() == []


def test_a_merge_github_is_slow_to_show_is_not_taken_for_a_failure(make, project, monkeypatch):
    mod = make(auto=True)
    real, answers = mod.pr_state, ["OPEN", "OPEN", "OPEN"]  # before the merge, then twice after it
    monkeypatch.setattr(mod, "pr_state", lambda job: answers.pop(0) if answers else real(job))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged" and answers == []


def test_a_merge_github_only_queued_goes_to_a_person(make, project, monkeypatch):
    mod = make(auto=True)
    monkeypatch.setattr(mod, "pr_state", lambda job: "OPEN")
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human"
    assert "merge queue" in (project.jobs / "001-a" / "decision.md").read_text()


def test_a_lost_connection_during_the_wait_is_tried_again(make, project):
    lost = []

    def lose():
        lost.append(1)
        raise common.Refused("dial tcp: i/o timeout")

    host = Host(project, BLOCKED, lose, lose, {}, checks=[check("pending")])
    mod = make(auto=True, host=host)
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "merged" and len(lost) == 2


def test_a_host_that_stays_out_of_reach_goes_to_a_person(make, project):
    def lose():
        raise common.Refused("dial tcp: i/o timeout")

    mod = make(auto=True, host=Host(project, lose))
    mod.cmd_merge(mod.load("001-a"))
    assert project.job("001-a")["stage"] == "needs-human" and mod.H.merges() == []
    assert "i/o timeout" in (project.jobs / "001-a" / "decision.md").read_text()
    assert mod.OUTAGE_SECONDS <= mod.clock[0] <= mod.OUTAGE_SECONDS + mod.POLL_SECONDS


def test_other_commands_can_read_the_job_during_the_wait(make, project):
    seen = []

    def look():
        res = project.run("factory-job", "sync", "001-a")
        seen.append(res.returncode)
        return {}

    mod = make(auto=True, host=Host(project, look))
    mod.cmd_merge(mod.load("001-a"))
    assert seen and not any(seen) and project.job("001-a")["stage"] == "merged"


def test_a_merge_named_by_its_issue_number_holds_no_other_job(make, project):
    mod = make(auto=True)
    project.make_job("002-b", stage="build", worktree=False)
    assert mod.resolve("1")["id"] == "001-a" and set(mod._locks) == {"001-a"}


def test_required_checks_reads_what_gh_says(project, monkeypatch):
    class R:
        def __init__(self, code, out="", err=""):
            self.returncode, self.stdout, self.stderr = code, out, err

    host = tracker.GitHubHost(project.path)
    for answer, expected in [(R(0, '[{"name":"t","bucket":"pass","link":"l"}]'), [{"name": "t", "bucket": "pass", "link": "l"}]),
                             (R(1, err="no required checks reported on the 'b' branch"), []),
                             (R(1, err="no checks reported on the 'b' branch"), [])]:
        monkeypatch.setattr(tracker, "run", lambda *a, _r=answer, **k: _r)
        assert host.required_checks(5) == expected
    monkeypatch.setattr(tracker, "run", lambda *a, **k: R(1, err="HTTP 502"))
    with pytest.raises(common.Refused, match="502"):
        host.required_checks(5)


def run_of(path, n, conclusion, name="CI"):
    return {"path": path, "run_number": n, "conclusion": conclusion, "status": "completed" if conclusion else "queued",
            "name": name, "html_url": f"https://ci/{n}"}


CI = ".github/workflows/ci.yml"


@pytest.mark.parametrize("runs, red", [
    ([], []),
    ([run_of(CI, 3, "success"), run_of(CI, 2, "failure")], []),
    ([run_of(CI, 2, "success"), run_of(CI, 3, "failure")], ["https://ci/3"]),
    ([run_of(CI, 5, None), run_of(CI, 4, "cancelled"), run_of(CI, 3, "timed_out")], ["https://ci/3"]),  # nothing has said it is fixed
    ([run_of(CI, 5, None), run_of(CI, 4, "success")], []),  # a run still going pauses nothing
    ([run_of(CI, 9, "success"), run_of("dynamic/pages", 3, "failure"), run_of(".github/workflows/gone.yml", 3, "failure")], []),
])
def test_the_base_is_red_when_the_last_finished_run_of_a_workflow_it_has_failed(project, monkeypatch, runs, red):
    project.push_to_main(CI)
    git(project.path, "fetch", "-q", "origin")
    host = tracker.GitHubHost(project.path)
    asked = []
    monkeypatch.setattr(host, "gh_json", lambda *a: asked.append(a) or {"workflow_runs": runs})
    assert [r["link"] for r in host.red_runs("release/1", "origin/main")] == red
    assert "branch=release%2F1&event=push" in asked[0][1]


def test_an_answer_that_is_no_list_of_runs_is_refused(project, monkeypatch):
    host = tracker.GitHubHost(project.path)
    monkeypatch.setattr(host, "gh_json", lambda *a: {"message": "Not Found"})
    with pytest.raises(common.Refused, match="list of runs"):
        host.red_runs("main", "origin/main")
