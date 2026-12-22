"""M1b: waiting is judged by the files a building job has really changed, and a queued job plans while it waits."""

from pathlib import Path

import pytest

from conftest import git, spec_with
from test_state_machine import FakeTracker


@pytest.fixture
def jm(load, project):
    project.config(queue={"ignore_files": ["CHANGELOG.md"]})
    mod = load("factory-job", project)
    mod.T = FakeTracker()
    return mod


def edit_in(job, name, text="y\n", commit=False):
    p = Path(job["worktree"]) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    if commit:
        git(job["worktree"], "add", name)
        git(job["worktree"], "commit", "-q", "-m", name)


def test_changed_files_cover_committed_uncommitted_and_new_files(jm, project):
    other = project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    assert jm.changed_files(other) == set()
    edit_in(other, "README.md", "changed\n")            # uncommitted edit of a tracked file
    edit_in(other, "src/new.py", commit=True)            # committed new file
    edit_in(other, "untracked.txt")                      # not added at all
    edit_in(other, "CHANGELOG.md")                       # ignored by queue.ignore_files
    assert jm.changed_files(other) == {"README.md", "src/new.py", "untracked.txt"}


def test_changes_are_measured_from_the_merge_base_not_from_the_base_tip(jm, project):
    other = project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    edit_in(other, "mine.txt", commit=True)
    project.push_to_main("someone-else.txt")             # the base moves on; that is not this job's change
    git(project.path, "fetch", "-q", "origin", "main")
    assert jm.changed_files(other) == {"mine.txt"}


def test_a_job_without_a_worktree_has_changed_nothing(jm, project):
    other = project.make_job("001-a", stage="build", worktree=False)
    assert jm.changed_files(other) == set()


def test_a_building_job_holds_a_file_its_spec_never_named(jm, project):
    other = project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    mine = project.make_job("002-b", stage="spec", spec=spec_with("src/stray.py"))
    assert jm.file_conflict(mine) is None
    edit_in(other, "src/stray.py")
    assert jm.file_conflict(mine) == ("001-a", "src/stray.py")
    with pytest.raises(jm.common.Refused, match="go to queued"):
        jm.advance(mine, "build")


def test_files_of_jobs_that_are_not_building_are_not_held(jm, project):
    other = project.make_job("001-a", stage="needs-human", spec=spec_with("src/a.py"))
    mine = project.make_job("002-b", stage="spec", spec=spec_with("src/stray.py"))
    edit_in(other, "src/stray.py")
    assert jm.file_conflict(mine) is None


def queue_rows(jm, capsys):
    jm.T.list_queue = lambda label: [{"number": 2, "title": "b"}]
    jm.cmd_queue()
    rows = [line.split("\t") for line in capsys.readouterr().out.strip().splitlines()]
    return [r for r in rows if r[2] == "002-b"]


def test_a_queued_job_without_workers_writes_its_plan_then_waits(jm, project, capsys):
    other = project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    project.make_job("002-b", stage="queued", worktree=False, spec=spec_with("src/a.py"))
    jm.T.in_flight_prs = lambda: []
    assert not jm.has_workers()
    rows = queue_rows(jm, capsys)
    assert rows[-1][:4] == ["plan", "2", "002-b", "queued"] and "plan.md" in rows[-1][4]
    (project.jobs / "002-b" / "plan.md").write_text("plan\n")
    assert queue_rows(jm, capsys)[-1][0] == "wait"
    other["stage"] = "merged"
    (project.jobs / "001-a" / "job.json").write_text(__import__("json").dumps(other))
    assert queue_rows(jm, capsys)[-1][:4] == ["resume", "2", "002-b", "queued"]


def test_a_project_with_workers_does_not_plan_in_the_queue(load, project, capsys):
    project.config(workers={"sources": ["claude", "opencode"]})
    jm = load("factory-job", project)
    jm.T = FakeTracker()
    jm.T.in_flight_prs = lambda: []
    project.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    project.make_job("002-b", stage="queued", worktree=False, spec=spec_with("src/a.py"))
    assert jm.has_workers()
    assert queue_rows(jm, capsys)[-1][0] == "split"  # its foreman starts the tasks that avoid the held files (docs/workers.md)
    (project.jobs / "002-b" / "split.started").write_text("now\n")
    assert queue_rows(jm, capsys)[-1][0] == "wait"
