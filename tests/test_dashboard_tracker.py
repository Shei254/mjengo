import pytest

import common


def test_stage_times_split_the_job_by_the_files_each_stage_wrote(load, project, tmp_path):
    mod = load("factory-dashboard", project)
    d = tmp_path / "job"
    (d / "round-1").mkdir(parents=True)
    t0 = 1_700_000_000
    marks = {"intake.md": 60, "spec.md": 180, "round-1/checks.md": 480, "round-1/review-code.md": 600,
             "decision.md": 660}
    for name, offset in marks.items():
        p = d / name
        p.write_text("x")
        import os
        os.utime(p, (t0 + offset, t0 + offset))
    job = {"started": mod.iso(t0), "ended": mod.iso(t0 + 700), "stage": "merged"}
    assert mod.stage_times(d, job) == {"intake": 60, "spec": 120, "build": 300, "review": 120, "approve": 60, "merge": 40}


def test_collect_jobs_lists_each_job_and_skips_unreadable_ones(load, project):
    mod = load("factory-dashboard", project)
    project.make_job("001-a", stage="build", worktree=False, waiting_for=None)
    project.make_job("002-b", stage="queued", worktree=False, waiting_for="001-a")
    (project.jobs / "003-bad").mkdir()
    (project.jobs / "003-bad" / "job.json").write_text("{nope")
    jobs = mod.collect_jobs(project.jobs)
    assert [j["id"] for j in jobs] == ["001-a", "002-b"]
    assert jobs[1]["waiting_for"] == "001-a" and jobs[1]["stage"] == "queued"


def test_one_failing_section_does_not_blank_the_page(load, project, monkeypatch):
    mod = load("factory-dashboard", project)
    mod._cache.clear()
    monkeypatch.setitem(mod.SECTIONS, "broken", lambda: 1 / 0)
    state = mod.state()
    assert state["broken"] == {"error": "ZeroDivisionError"}
    assert "jobs" in state


def test_tracker_seam_refuses_unknown_types_and_builds_github_lazily(project):
    import tracker
    with pytest.raises(common.ConfigError, match="must be"):
        tracker.get_tracker({"tracker": {"type": "jira"}}, project.path)
    lazy = tracker.Lazy(tracker.get_tracker, {"tracker": {"type": "github"}}, project.path)
    assert lazy._real is None  # building it needs nothing until a method is used


def test_closes_finds_every_issue_a_pr_body_closes():
    import tracker
    assert tracker.closes("Summary\n\nCloses #7, closes #8\nFixes: #9") == {7, 8, 9}
    assert tracker.closes(None) == set()
