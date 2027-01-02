"""The retro add-on (docs/retro.md), and that every add-on is off, and changes nothing, unless the settings turn it on."""

import json
import os

import pytest

import common
import retro as R
import taskqueue as Q
from common import Refused
from conftest import PLUGIN, STATES, git, spec_with
from test_task_cli import BANNED

# ---- the retro: which inputs it reads ----------------------------------------------------------------------------

@pytest.fixture
def rp(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(workers={"sources": ["claude", "opencode"]}, retro={"enabled": True})
    return project


def write_job_files(project, job):
    d = project.jobs / job
    (d / "round-1").mkdir(parents=True, exist_ok=True)
    (d / "round-2").mkdir(exist_ok=True)
    for name, text in (("round-1/checks.md", "GATE: FAIL\n"), ("round-1/checks.log", "boom\n"),
                       ("round-1/review-code.md", "VERDICT: CHANGES\n- fix\n"),
                       ("round-1/review-ux.md", "VERDICT: PASS\n"), ("round-2/checks.md", "GATE: PASS\n"),
                       ("round-2/full-checks.md", "PASS\n"), ("round-2/review-code.md", "VERDICT: PASS\n"),
                       ("build.md", "STATUS: READY\n"), ("decision.md", "APPROVE\n"), ("feedback-1.md", "more\n"),
                       ("notes.md", "not an input\n")):
        (d / name).write_text(text)


def test_the_retro_reads_the_jobs_files_its_tasks_ledger_and_numbers_only(rp, tmp_path):
    rp.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    rp.make_job("002-b", stage="build", spec=spec_with("src/b.py"))
    write_job_files(rp, "001-a")
    write_job_files(rp, "002-b")
    cfg = common.load_config(rp.path)
    brief = "do it\n\n## States\nNone: a brief of the tests.\n"
    mine = Q.add(rp.path, cfg, "001-a", "mine", "my task", brief, ["src/a.py"])
    other = Q.add(rp.path, cfg, "002-b", "other", "other task", brief, ["src/b.py"])
    c = Q.claim(rp.path, cfg, "w1")
    Q.finish(c["id"], c["token"], "done", "report\n")
    Q.merged(c["id"])
    rp.make_job("001-a", stage="merged", worktree=False)  # the job has merged since
    got = R.inputs(rp.path, "001-a")
    paths = {f["path"].split("/001-a/")[1]: f["first_line"] for f in got["files"]}
    assert set(paths) == {"job.json", "round-1/checks.md", "round-1/checks.log", "round-1/review-code.md",
                          "round-2/checks.md", "round-2/full-checks.md", "build.md", "decision.md", "feedback-1.md"}
    assert paths["round-1/review-code.md"] == "VERDICT: CHANGES"  # a review that passed is not an input
    assert [t["id"] for t in got["tasks"]] == [mine] and other not in json.dumps(got["tasks"])
    assert {r["task"] for r in got["ledger"]} == {mine} and got["ledger"]
    assert got["metrics"] is None and got["changes"] == []


def test_the_retro_inputs_on_the_command_line_and_a_missing_job(rp):
    rp.make_job("001-a", stage="merged", worktree=False)
    r = rp.run("factory-retro", "inputs", "001-a")
    assert r.returncode == 0 and json.loads(r.stdout)["job"] == "001-a"
    r = rp.run("factory-retro", "inputs", "009-none")
    assert r.returncode == 1 and "no job" in r.stderr


def test_task_numbers_join_the_metrics_row_only_when_tasks_were_built(rp):
    rp.make_job("001-a", stage="build", worktree=False)
    rp.make_job("002-b", stage="merged", worktree=False, round=1, ended="2026-01-01T00:30:00Z")
    cfg = common.load_config(rp.path)
    Q.add(rp.path, cfg, "001-a", "x", "x", STATES, ["src/x.py"])
    Q.add(rp.path, cfg, "001-a", "y", "y", STATES, ["src/y.py"])
    c = Q.claim(rp.path, cfg, "w1")
    Q.finish(c["id"], c["token"], "done", "r\n")
    Q.merged(c["id"])
    rp.make_job("001-a", stage="merged", worktree=False, round=1, ended="2026-01-01T00:30:00Z")
    row = json.loads(rp.run("factory-metrics", "record", "001-a").stdout.strip().splitlines()[-1])
    assert row["tasks"] == 2 and row["rework_rate"] == 0.0
    row = json.loads(rp.run("factory-metrics", "record", "002-b").stdout.strip().splitlines()[-1])
    assert "tasks" not in row


# ---- the retro: what it may change -------------------------------------------------------------------------------

CFG = common.merge_config({"protected_paths": [".factory/config.json", "ci/**"]})


@pytest.mark.parametrize("path", [".factory/workers/playbook.md", ".factory/workers/brief-template.md",
                                  ".factory/workers/ranking.json", ".factory/retro/changes.json"])
def test_the_retro_may_change_the_worker_texts_and_its_log(path):
    assert R.refused(CFG, [path], "", "") == []


@pytest.mark.parametrize("path", ["src/app.py", "tests/test_app.py", ".factory/config.json", "ci/build.yml", "agents/retro.md",
                                  "bin/factory-gate", "skills/factory/SKILL.md", "../x", "/etc/passwd", ".git/config",
                                  ".factory/jobs/001-a/job.json", ".factory/workers/../config.json", "README.md"])
def test_the_retro_may_not_change_code_tests_config_or_its_own_guardrails(path):
    assert [p for p, _ in R.refused(CFG, [path])] == [path]


def test_a_ranking_that_asks_for_more_is_a_draft():
    old = json.dumps({"models": [{"model": "a", "max_slots": 2}, {"model": "b", "max_slots": 1, "disabled": True, "easy_only": True}]})
    path = ".factory/workers/ranking.json"

    def why(new):
        return [w for _, w in R.refused(CFG, [path], old, json.dumps(new))]

    assert why({"models": [{"model": "b", "max_slots": 1, "disabled": True, "easy_only": True},
                           {"model": "a", "max_slots": 1}]}) == []  # reordered, fewer slots
    assert "more slots" in why({"models": [{"model": "a", "max_slots": 3}]})[0]
    assert "adds the model c" in why({"models": [{"model": "c"}]})[0]
    assert "enables b" in why({"models": [{"model": "b", "max_slots": 1, "easy_only": True}]})[0]
    assert "easy-only" in why({"models": [{"model": "b", "max_slots": 1, "disabled": True}]})[0]
    assert R.refused(CFG, [path], old, "not json")


def test_guard_judges_the_worktrees_real_changes(rp):
    base = rp.path
    (base / ".factory" / "workers").mkdir(parents=True)
    (base / ".factory" / "workers" / "playbook.md").write_text("rule\n")
    git(base, "add", "-A")
    git(base, "commit", "-q", "-m", "workers")
    git(base, "push", "-q", "origin", "main")
    git(base, "checkout", "-q", "-b", "factory/retro-001-a")
    (base / ".factory" / "workers" / "playbook.md").write_text("sharper rule\n")
    (base / ".factory" / "retro").mkdir()
    (base / ".factory" / "retro" / "changes.json").write_text("{}")
    git(base, "add", "-A")
    git(base, "commit", "-q", "-m", "retro")
    r = rp.run("factory-retro", "guard", "--base", "origin/main")
    got = json.loads(r.stdout)
    assert r.returncode == 0 and got["refused"] == [] and ".factory/workers/playbook.md" in got["changed"]
    (base / "src.py").write_text("x = 1\n")  # an untracked file of the project's code
    r = rp.run("factory-retro", "guard", "--base", "origin/main")
    assert r.returncode == 1 and json.loads(r.stdout)["refused"][0]["path"] == "src.py"


# ---- the retro: the revert rule ----------------------------------------------------------------------------------

def rows(project, *numbers):
    """Merged jobs with the given (rounds, findings) in order."""
    out = []
    for i, (rounds, findings) in enumerate(numbers, 1):
        out.append({"job": f"{i:03d}-j", "issue": i, "stage": "merged", "ended": f"2026-01-{i:02d}T00:00:00Z",
                    "rounds": rounds, "cost_usd": 1.0, "minutes": 10, "findings": findings})
    project.jobs.mkdir(parents=True, exist_ok=True)
    (project.jobs / "metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out))


PLAYBOOK = ".factory/workers/playbook.md"


def at(day, hour=12):
    return f"2026-01-{day:02d}T{hour:02d}:00:00+00:00"  # the metrics rows of rows() end at midnight of their day


def land(project, text="sharper\n", push=True, day=3, monkeypatch=None):
    """A commit that changes the playbook, dated just after job `day`: on main and pushed (it reached the base), or only on a side
    branch."""
    p = project.path
    side = None if push else "retro-side"
    if side:
        git(p, "checkout", "-q", "-b", side)
    (p / PLAYBOOK).parent.mkdir(parents=True, exist_ok=True)
    (p / PLAYBOOK).write_text(text)
    git(p, "add", PLAYBOOK)
    os.environ["GIT_COMMITTER_DATE"] = os.environ["GIT_AUTHOR_DATE"] = at(day)
    try:
        git(p, "commit", "-q", "-m", "retro change")
    finally:
        del os.environ["GIT_COMMITTER_DATE"], os.environ["GIT_AUTHOR_DATE"]
    sha = git(p, "rev-parse", "HEAD")
    if push:
        git(p, "push", "-q", "origin", "main")
    else:
        git(p, "checkout", "-q", "main")
    return sha


def merge_side(project, day):
    os.environ["GIT_COMMITTER_DATE"] = os.environ["GIT_AUTHOR_DATE"] = at(day)
    try:
        git(project.path, "merge", "-q", "--no-ff", "retro-side", "-m", "merge the retro PR")
    finally:
        del os.environ["GIT_COMMITTER_DATE"], os.environ["GIT_AUTHOR_DATE"]
    git(project.path, "push", "-q", "origin", "main")


def log_change(project, topic="a", job="003-j", sha=None, **kw):
    return R.add_change(project.path, topic, job, [PLAYBOOK], "x", "rounds", "2026-01-02", commit=sha, **kw)


def test_a_change_waits_until_it_is_in_the_base_and_enough_jobs_merged_after_it_landed(rp):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    log_change(rp, sha=land(rp, push=False))  # its PR is still open
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "waiting" and "not in the base" in j["why"]


def test_jobs_that_ran_before_the_change_reached_the_base_are_not_held_against_it(rp):
    sha = land(rp, push=False, day=3)  # logged after 003-j; its PR is merged only after job 006-j
    log_change(rp, job="003-j", sha=sha)
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    assert R.judge(rp.path, 3)[0]["verdict"] == "waiting"
    merge_side(rp, day=6)  # the merge commit, not the retro's own commit, is when it landed
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "waiting" and "0 of 3" in j["why"]
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "kept"  # (3, 3, 3) against (3, 3, 3), not (1, 1, 1) against (3, 3, 3)


def test_the_verdict_is_the_same_from_every_fresh_worktree_and_nothing_is_written(rp, tmp_path):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    log_change(rp, sha=land(rp, day=3))
    log = rp.path / ".factory" / "retro" / "changes.json"
    git(rp.path, "add", ".factory/retro/changes.json")  # the log reached the base with the change's PR
    git(rp.path, "commit", "-q", "-m", "log")
    git(rp.path, "push", "-q", "origin", "main")
    before = log.read_text()
    seen = []
    for k, rs in enumerate(([(1, 1.0)] * 3 + [(1, 1.0)], [(1, 1.0)] * 3 + [(3, 1.0)] * 2, [(1, 1.0)] * 3 + [(3, 1.0)] * 3)):
        rows(rp, *rs)
        wt = tmp_path / f"wt{k}"
        git(rp.path, "worktree", "add", "-q", "--detach", str(wt), "origin/main")  # a retro's fresh worktree, then discarded
        [j] = R.judge(rp.path, 3, wt)
        seen.append((j["verdict"], j.get("why")))
        git(rp.path, "worktree", "remove", "--force", str(wt))
    assert seen == [("waiting", "1 of 3 jobs since it landed"), ("waiting", "2 of 3 jobs since it landed"), ("undo", None)]
    assert log.read_text() == before


def test_a_squash_merged_change_counts_as_landed(rp):
    sha = land(rp, push=False)
    git(rp.path, "checkout", "-q", "main")
    git(rp.path, "merge", "-q", "--squash", "retro-side")
    os.environ["GIT_COMMITTER_DATE"] = os.environ["GIT_AUTHOR_DATE"] = at(4)
    try:
        git(rp.path, "commit", "-q", "-m", "squashed")
    finally:
        del os.environ["GIT_COMMITTER_DATE"], os.environ["GIT_AUTHOR_DATE"]
    git(rp.path, "push", "-q", "origin", "main")
    assert R.git_ok(rp.path, "merge-base", "--is-ancestor", sha, "origin/main").returncode != 0
    log_change(rp, sha=sha)
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (1, 1.0))
    assert R.judge(rp.path, 3)[0]["why"] == "0 of 3 jobs since it landed"


def test_a_change_with_no_commit_or_one_nobody_has_is_not_judged(rp):
    log_change(rp, topic="a")
    log_change(rp, topic="b", sha="0" * 40)
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    assert [j["verdict"] for j in R.judge(rp.path, 3)] == ["waiting", "waiting"]


def test_a_change_whose_pr_was_closed_is_dropped_and_its_topic_stays_open(rp):
    log_change(rp, sha=land(rp, push=False))
    R.mark(rp.path, "c1", "dropped")
    assert R.judge(rp.path, 3) == []
    log_change(rp, topic="a")  # not banned: it never ran


def test_a_change_that_did_not_make_numbers_worse_is_kept(rp):
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0))
    log_change(rp, sha=land(rp))
    assert R.judge(rp.path, 3)[0]["why"] == "0 of 3 jobs since it landed"
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0), (1, 0.5), (2, 1.0), (2, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "kept" and j["worse"] == {}
    R.mark(rp.path, "c1", "kept")
    assert R.judge(rp.path, 3) == []  # no longer watched
    with pytest.raises(Refused, match="already kept"):
        R.mark(rp.path, "c1", "undone")


def test_a_change_the_numbers_got_worse_after_is_undone_and_never_proposed_again(rp):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    sha = land(rp, "shorter\n")
    log_change(rp, topic="shorter-brief", sha=sha)
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (2, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "undo" and j["worse"] == {"rounds": (1.0, 2.67)} and j["commit"] == sha
    R.mark(rp.path, "c1", "undone", {"rounds": [1.0, 2.67]})
    with pytest.raises(Refused, match="never propose it again"):
        R.add_change(rp.path, "shorter-brief", "006-j", [PLAYBOOK], "x", "rounds", "2026-01-09")
    R.add_change(rp.path, "another-topic", "006-j", [PLAYBOOK], "x", "rounds", "2026-01-09")
    assert [c["status"] for c in R.load_changes(rp.path)] == ["undone", "watching"]


def test_worse_means_more_than_ten_percent_on_a_listed_metric(rp):
    rows(rp, (10, 1.0), (10, 1.0))
    log_change(rp, job="002-j", sha=land(rp, day=2))
    rows(rp, (10, 1.0), (10, 1.0), (11, 1.0), (11, 1.0), (11, 1.0))  # exactly 10% more is not worse
    assert R.judge(rp.path, 3)[0]["verdict"] == "kept"
    rows(rp, (10, 1.0), (10, 1.0), (11, 1.0), (11, 1.0), (12, 1.0))
    assert R.judge(rp.path, 3)[0]["verdict"] == "undo"


def test_the_log_is_kept_in_the_worktree_the_retro_works_in_not_the_main_checkout(rp, tmp_path):
    wt = tmp_path / "retro-wt"
    git(rp.path, "worktree", "add", "-q", "-b", "factory/retro-001-j", str(wt), "origin/main")
    r = rp.run("factory-retro", "add", "--topic", "t", "--job", "001-j", "--file", PLAYBOOK, "--cause", "c",
               "--metric", "rounds", "--commit", "abc", cwd=wt)
    assert r.returncode == 0, r.stderr
    assert (wt / ".factory" / "retro" / "changes.json").is_file()  # in the branch, to be committed with the change
    assert not (rp.path / ".factory" / "retro").exists()  # the main checkout stays clean
    git(wt, "add", ".factory/retro/changes.json")
    assert ".factory/retro/changes.json" in git(wt, "diff", "--cached", "--name-only")
    assert rp.run("factory-retro", "list", cwd=wt).stdout.count("\n") == 1
    assert rp.run("factory-retro", "list").stdout == ""  # the main checkout has no log of its own


def test_the_log_refuses_bad_entries(rp):
    for kw in ({"topic": "Bad Topic"}, {"metric": "luck"}, {"files": []}):
        args = {"topic": "ok", "job": "001-j", "files": ["f"], "cause": "c", "metric": "rounds", "date": "2026-01-01", **kw}
        with pytest.raises(Refused):
            R.add_change(rp.path, **args)
    R.add_change(rp.path, "ok", "001-j", ["f"], "c", "rounds", "2026-01-01")
    with pytest.raises(Refused, match="already being watched"):
        R.add_change(rp.path, "ok", "001-j", ["f"], "c", "rounds", "2026-01-01")


def test_the_retro_log_on_the_command_line(rp):
    r = rp.run("factory-retro", "add", "--topic", "t", "--job", "003-j", "--file", ".factory/workers/playbook.md",
               "--cause", "two tasks lacked the test command", "--metric", "rounds", "--commit", "abc")
    assert r.returncode == 0, r.stderr
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0), (2, 1.0))
    assert json.loads(rp.run("factory-retro", "judge").stdout)["verdict"] == "waiting"
    r = rp.run("factory-retro", "mark", "c1", "undone", "--numbers", "{\"rounds\": [1, 2]}")
    assert json.loads(r.stdout)["status"] == "undone"
    assert rp.run("factory-retro", "add", "--topic", "t", "--job", "001-j", "--file", "f", "--cause", "c",
                  "--metric", "rounds").returncode == 1
    assert (rp.path / ".factory" / "retro" / "changes.json").is_file()


# ---- everything off: nothing changes -----------------------------------------------------------------------------

def test_the_defaults_turn_all_of_it_off():
    cfg = common.merge_config({})
    assert cfg["workers"]["sources"] == ["claude"] and cfg["retro"]["enabled"] is False
    assert not Q.enabled(cfg) and not R.enabled(cfg)


def test_with_everything_off_the_commands_refuse_and_write_nothing(project, tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("MJENGO_STATE", str(state))
    project.config()
    project.make_job("001-a", stage="merged", worktree=False)
    before = sorted(p.name for p in (project.path / ".factory").rglob("*"))
    for args in (("factory-retro", "inputs", "001-a"), ("factory-retro", "judge"), ("factory-retro", "list"),
                 ("factory-retro", "guard"), ("factory-task", "fallback", "--job", "001-a")):
        r = project.run(*args)
        assert r.returncode == 1 and ("off" in r.stderr), (args, r.stderr)
    assert sorted(p.name for p in (project.path / ".factory").rglob("*")) == before
    assert not state.exists()
    assert not (project.path / ".factory" / "retro").exists()


def test_with_everything_off_a_metrics_row_is_what_it_was(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config()
    project.make_job("001-a", stage="merged", worktree=False, round=2, cost_usd=1.5, ended="2026-01-01T00:30:00Z")
    row = json.loads(project.run("factory-metrics", "record", "001-a").stdout.strip().splitlines()[-1])
    assert set(row) == {"job", "issue", "stage", "ended", "rounds", "cost_usd", "minutes", "findings"}


def test_init_neither_asks_about_the_experimental_add_ons_nor_turns_them_on(project):
    import detect
    import init_config
    proposal = detect.detect(project.path)["proposal"]
    assert not {"workers", "retro"} & set(proposal)
    assert not {"workers", "retro"} & set(init_config.config_from_answers({**proposal, "workers": ["opencode"], "retro": True}))


def test_the_skill_runs_a_retro_only_when_the_settings_say_so():
    skill = (PLUGIN / "skills" / "factory" / "SKILL.md").read_text()
    assert "With `retro.enabled` true" in skill and "With the setting off,\nno retro runs" in skill and "factory-retro due" in skill


# ---- the files say nothing about a project, a person, a tool or a machine ----------------------------------------

FILES = ["lib/retro.py", "bin/factory-retro", "agents/retro.md", "docs/retro.md", "docs/workers.md",
         "docs/adr/0019-retro-edits-only-its-own-texts.md"]


@pytest.mark.parametrize("name", FILES)
def test_the_retros_files_name_no_project_person_tool_or_machine(name):
    text = (PLUGIN / name).read_text()
    banned = BANNED
    assert not banned.search(text), banned.search(text).group(0)
