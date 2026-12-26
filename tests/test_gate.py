import json

from conftest import git


def _branch_with(project, job_id, files):
    job = project.make_job(job_id)
    wt = job["worktree"]
    for name, text in files.items():
        p = __import__("pathlib").Path(wt) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(wt, "add", name)
    git(wt, "commit", "-q", "-m", "work")
    return job


def test_protected_changes_lists_modified_and_deleted_but_not_added_files(load, project):
    project.config(protected_paths=["checks/*", "README.md"])
    (project.path / "checks").mkdir()
    (project.path / "checks" / "old.sh").write_text("a\n")
    git(project.path, "add", "checks")
    git(project.path, "commit", "-q", "-m", "checks")
    git(project.path, "push", "-q", "origin", "main")
    job = project.make_job("001-a")
    wt = job["worktree"]
    mod = load("factory-gate", project)
    mod.setup(project.path)
    assert mod.protected_changes(wt) == []
    __import__("pathlib").Path(wt, "checks", "new.sh").write_text("b\n")  # adding is fine
    git(wt, "add", "checks/new.sh")
    git(wt, "commit", "-q", "-m", "add")
    assert mod.protected_changes(wt) == []
    __import__("pathlib").Path(wt, "checks", "old.sh").write_text("changed\n")
    git(wt, "rm", "-q", "README.md")
    git(wt, "commit", "-q", "-am", "edit")
    assert sorted(mod.protected_changes(wt)) == ["D README.md", "M checks/old.sh"]


def _event(tmp_path, project, prompt, **extra):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "user", "message": {"content": prompt}}) + "\n")
    return json.dumps({"agent_type": "builder", "agent_transcript_path": str(transcript), "cwd": str(project.path),
                       **extra})


def test_hook_ignores_agents_that_are_not_factory_builders(project, tmp_path):
    for event in (
        json.dumps({"agent_type": "reviewer-code"}),
        _event(tmp_path, project, "Build something, no job here."),
        _event(tmp_path, project, "Job: 999-none. Job folder: x", stop_hook_active=True),
        "not json",
    ):
        assert project.run("factory-gate", "--hook", stdin=event).returncode == 0


def test_hook_blocks_a_builder_whose_round_checks_fail_and_passes_a_green_one(project, tmp_path):
    project.config(checks={"round": {"targets": [{"name": "t", "match": ["*"], "command": "cat answer.txt | grep -q ok"}]}})
    git(project.path, "add", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    git(project.path, "push", "-q", "origin", "main")
    job = _branch_with(project, "001-a", {"answer.txt": "wrong\n"})
    event = _event(tmp_path, project, "Job: 001-a. Job folder: x. Round 1.")
    red = project.run("factory-gate", "--hook", stdin=event)
    assert red.returncode == 2 and "fails in your worktree" in red.stderr
    from pathlib import Path
    Path(job["worktree"], "answer.txt").write_text("ok\n")
    git(job["worktree"], "commit", "-q", "-am", "fix")
    assert project.run("factory-gate", "--hook", stdin=event).returncode == 0


def test_while_the_checks_run_a_file_says_which_one_is_on_and_then_it_is_gone(load, project):
    seen = "cp ../../jobs/001-a/round-1/running.json ../../seen.json; env > ../../env.txt"  # both outside the worktree
    project.config(checks={"round": {"targets": [{"name": "first", "match": ["*"], "command": "true"}, {"name": "second", "match": ["*"], "command": seen}]}})
    git(project.path, "add", "-f", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    git(project.path, "push", "-q", "origin", "main")
    job = _branch_with(project, "001-a", {"a.txt": "x\n"})
    project.make_job("001-a", stage="gate", round=1, worktree=False)
    git(job["worktree"], "push", "-q", "origin", job["branch"])
    rd = project.jobs / "001-a" / "round-1"
    rd.mkdir()
    res = project.run("factory-gate", "001-a")
    log = (rd / "checks.log").read_text()
    assert "GATE: PASS" in (rd / "checks.md").read_text(), res.stderr + log
    said = json.loads((project.path / ".factory" / "seen.json").read_text())
    assert said["mode"] == "round" and [(c["name"], c["state"]) for c in said["checks"]] == [("first", "done"), ("second", "running")]
    assert "MJENGO_PROGRESS" not in (project.path / ".factory" / "env.txt").read_text()  # the checks themselves are not told of it
    assert not (rd / "running.json").exists()
