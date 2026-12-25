"""The content key and cache, the local runner and its queue, and the isolation setup."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import checks
import common
import envsetup
import runners
from conftest import BIN, git


def commit(project, name, text="x\n"):
    (project.path / name).write_text(text)
    git(project.path, "add", name)
    git(project.path, "commit", "-q", "-m", name)


# ---- content key ----------------------------------------------------------------------------------------


def test_key_changes_with_tracked_untracked_and_the_command_but_not_with_ignored_files(project):
    (project.path / ".gitignore").write_text("junk/\n")
    git(project.path, "add", ".gitignore")
    git(project.path, "commit", "-q", "-m", "ignore")
    k = runners.content_key(project.path, "cmd")
    assert runners.content_key(project.path, "cmd") == k
    assert runners.content_key(project.path, "other") != k
    (project.path / "junk").mkdir()
    (project.path / "junk" / "a").write_text("ignored")
    assert runners.content_key(project.path, "cmd") == k
    (project.path / "new.txt").write_text("untracked")
    k2 = runners.content_key(project.path, "cmd")
    assert k2 != k
    git(project.path, "add", "new.txt")  # same bytes, now staged: the content is the same
    assert runners.content_key(project.path, "cmd") == k2
    (project.path / "README.md").write_text("edited\n")  # uncommitted edit of a tracked file
    assert runners.content_key(project.path, "cmd") != k2


def test_key_is_the_same_for_a_commit_of_the_same_content(project):
    (project.path / "a.txt").write_text("1")
    before = runners.content_key(project.path, "c")
    git(project.path, "add", "a.txt")
    git(project.path, "commit", "-q", "-m", "a")
    assert runners.content_key(project.path, "c") == before


def test_key_survives_a_deleted_tracked_file_and_notices_it(project):
    k = runners.content_key(project.path, "c")
    (project.path / "README.md").unlink()
    assert runners.content_key(project.path, "c") != k


# ---- the cache ------------------------------------------------------------------------------------------


def counting(project, tmp_path, exit_code=0):
    log = tmp_path / "count.log"
    return f"echo run >> {log}; echo hello; exit {exit_code}", log


def test_a_green_result_is_not_run_twice(project, tmp_path):
    cmd, log = counting(project, tmp_path)
    cache = tmp_path / "cache"
    first = checks.run_check(cmd, project.path, 1, cache_dir=cache)
    second = checks.run_check(cmd, project.path, 1, cache_dir=cache)
    assert first.exit_code == 0 and not first.cached
    assert second.cached and second.exit_code == 0 and "hello" in second.output
    assert log.read_text().split() == ["run"]
    commit(project, "new.txt")  # other content runs again
    assert not checks.run_check(cmd, project.path, 1, cache_dir=cache).cached
    assert log.read_text().split() == ["run", "run"]


def test_a_red_result_is_kept_until_a_fresh_run_is_asked_for(project, tmp_path):
    cmd, log = counting(project, tmp_path, exit_code=3)
    cache = tmp_path / "cache"
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).exit_code == 3
    again = checks.run_check(cmd, project.path, 1, cache_dir=cache)
    assert again.cached and again.exit_code == 3
    fresh = checks.run_check(cmd, project.path, 1, cache_dir=cache, fresh=True)
    assert not fresh.cached and fresh.exit_code == 3
    assert log.read_text().split() == ["run", "run"]


def test_a_run_that_never_reached_the_tests_is_not_kept(project, tmp_path):
    cache = tmp_path / "cache"
    res = checks.run_check("sleep 5", project.path, 0.02, cache_dir=cache)
    assert res.timed_out and res.exit_code == 124
    assert not list(cache.glob("*.json"))


def test_a_project_has_its_own_cache(project, tmp_path):
    cmd, log = counting(project, tmp_path)
    checks.run_check(cmd, project.path, 1, cache_dir=tmp_path / "a")
    assert not checks.run_check(cmd, project.path, 1, cache_dir=tmp_path / "b").cached


def test_artifacts_come_back_and_are_kept_with_the_result(project, tmp_path):
    cache = tmp_path / "cache"
    cmd = 'echo shot > "$MJENGO_ARTIFACTS/screen.txt"'
    res = checks.run_check(cmd, project.path, 1, cache_dir=cache)
    assert res.artifacts and (tmp_path / "cache" / "artifacts").exists()
    assert (checks.Path(res.artifacts) / "screen.txt").read_text() == "shot\n"
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).artifacts == res.artifacts


def test_the_round_script_does_not_run_the_same_content_twice(project, tmp_path):
    log = tmp_path / "n.log"
    project.config(checks={"round": {"targets": [{"name": "t", "match": ["a.txt"], "command": f"echo x >> {log}; exit 1"}]}})
    (project.path / ".gitignore").write_text(".factory/jobs/\n")
    git(project.path, "add", ".gitignore")
    git(project.path, "commit", "-q", "-m", "ignore")
    git(project.path, "checkout", "-q", "-b", "work")
    commit(project, "a.txt")
    assert project.run("factory-round-checks").returncode == 1
    res = project.run("factory-round-checks")
    assert res.returncode == 1 and "--fresh" in res.stdout and "kept" in res.stdout
    assert log.read_text().split() == ["x"]
    assert project.run("factory-round-checks", "--fresh").returncode == 1
    assert log.read_text().split() == ["x", "x"]


# ---- the local runner and its queue ---------------------------------------------------------------------


def queue(*args, env=None):
    return subprocess.run([str(BIN / "test-queue"), *args], capture_output=True, text=True, env={**os.environ, **(env or {})})


def test_the_shipped_queue_runs_a_command_and_reports_status():
    assert queue("status").stdout.strip() == "free"
    res = queue("echo hi; exit 4")
    assert res.returncode == 4 and "hi" in res.stdout


def test_without_flock_the_queue_says_so_and_the_run_is_not_a_result(tmp_path, monkeypatch):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("bash", "mkdir"):
        (tools / name).symlink_to(shutil.which(name))
    monkeypatch.setenv("PATH", str(tools))
    res = runners.run_local("touch ran", tmp_path, 30, kind="unit")
    assert res.exit_code == 75 and res.infra and "flock is not installed" in res.output
    assert not (tmp_path / "ran").exists()


def test_the_queue_gives_up_with_75_and_names_the_holder():
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep 5"])
    try:
        for _ in range(50):
            if queue("status").stdout.startswith("held"):
                break
            time.sleep(0.1)
        res = queue("true", env={"TEST_QUEUE_WAIT": "1"})
        assert res.returncode == 75 and "sleep 5" in res.stderr
    finally:
        holder.kill()
        holder.wait()


def test_heavy_runs_take_turns_and_light_runs_do_not_wait(project, tmp_path):
    marks = tmp_path / "marks"
    heavy = f"echo start $$ >> {marks}; sleep 0.6; echo end $$ >> {marks}"
    threads = [threading.Thread(target=checks.run_check, args=(heavy, project.path, 1), kwargs={"kind": "unit"}) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    seq = [l.split()[0] for l in marks.read_text().splitlines()]
    assert seq == ["start", "end", "start", "end"]  # one at a time
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep 3"])
    try:
        time.sleep(0.5)
        t0 = time.monotonic()
        assert checks.run_check("true", project.path, 1, kind="lint").exit_code == 0
        assert time.monotonic() - t0 < 2
    finally:
        holder.kill()
        holder.wait()


def test_a_queue_that_gives_up_is_an_infrastructure_result_and_not_kept(project, tmp_path, monkeypatch):
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep 5"])
    try:
        time.sleep(0.5)
        monkeypatch.setenv("TEST_QUEUE_WAIT", "1")
        res = checks.run_check("true", project.path, 1, kind="unit", cache_dir=tmp_path / "c")
        assert res.exit_code == 75 and res.infra
        assert not list((tmp_path / "c").glob("*.json"))
    finally:
        holder.kill()
        holder.wait()


def test_an_installed_queue_is_used_instead_of_the_shipped_one(tmp_path, monkeypatch):
    fake = tmp_path / "home" / ".local" / "bin" / "test-queue"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/usr/bin/env bash\necho "installed queue: $1"\n')
    fake.chmod(0o755)
    monkeypatch.delenv("MJENGO_TEST_QUEUE")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert runners.test_queue_path() == str(fake)
    res = runners.run_local("echo inner", tmp_path, 10, kind="unit")
    assert "installed queue" in res.output and "echo inner" in res.output
    fake.unlink()
    assert runners.test_queue_path() == str(BIN / "test-queue")


def test_a_run_inside_a_queued_run_does_not_queue_again(project, monkeypatch, tmp_path):
    monkeypatch.setenv("MJENGO_QUEUED", "1")
    holder = subprocess.Popen([str(BIN / "test-queue"), "sleep 3"])
    try:
        time.sleep(0.5)
        assert checks.run_check("true", project.path, 1, kind="unit").exit_code == 0
    finally:
        holder.kill()
        holder.wait()


def test_a_timeout_kills_the_whole_process_group(project, tmp_path):
    marker = tmp_path / "alive"
    res = checks.run_check(f"(sleep 1; echo alive > {marker}) & sleep 30", project.path, 0.01, kind="lint")
    assert res.timed_out
    time.sleep(1.5)
    assert not marker.exists()


# ---- per-job build environments -------------------------------------------------------------------------


@pytest.fixture
def fake_mvn(tmp_path, monkeypatch):
    def make(version):
        d = tmp_path / "bin"
        d.mkdir(exist_ok=True)
        (d / "mvn").write_text(f'#!/usr/bin/env bash\necho "Apache Maven {version} (abc)"\n')
        (d / "mvn").chmod(0o755)
        monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    return make


def test_maven_gets_its_own_repository_through_a_git_excluded_config(project, fake_mvn):
    fake_mvn("3.9.6")
    job = project.make_job("001-x")
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["maven"])
    wt = project.path / ".factory" / "worktrees" / "001-x"
    lines = (wt / ".mvn" / "maven.config").read_text().splitlines()
    own = envsetup.cache_folder(project.path, "maven", {}, "001-x")
    assert lines[0] == f"-Dmaven.repo.local={own}" and own.is_dir()
    assert lines[1].startswith("-Dmaven.repo.local.tail=") and lines[1].endswith(".m2/repository")
    assert ".mvn/maven.config" not in git(wt, "status", "--porcelain")
    assert notes and "maven" in notes[0]
    # another job has another folder
    assert envsetup.cache_folder(project.path, "maven", {}, "002-y") != own


def test_maven_older_than_3_9_is_not_isolated_and_says_so(project, fake_mvn):
    fake_mvn("3.8.8")
    job = project.make_job("001-x")
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["maven"])
    assert not (project.path / ".factory" / "worktrees" / "001-x" / ".mvn" / "maven.config").exists()
    assert "3.9" in notes[0]


def wrapper(folder, url):
    d = Path(folder) / ".mvn" / "wrapper"
    d.mkdir(parents=True)
    (d / "maven-wrapper.properties").write_text(f"wrapperVersion=3.3.4\ndistributionUrl={url}\n")


MAVEN_ZIP = "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/{0}/apache-maven-{0}-bin.zip"


def test_the_projects_own_maven_wrapper_decides_not_the_machines_older_mvn(project, fake_mvn):
    fake_mvn("3.6.3")
    job = project.make_job("001-x")
    wrapper(job["worktree"], MAVEN_ZIP.format("3.9.11"))
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["maven"])
    own = envsetup.cache_folder(project.path, "maven", {}, "001-x")
    assert (Path(job["worktree"]) / ".mvn" / "maven.config").read_text().startswith(f"-Dmaven.repo.local={own}\n")
    assert "own repository" in notes[0] and "not checked" not in notes[0]


def test_a_wrapper_with_an_old_maven_is_not_isolated_whatever_the_machine_has(project, fake_mvn):
    fake_mvn("3.9.6")
    job = project.make_job("001-x")
    wrapper(job["worktree"], MAVEN_ZIP.format("3.8.8"))
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["maven"])
    assert not (Path(job["worktree"]) / ".mvn" / "maven.config").exists() and "Maven 3.8 found" in notes[0]


def test_a_wrapper_that_names_no_version_is_isolated_and_says_it_was_not_checked(project, fake_mvn):
    fake_mvn("3.6.3")
    job = project.make_job("001-x")
    wrapper(job["worktree"], "https://mirror.example/maven.zip")
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["maven"])
    assert (Path(job["worktree"]) / ".mvn" / "maven.config").exists() and "not checked" in notes[0]


def test_a_tracked_maven_config_is_left_alone(project, fake_mvn):
    fake_mvn("3.9.0")
    (project.path / ".mvn").mkdir()
    (project.path / ".mvn" / "maven.config").write_text("-T 1C\n")
    git(project.path, "add", ".mvn")
    git(project.path, "commit", "-q", "-m", "mvn")
    git(project.path, "push", "-q", "origin", "main")
    job = project.make_job("001-x")
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", {"maven": {}})
    assert (project.path / ".factory" / "worktrees" / "001-x" / ".mvn" / "maven.config").read_text() == "-T 1C\n"
    assert "tracked" in notes[0]


def test_node_links_are_removed_and_only_the_links(project):
    (project.path / "node_modules" / "pkg").mkdir(parents=True)
    (project.path / "node_modules" / "pkg" / "index.js").write_text("main")
    (project.path / "app").mkdir()
    (project.path / "app" / "node_modules").mkdir()
    (project.path / "app" / "node_modules" / "own.js").write_text("real")
    job = project.make_job("001-x")
    wt = project.path / ".factory" / "worktrees" / "001-x"
    (wt / "node_modules").symlink_to(project.path / "node_modules")
    (wt / "web").mkdir()
    (wt / "web" / "node_modules").symlink_to(project.path / "node_modules")
    (wt / "app").mkdir(exist_ok=True)
    (wt / "app" / "node_modules").mkdir()
    (wt / "app" / "node_modules" / "keep.js").write_text("real")
    notes = envsetup.prepare(project.path, job["worktree"], "001-x", ["pnpm"])
    assert not (wt / "node_modules").exists() and not (wt / "web" / "node_modules").is_symlink()
    assert (wt / "app" / "node_modules" / "keep.js").read_text() == "real"  # a real folder stays
    assert (project.path / "node_modules" / "pkg" / "index.js").read_text() == "main"  # the main checkout is untouched
    assert "removed link" in notes[0]


def test_install_commands_use_the_lock_file_and_never_a_link(project):
    wt = project.path
    (wt / "package.json").write_text("{}")
    (wt / "pnpm-lock.yaml").write_text("")
    assert envsetup.install_commands(wt, envsetup.normalize(["pnpm"])) == [(str(wt), "pnpm install --frozen-lockfile")]
    (wt / "package-lock.json").write_text("{}")
    assert envsetup.install_commands(wt, envsetup.normalize(["npm"]))[0][1] == "npm ci"
    assert envsetup.install_commands(wt, envsetup.normalize(["yarn"]))[0][1] == "yarn install"  # no yarn.lock


def test_the_setup_of_a_fresh_checkout_installs_once_and_runs_the_projects_command(project):
    wt = project.path
    (wt / "package.json").write_text("{}")
    (wt / "package-lock.json").write_text("{}")

    def commands(setup, isolate):
        return [c for _, c in envsetup.setup_commands(wt, {"setup": setup, "isolate": isolate})]

    assert commands(None, []) == []
    assert commands(None, ["maven", "npm"]) == ["npm ci"]
    assert commands("npm ci --no-audit", ["npm"]) == ["npm ci --no-audit"]  # the project's own form of the same install
    assert commands("make codegen", ["npm"]) == ["npm ci", "make codegen"]
    assert commands("make deps", ["maven"]) == ["make deps"]


def test_gradle_gets_its_own_project_cache_through_the_environment(project):
    job = project.make_job("001-x")
    envsetup.prepare(project.path, job["worktree"], "001-x", {"gradle": {}})
    env = envsetup.job_env(project.path, "001-x", ["gradle"])
    own = envsetup.cache_folder(project.path, "gradle", {}, "001-x")
    assert f"-Dorg.gradle.projectcachedir={own}" in env["GRADLE_OPTS"]
    assert envsetup.job_env(project.path, "001-x", []) == {}


def test_the_isolated_environment_reaches_the_checks(project, tmp_path):
    project.config(worktree={"isolate": ["gradle"]}, checks={"full": {"commands": [{"name": "g", "command": "echo opts=$GRADLE_OPTS"}]}})
    git(project.path, "add", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "c")
    git(project.path, "push", "-q", "origin", "main")
    project.make_job("001-x")
    wt = project.path / ".factory" / "worktrees" / "001-x"
    res = subprocess.run([sys.executable, str(BIN / "factory-full-checks")], cwd=wt, capture_output=True, text=True)
    assert res.returncode == 0 and "projectcachedir" in res.stdout and "001-x" in res.stdout


def test_cleanup_removes_only_this_jobs_caches(project, fake_mvn):
    fake_mvn("3.9.0")
    a, b = project.make_job("001-x"), project.make_job("002-y")
    for j in ("001-x", "002-y"):
        envsetup.prepare(project.path, project.path / ".factory" / "worktrees" / j, j, ["maven", "gradle"])
    gone = envsetup.cleanup(project.path, "001-x", ["maven", "gradle"])
    assert len(gone) == 2 and not any(envsetup.cache_folder(project.path, e, {}, "001-x").exists() for e in ("maven", "gradle"))
    assert envsetup.cache_folder(project.path, "maven", {}, "002-y").is_dir()
    with pytest.raises(common.Refused):
        envsetup.cache_folder(project.path, "maven", {}, "../escape")


def test_isolation_names_are_validated():
    cfg = common.merge_config({"worktree": {"isolate": ["maven", "cobol"]}})
    assert any("isolate" in p for p in common.problems(cfg))
    assert common.problems(common.merge_config({"worktree": {"isolate": {"maven": {"cache": "/x"}}}})) == []


# ---- a kept red result and the environment it ran in --------------------------------------------------------


def ignoring(project, *patterns):
    (project.path / ".gitignore").write_text("\n".join(patterns) + "\n")
    git(project.path, "add", ".gitignore")
    git(project.path, "commit", "-q", "-m", "ignore")


def test_a_red_result_runs_again_once_an_ignored_file_it_depends_on_appears(project, tmp_path):
    ignoring(project, "gen/")
    cache = tmp_path / "cache"
    cmd = "test -f gen/out.txt"
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).exit_code == 1
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).cached  # nothing changed: kept
    (project.path / "gen").mkdir()
    (project.path / "gen" / "out.txt").write_text("generated")
    res = checks.run_check(cmd, project.path, 1, cache_dir=cache)
    assert res.exit_code == 0 and not res.cached
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).cached  # green stays kept


def test_caches_a_run_rewrites_do_not_invalidate_a_red_result(project, tmp_path):
    ignoring(project, "__pycache__/", ".pytest_cache/", "build/")
    cache = tmp_path / "cache"
    cmd = "mkdir -p __pycache__ .pytest_cache build; echo x > __pycache__/a.pyc; echo y > .pytest_cache/v; echo z > build/o; exit 1"
    assert not checks.run_check(cmd, project.path, 1, cache_dir=cache).cached
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).cached  # the run's own build output is part of the state it left
    (project.path / "__pycache__" / "b.pyc").write_text("more")
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).cached


def test_mjengo_fresh_in_the_environment_asks_for_a_new_run(project, tmp_path, monkeypatch):
    cmd, log = counting(project, tmp_path, exit_code=1)
    cache = tmp_path / "cache"
    checks.run_check(cmd, project.path, 1, cache_dir=cache)
    assert checks.run_check(cmd, project.path, 1, cache_dir=cache).cached
    monkeypatch.setenv("MJENGO_FRESH", "1")
    assert not checks.run_check(cmd, project.path, 1, cache_dir=cache).cached
    assert log.read_text().split() == ["run", "run"]


def test_the_gate_passes_fresh_on_to_the_checks(project, tmp_path):
    log = tmp_path / "n.log"
    project.config(checks={"round": {"targets": [{"name": "t", "match": ["a.txt"], "command": f"echo x >> {log}; exit 1"}]}})
    (project.path / ".gitignore").write_text(".factory/jobs/\n")
    git(project.path, "add", ".gitignore", ".factory/config.json")
    git(project.path, "commit", "-q", "-m", "c")
    git(project.path, "push", "-q", "origin", "main")
    project.make_job("001-x", stage="build", round=1)
    (project.jobs / "001-x" / "round-1").mkdir()
    wt = project.path / ".factory" / "worktrees" / "001-x"
    (wt / "a.txt").write_text("a")
    for args in ([], [], ["--fresh"]):
        project.run("factory-gate", "001-x", *args)
    assert log.read_text().split() == ["x", "x"]  # the second call was answered from the kept result
