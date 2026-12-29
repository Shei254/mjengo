"""A failed suite is run again on the same code, then on the base: what that says about whose failure it is (lib/reruns.py)."""


from pathlib import Path

import pytest

import causes
import checks
import common
import reruns
from conftest import git
from runners import Result
from test_state_machine import FakeTracker, commit, merging_job

RED = " FAIL  src/routes/staff.test.tsx > the list > shows staff\n"


def answer(code, output="", **kw):
    return Result(code, output, 60, **kw)


def judged(first, again=None, base=None, changed=()):
    """The verdict, and which of the two extra runs it took."""
    took = []

    def run(name, res):
        def call():
            took.append(name)
            assert res is not None, f"{name} must not run"
            return res
        return call
    return reruns.judge("front end", first, run("again", again), run("base", base), list(changed)), took


# ---- the verdict ---------------------------------------------------------------------------------------------------


def test_a_suite_that_passes_the_second_time_is_intermittent_and_the_base_is_not_run():
    v, took = judged(answer(1, RED), answer(0))
    assert v["verdict"] == "intermittent" and v["tests"] == ["src/routes/staff.test.tsx > the list > shows staff"] and took == ["again"]


def test_a_suite_that_fails_on_the_base_too_was_already_broken():
    v, took = judged(answer(1, RED), answer(1, RED), answer(1, RED))
    assert v["verdict"] == "broken" and took == ["again", "base"]


def test_a_suite_that_passes_on_the_base_is_the_jobs():
    assert judged(answer(1, RED), answer(1, RED), answer(0))[0]["verdict"] == "job"


def test_a_test_that_fails_only_on_the_branch_is_the_jobs_though_the_base_is_red_as_well():
    other = " FAIL  src/routes/rooms.test.tsx > rooms\n"
    assert judged(answer(1, RED + other), answer(1, RED + other), answer(1, other))[0]["verdict"] == "job"


def test_a_failing_test_in_a_file_the_job_changed_is_the_jobs_without_another_run():
    v, took = judged(answer(1, RED), changed=["frontend/src/routes/staff.test.tsx"])
    assert v["verdict"] == "job" and took == [] and "changed" in v["why"]


def test_a_second_run_that_fails_in_a_file_the_job_changed_is_the_jobs():
    v, took = judged(answer(1, "no names\n"), answer(1, RED), changed=["frontend/src/routes/staff.test.tsx"])
    assert v["verdict"] == "job" and took == ["again"]


def test_a_failure_that_names_no_test_says_that_the_changed_files_could_not_be_compared():
    v, _ = judged(answer(1, "Test failed. See above.\n"), answer(0), changed=["a.test.ts"])
    assert v["verdict"] == "intermittent" and v["tests"] == [] and "names no test" in v["why"]


def test_two_runs_out_of_time_are_no_result():
    late = answer(124, "[timed out after 35 min]", timed_out=True)
    v, took = judged(late, late)
    assert v["verdict"] == "timeout" and took == ["again"]
    assert judged(late, answer(0))[0]["verdict"] == "intermittent"


def test_a_rerun_that_never_got_its_turn_gives_no_verdict():
    assert judged(answer(1, RED), answer(75, infra=True))[0] is None
    assert judged(answer(1, RED), answer(1, RED), answer(75, infra=True))[0] is None


def test_a_base_that_could_not_be_set_up_or_ran_out_of_time_leaves_the_failure_with_the_job():
    v = reruns.judge("s", answer(1, RED), lambda: answer(1, RED), lambda: None, [])
    assert v["verdict"] == "job" and "base" in v["why"]
    assert judged(answer(1, RED), answer(1, RED), answer(124, timed_out=True))[0]["verdict"] == "job"


@pytest.mark.parametrize("test, path, hit", [
    ("src/a.test.ts > x", "frontend/src/a.test.ts", True), ("src/a.test.ts > x", "frontend/src/ba.test.ts", False),
    ("e2e/walk.spec.ts > walk", "e2e/walk.spec.ts", True), ("tests/test_x.py::test_y", "tests/test_x.py", True),
    ("StaffIT > adds()", "backend/src/test/java/StaffIT.java", True), ("com.x.StaffIT > adds()", "b/StaffIT.java", True),
    ("StaffIT > adds()", "b/Staff.java", False), ("TestThing", "thing_test.go", False)])
def test_which_file_a_test_is_in(test, path, hit):
    assert bool(reruns.in_changed([test], [path])) is hit


# ---- the full run --------------------------------------------------------------------------------------------------

FAILS_ONCE = 'n=$(cat {n} 2>/dev/null || echo 0); echo $((n+1)) > {n}; [ "$n" -ge {times} ] || {{ echo "FAILED tests/test_z.py::test_z"; exit 1; }}'


def suite(project, command, worktree=None, **more):
    project.config(checks={"full": {"commands": [{"name": "front end", "command": command, "kind": "lint"}], **more}},
                   code_host={"type": "github"}, merge={"auto": True}, worktree=worktree or {})
    (project.path / ".gitignore").write_text(".factory/jobs/\n.factory/worktrees/\ninstalled\n")
    git(project.path, "add", ".gitignore", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    git(project.path, "push", "-q", "origin", "main")


def reviewed(project):
    job = project.make_job("001-a", stage="review", round=1, pr=5, agents={"reviewers": {"code": "haiku"}})
    rd = project.jobs / "001-a" / "round-1"
    rd.mkdir(exist_ok=True)
    commit(job["worktree"])
    (rd / "review-code.md").write_text("VERDICT: PASS\n\n## Findings\nNone.\n")
    return job, rd


@pytest.fixture
def machine(load, project):
    def make():
        mod = load("factory-job", project)
        mod.T = mod.H = FakeTracker()
        mod.H.repo = project.path
        return mod
    return make


def fails(tmp_path, times):
    return FAILS_ONCE.format(n=tmp_path / "count", times=times)


def test_an_intermittent_failure_costs_no_round_and_the_approver_is_told(project, tmp_path, machine):
    suite(project, fails(tmp_path, 1))
    _, rd = reviewed(project)
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    job = project.job("001-a")
    said = (rd / "full-checks.md").read_text()
    assert (job["stage"], job["round"]) == ("approve", 1)
    assert said.startswith("GATE: PASS") and "## Reruns" in said and "intermittent" in said and "tests/test_z.py::test_z" in said


def test_a_kept_failure_is_run_again_too(project, tmp_path, machine):
    suite(project, fails(tmp_path, 1))
    job, _ = reviewed(project)
    assert project.run("factory-full-checks", cwd=job["worktree"]).returncode == 1  # kept as red
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "approve"


def test_a_failure_of_the_job_starts_the_next_round_as_before(project, machine):
    suite(project, "test ! -e work.txt")
    _, rd = reviewed(project)
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    job = project.job("001-a")
    assert (job["stage"], job["round"]) == ("build", 2) and (rd / "full-checks.md").read_text().startswith("GATE: FAIL")
    assert not list((project.path / ".factory" / "worktrees").glob("base-*"))  # the base's worktree is gone again
    assert "base-" not in git(project.path, "worktree", "list")


def test_the_base_is_set_up_as_a_fresh_worktree_before_its_suite_runs(project, machine):
    """Without the project's setup the suite would fail there for want of its packages, and the job's own failure would look like the base's."""
    suite(project, "test -e installed && test ! -e work.txt", worktree={"setup": "touch installed"})
    job, rd = reviewed(project)
    (Path(job["worktree"]) / "installed").write_text("")
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "build" and "passes on the base" in (rd / "full-checks.md").read_text()


def test_a_job_behind_a_broken_base_waits_frees_its_place_and_goes_on_when_the_base_moves(project, machine, capsys):
    suite(project, "test -e fixed.txt")
    _, rd = reviewed(project)
    sm = machine()
    with pytest.raises(SystemExit) as end:
        sm.cmd_full(sm.load("001-a"))
    job = project.job("001-a")
    assert end.value.code == checks.BASE_BROKEN and (job["stage"], job["round"]) == ("review", 1)
    assert job["paused"]["why"] and sm.running([job]) == [] and (rd / "full-checks.md").read_text().startswith("GATE: BROKEN")

    sm.T.list_queue = lambda label: [{"number": 1, "title": "a"}]
    sm.H.in_flight_prs = lambda: []
    capsys.readouterr()
    sm.cmd_queue()
    assert capsys.readouterr().out.startswith("wait\t1\t001-a\treview\t")
    project.push_to_main("fixed.txt")
    sm.cmd_queue()
    assert capsys.readouterr().out.startswith("resume\t1\t001-a\treview\t")
    sm.cmd_full(sm.load("001-a"))
    job = project.job("001-a")
    assert (job["stage"], job["round"]) == ("approve", 1) and not job.get("paused")


def test_a_paused_job_needs_a_free_place_to_go_on(project, machine):
    suite(project, "test -e fixed.txt")
    reviewed(project)
    sm = machine()
    with pytest.raises(SystemExit):
        sm.cmd_full(sm.load("001-a"))
    for k in (2, 3):
        project.make_job(f"00{k}-b", stage="build", round=1, worktree=False)
    with pytest.raises(common.Refused, match="concurrency"):
        sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["paused"]


def test_a_suite_that_runs_out_of_time_twice_keeps_the_round_and_waits_for_a_person(project, machine):
    suite(project, "exit 124")
    _, rd = reviewed(project)
    sm = machine()
    with pytest.raises(SystemExit) as end:
        sm.cmd_full(sm.load("001-a"))
    job = project.job("001-a")
    assert end.value.code == checks.TIMED_OUT and (job["stage"], job["round"]) == ("review", 1)
    assert job["paused"]["kind"] == "timeout" and (rd / "full-checks.md").read_text().startswith("GATE: TIMEOUT")


def test_a_merge_behind_a_broken_base_waits_and_merges_nothing(project, machine):
    suite(project, "test -e fixed.txt")
    merging_job(project)
    sm = machine()
    with pytest.raises(SystemExit) as end:
        sm.cmd_merge(sm.load("001-a"))
    job = project.job("001-a")
    assert end.value.code == checks.BASE_BROKEN and (job["stage"], job["round"]) == ("merging", 1) and job["paused"]
    assert "held_because" not in job  # that is a merge left to a person (merge.held_paths)
    assert not [c for c in sm.T.calls if c[0] == "pr_merge"]


def test_a_changed_protected_file_fails_whatever_the_rerun_says(project, tmp_path, machine):
    suite(project, fails(tmp_path, 1))
    job, rd = reviewed(project)
    commit(job["worktree"], ".factory/config.json", "{}")
    assert project.run("factory-gate", "001-a", "--full").returncode == 1
    assert (rd / "full-checks.md").read_text().startswith("GATE: FAIL")


def test_the_reruns_can_be_turned_off(project, tmp_path, machine):
    suite(project, fails(tmp_path, 1), rerun=False)
    reviewed(project)
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    assert (project.job("001-a")["stage"], project.job("001-a")["round"]) == ("build", 2)
    [e] = causes.read(project.jobs)
    assert (e["suite"], e["verdict"], e["lost_round"]) == ("front end", None, True)


def test_a_rerun_tells_the_suites_own_script_to_run_again(project, tmp_path, machine):
    """A project's script may keep results of its own (RuleTap's does): MJENGO_FRESH says not to answer from them."""
    suite(project, 'test "$MJENGO_FRESH" = 1')
    reviewed(project)
    sm = machine()
    sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "approve"


# ---- paused on purpose ----------------------------------------------------------------------------------------------


def test_the_orchestrator_pauses_a_job_and_lets_it_go_on(project, machine, capsys):
    reviewed(project)
    sm = machine()
    sm.cmd_pause(sm.load("001-a"), " The dev server\n restarts. ")
    job = project.job("001-a")
    assert (job["paused"]["kind"], job["paused"]["why"], job["stage"], job["round"]) == ("asked", "The dev server restarts", "review", 1)
    assert [j["id"] for j in sm.running([job])] == ["001-a"]  # it keeps its place
    sm.T.queue = [{"number": 1, "title": "t"}]
    sm.T.list_queue = lambda label: sm.T.queue
    capsys.readouterr()
    sm.cmd_queue()
    assert "wait\t1\t001-a\treview\tpaused on purpose: The dev server restarts. Once that is over: factory-job unpause 001-a" in capsys.readouterr().out
    sm.cmd_unpause(sm.load("001-a"))
    assert not project.job("001-a").get("paused")


def test_a_job_that_goes_on_is_no_longer_paused_on_purpose(project, machine):
    suite(project, "true")
    reviewed(project)
    sm = machine()
    sm.cmd_pause(sm.load("001-a"), "x")
    sm.cmd_full(sm.load("001-a"))
    assert project.job("001-a")["stage"] == "approve" and not project.job("001-a").get("paused")
    sm.cmd_pause(sm.load("001-a"), "y")
    (project.jobs / "001-a" / "decision.md").write_text("ESCALATE\n\n## Why\nx\n")
    sm.save(sm.advance(sm.load("001-a"), "needs-human"))
    assert not project.job("001-a").get("paused")


@pytest.mark.parametrize("stage, paused, why, said", [
    ("review", None, "  ", "say why"), ("review", None, "x" * 301, "300 characters"), ("needs-human", None, "x", "is needs-human"), ("queued", None, "x", "is queued"),
    ("review", {"kind": "timeout", "why": "e2e ran out of time twice", "mode": "full"}, "x", "paused already: e2e ran out")])
def test_what_can_not_be_paused_says_so(project, machine, stage, paused, why, said):
    project.make_job("001-a", stage=stage, worktree=False, round=1, paused=paused)
    sm = machine()
    with pytest.raises(common.Refused, match=said):
        sm.cmd_pause(sm.load("001-a"), why)


def test_only_a_pause_on_purpose_is_lifted_by_unpause(project, machine):
    project.make_job("001-a", stage="review", worktree=False, round=1, paused={"kind": "timeout", "why": "w", "mode": "full"})
    sm = machine()
    with pytest.raises(common.Refused, match="run `factory-job full 001-a` again"):
        sm.cmd_unpause(sm.load("001-a"))
