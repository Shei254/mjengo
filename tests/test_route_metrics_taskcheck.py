import json

import pytest

from conftest import git


def test_route_maps_risk_and_surfaces_to_reviewers(project):
    intake = {"decision": "ACCEPT", "risk": "high", "surfaces": ["ui", "security"]}
    project.config(screens={"command": "shots"})  # without one the ui reviewer is not routed (test_screens.py)
    project.make_job("001-a", stage="intake", worktree=False, intake=intake)
    d = project.jobs / "001-a"
    (d / "intake.md").write_text("DECISION: ACCEPT\nRISK: high\nSURFACES: ui, security\n\nbody\n")
    res = project.run("factory-route", "001-a")
    assert res.returncode == 0, res.stderr
    agents = project.job("001-a")["agents"]["reviewers"]
    assert agents == {"code": "sonnet", "ux": "sonnet", "ui": "sonnet", "security": "opus"}


def test_route_uses_the_projects_routing_table(project):
    project.config(routing={"low": {"code": "haiku"}}, surface_reviewers={})
    project.make_job("001-a", stage="intake", worktree=False)
    (project.jobs / "001-a" / "intake.md").write_text("DECISION: ACCEPT\nRISK: low\nSURFACES: none\n\nbody\n")
    assert project.run("factory-route", "001-a").returncode == 0
    assert project.job("001-a")["agents"]["reviewers"] == {"code": "haiku"}


@pytest.mark.parametrize("workers, split", [({"sources": ["claude", "opencode"]}, "opus"), ({"sources": ["claude"]}, None),
                                            ({"sources": ["claude", "opencode"], "split_model": "sonnet"}, "sonnet")])
def test_route_names_the_model_that_splits_the_job_when_workers_are_on(project, workers, split):
    project.config(workers=workers)
    project.make_job("001-a", stage="intake", worktree=False)
    (project.jobs / "001-a" / "intake.md").write_text("DECISION: ACCEPT\nRISK: low\nSURFACES: none\n\nbody\n")
    res = project.run("factory-route", "001-a")
    assert res.returncode == 0, res.stderr
    assert project.job("001-a")["agents"].get("split") == split
    assert (f"split {split}" in res.stdout) == bool(split)


def test_route_refuses_an_unknown_risk(project):
    project.config(routing={"low": {"code": "haiku"}})
    project.make_job("001-a", stage="intake", worktree=False)
    (project.jobs / "001-a" / "intake.md").write_text("DECISION: ACCEPT\nRISK: extreme\nSURFACES: none\n\nbody\n")
    res = project.run("factory-route", "001-a")
    assert res.returncode != 0 and "routing" in res.stderr


def test_metrics_compare_flags_only_worse_by_more_than_ten_percent(load, project):
    mod = load("factory-metrics", project)
    before = [{"rounds": 1, "cost_usd": 1.0, "minutes": 10, "findings": 1.0}]
    after = [{"rounds": 2, "cost_usd": 1.05, "minutes": 10, "findings": 0.5}]
    assert mod.compare(before, after) == {"rounds": (1.0, 2.0)}
    assert mod.compare(before, before) == {}


def test_metrics_record_writes_a_row_per_job(project):
    project.make_job("001-a", stage="merged", worktree=False, round=2, cost_usd=1.5,
                     ended="2026-01-01T00:30:00Z")
    res = project.run("factory-metrics", "record", "001-a")
    assert res.returncode == 0, res.stderr
    row = json.loads(res.stdout.strip().splitlines()[-1])
    assert row["rounds"] == 2 and row["minutes"] == 30 and row["cost_usd"] == 1.5
    assert project.run("factory-metrics", "record", "001-a").returncode == 0
    assert len((project.jobs / "metrics.jsonl").read_text().splitlines()) == 1


@pytest.fixture
def branch(project):
    project.config(protected_paths=["locked.txt"])
    (project.path / "locked.txt").write_text("a\n")
    (project.path / "tests").mkdir()
    (project.path / "tests" / "foo_test.py").write_text("def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
    git(project.path, "add", ".")
    git(project.path, "commit", "-q", "-m", "base files")
    git(project.path, "push", "-q", "origin", "main")
    job = project.make_job("001-a")
    return job["worktree"]


def test_task_check_finds_weakened_tests_markers_and_protected_changes(load, project, branch):
    from pathlib import Path
    mod = load("factory-task-check", project)
    wt = Path(branch)
    assert mod.check(str(wt), "main") == ([], [])
    (wt / "tests" / "foo_test.py").write_text("import pytest\n@pytest.mark.skip\ndef test_a():\n    assert 1 == 1\n")
    (wt / "locked.txt").write_text("changed\n")
    git(wt, "commit", "-q", "-am", "weaken")
    problems, _ = mod.check(str(wt), "main")
    text = "\n".join(problems)
    assert "protected path changed: locked.txt" in text
    assert "test loses 1 assertion(s): tests/foo_test.py" in text
    assert "adds pytest skip in tests/foo_test.py" in text
