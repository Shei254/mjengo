import json
import subprocess
import sys

import pytest

import checks
import common
from conftest import BIN, git


def test_run_check_merges_output_and_reports_the_exit_code(tmp_path):
    res = checks.run_check("echo out; echo err >&2; exit 3", tmp_path, 1)
    assert res.exit_code == 3 and "out" in res.output and "err" in res.output and not res.timed_out


def test_run_check_runs_in_the_given_directory(tmp_path):
    assert checks.run_check("pwd", tmp_path, 1).output.strip() == str(tmp_path.resolve())


def test_run_check_times_out_with_exit_124(tmp_path):
    res = checks.run_check("echo started; sleep 5", tmp_path, 0.02)
    assert res.exit_code == 124 and res.timed_out and "timed out" in res.output


def test_an_unknown_runner_is_refused_and_the_refusal_says_so(tmp_path):
    with pytest.raises(common.ConfigError, match="isn't one of local, remote"):
        checks.run_check("true", tmp_path, 1, runner="ssh")


def test_green_tree_cache(project, tmp_path):
    assert checks.clean_tree(project.path) == git(project.path, "rev-parse", "HEAD^{tree}")
    (project.path / "dirty.txt").write_text("x")
    assert checks.clean_tree(project.path) is None  # uncommitted content is never cached
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    tree = "abc123"
    assert not checks.is_green(jobs, tree)
    checks.mark_green(jobs, tree)
    assert checks.is_green(jobs, tree) and not checks.is_green(jobs, "other")
    assert not checks.is_green(jobs, None)


def _commit_file(project, name, text="x\n"):
    (project.path / name).write_text(text)
    git(project.path, "add", name)
    git(project.path, "commit", "-q", "-m", name)


def test_round_checks_plan_matches_targets_to_changed_files(load, project):
    mod = load("factory-round-checks", project)
    targets = [
        {"name": "py", "match": ["src/*.py"], "command": "pytest {files}"},
        {"name": "docs", "match": ["docs/*"], "command": "echo docs"},
    ]
    files = [("src/a.py", True), ("src/old.py", False), ("README.md", True)]
    commands, left = mod.plan(files, targets)
    assert commands == [("py", "pytest src/a.py", None)]
    assert left == ["README.md"]  # only the full run covers it
    # a target whose only matches were deletions has nothing to run on
    assert mod.plan([("src/old.py", False)], targets)[0] == []


def test_round_checks_runs_what_the_config_names_and_fails_on_a_red_target(project):
    project.config(checks={"round": {"targets": [
        {"name": "ok", "match": ["a.txt"], "command": "echo fine"},
        {"name": "red", "match": ["b.txt"], "command": "echo broken; exit 1"}]}})
    git(project.path, "checkout", "-q", "-b", "work")
    _commit_file(project, "a.txt")
    res = project.run("factory-round-checks")
    assert res.returncode == 0 and "fine" in res.stdout + res.stderr
    _commit_file(project, "b.txt")
    res = project.run("factory-round-checks")
    assert res.returncode != 0 and "broken" in res.stdout + res.stderr


def test_round_checks_with_nothing_configured_says_what_to_set(project):
    git(project.path, "checkout", "-q", "-b", "work")
    _commit_file(project, "a.txt")
    res = project.run("factory-round-checks")
    assert res.returncode != 0 and "checks" in res.stdout + res.stderr


def test_full_checks_run_every_suite_and_remember_a_green_tree(project):
    project.config(checks={"full": {"commands": [
        {"name": "one", "command": "echo one >> ran.log; true"},
        {"name": "two", "command": "echo two >> ran.log; true"}]}})
    (project.path / ".gitignore").write_text("ran.log\n.factory/jobs/\n")
    git(project.path, "add", ".gitignore", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    res = project.run("factory-full-checks")
    assert res.returncode == 0, res.stdout + res.stderr
    assert (project.path / "ran.log").read_text().split() == ["one", "two"]
    again = project.run("factory-full-checks")
    assert again.returncode == 0 and "already passed" in again.stdout
    assert (project.path / "ran.log").read_text().split() == ["one", "two"]  # not run again


def test_full_checks_run_all_suites_even_when_one_fails_and_never_cache_red(project):
    project.config(checks={"full": {"commands": [
        {"name": "red", "command": "exit 1"},
        {"name": "after", "command": "echo after-ran"}]}})
    git(project.path, "add", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "config")
    res = project.run("factory-full-checks")
    assert res.returncode != 0 and "after-ran" in res.stdout + res.stderr
    assert project.run("factory-full-checks").returncode != 0
    assert not (project.jobs / ".green-trees").exists()


def test_full_checks_with_no_suites_is_refused(project):
    res = project.run("factory-full-checks")
    assert res.returncode != 0 and "checks.full.commands" in res.stdout + res.stderr


def test_every_script_compiles():
    for script in sorted(p for p in BIN.iterdir() if p.is_file() and p.name != "test-queue"):
        subprocess.run([sys.executable, "-m", "py_compile", str(script)], check=True)
    assert json.loads((BIN.parent / "hooks" / "hooks.json").read_text())["hooks"]["SubagentStop"]


def test_progress_never_stops_a_check(tmp_path, monkeypatch):
    from types import SimpleNamespace as Result
    done = Result(exit_code=1, seconds=2, waited=0, cached=False)
    monkeypatch.setenv("MJENGO_PROGRESS", str(tmp_path / "gone" / "running.json"))
    assert checks.Progress(["a"]).run(0, lambda: done) is done
    path = tmp_path / "running.json"
    path.write_text('{"mode": "full"}')
    monkeypatch.setenv("MJENGO_PROGRESS", str(path))
    checks.Progress(["a", "b"]).run(0, lambda: done)
    assert json.loads(path.read_text()) == {"mode": "full", "checks": [{**json.loads(path.read_text())["checks"][0], "name": "a", "state": "done", "exit": 1,
                                                                       "seconds": 2, "kept": False}, {"name": "b", "state": "waiting"}]}
