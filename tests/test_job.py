from pathlib import Path

import pytest

from conftest import git, spec_with


@pytest.fixture
def job_mod(load, project):
    project.config(code_host={"type": "github"}, queue={"ignore_files": ["CHANGELOG.md"]}, worktree={"link": ["node_modules"]})
    return load("factory-job", project)


def test_spec_files_reads_the_files_section_and_skips_ignored_files(job_mod, project):
    project.make_job("001-a", worktree=False, spec=spec_with("src/a.py", "CHANGELOG.md", "docs/x.md"))
    assert job_mod.spec_files(project.jobs / "001-a" / "spec.md") == {"src/a.py", "docs/x.md"}
    assert job_mod.spec_files(project.jobs / "missing.md") == set()
    project.make_job("002-b", worktree=False, spec="# no files section\n")
    assert job_mod.spec_files(project.jobs / "002-b" / "spec.md") == set()


@pytest.mark.parametrize("other_stage, conflicts", [
    ("build", True), ("gate", True), ("review", True), ("approve", True), ("awaiting-merge", True), ("merging", True),
    ("spec", False), ("queued", False), ("needs-human", False), ("merged", False),
])
def test_a_job_conflicts_only_with_jobs_that_are_building(job_mod, project, other_stage, conflicts):
    project.make_job("001-a", stage=other_stage, worktree=False, spec=spec_with("src/a.py"))
    mine = project.make_job("002-b", stage="spec", worktree=False, spec=spec_with("src/a.py", "src/b.py"))
    assert job_mod.file_conflict(mine) == (("001-a", "src/a.py") if conflicts else None)


def test_no_conflict_on_different_files(job_mod, project):
    project.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    mine = project.make_job("002-b", stage="spec", worktree=False, spec=spec_with("src/b.py"))
    assert job_mod.file_conflict(mine) is None


def test_spec_to_build_refuses_while_a_building_job_shares_a_file_and_queued_is_legal(job_mod, project):
    project.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    mine = project.make_job("002-b", stage="spec", worktree=False, spec=spec_with("src/a.py"))
    assert "queued" in job_mod.TRANSITIONS["spec"] and "build" in job_mod.TRANSITIONS["queued"]
    with pytest.raises(job_mod.common.Refused) as e:
        job_mod.advance(mine, "build")
    assert "001-a" in str(e.value) and "src/a.py" in str(e.value)
    assert job_mod.BUILDING == {"build", "gate", "review", "approve", "awaiting-merge", "merging"}
    assert "queued" in job_mod.PARKED


def test_approval_binds_the_branch_to_the_head_the_approver_read(job_mod, project):
    job = project.make_job("001-a", stage="merging")
    wt = Path(job["worktree"])
    (wt / "mine.txt").write_text("reviewed\n")
    git(wt, "add", "mine.txt")
    git(wt, "commit", "-q", "-m", "mine")
    head = git(wt, "rev-parse", "HEAD")
    decision = project.jobs / "001-a" / "decision.md"
    decision.write_text(f"APPROVE\nHead: {head}\n\nWhy\n")
    assert job_mod.approved_head(job) == head
    assert job_mod.branch_matches_approval(job)
    project.push_to_main("other.txt")  # the base moves and is merged in: still the approved code
    git(wt, "fetch", "-q", "origin", "main")
    git(wt, "merge", "-q", "--no-edit", "origin/main")
    assert job_mod.branch_matches_approval(job)
    project.push_to_main("another.txt")  # a catch-up that fast-forwards is not the branch's own code either
    git(wt, "fetch", "-q", "origin", "main")
    git(wt, "merge", "-q", "--no-edit", "origin/main")
    assert job_mod.branch_matches_approval(job)
    (wt / "new.txt").write_text("unreviewed\n")  # code of the branch's own after approval
    git(wt, "add", "new.txt")
    git(wt, "commit", "-q", "-m", "late")
    assert not job_mod.branch_matches_approval(job)


def test_without_a_head_line_the_branch_is_refused(job_mod, project):
    job = project.make_job("001-a", stage="merging")
    (project.jobs / "001-a" / "decision.md").write_text("APPROVE\n\nno head\n")
    assert job_mod.approved_head(job) is None and not job_mod.branch_matches_approval(job)


def test_unlink_removes_only_the_links(job_mod, project, capsys):
    (project.path / "node_modules").mkdir()
    (project.path / "node_modules" / "pkg.txt").write_text("keep me\n")
    job = project.make_job("001-a")
    job_mod.link_worktree(job)
    link = Path(job["worktree"]) / "node_modules"
    assert link.is_symlink() and (link / "pkg.txt").exists()
    job_mod.cmd_unlink(job)
    assert not link.exists() and not link.is_symlink()
    assert (project.path / "node_modules" / "pkg.txt").read_text() == "keep me\n"
    assert "removed 1 link" in capsys.readouterr().out


def test_unlink_leaves_a_real_folder_alone(job_mod, project):
    job = project.make_job("001-a")
    real = Path(job["worktree"]) / "node_modules"
    real.mkdir()
    (real / "x").write_text("own copy\n")
    job_mod.cmd_unlink(job)
    assert (real / "x").exists()


def test_the_cli_runs_without_a_tracker_for_commands_that_need_none(project):
    project.config()
    project.make_job("001-a", stage="spec", worktree=False, spec=spec_with("src/a.py"))
    res = project.run("factory-job", "files", "001-a")
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "none"
    project.make_job("002-b", stage="build", worktree=False, spec=spec_with("src/a.py"))
    assert "002-b" in project.run("factory-job", "files", "001-a").stdout
