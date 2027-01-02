import json

import pytest

import common
from conftest import git


def test_defaults_when_there_is_no_config(project):
    cfg = common.load_config(project.path)
    assert cfg["base_branch"] == "main"
    assert cfg["labels"]["queue"] == "factory"
    assert cfg["protected_paths"] == [".factory/config.json"]
    assert cfg["checks"]["runner"] == "local"


def test_config_merges_over_defaults_by_key(project):
    project.config(base_branch="master", labels={"queue": "bot"}, protected_paths=["a/*"])
    cfg = common.load_config(project.path)
    assert cfg["base_branch"] == "master"
    assert cfg["labels"] == {"queue": "bot", "needs_info": "factory:needs-info", "needs_human": "factory:needs-human",
                             "ticket_ready": None}
    assert cfg["protected_paths"] == ["a/*"]  # lists replace
    assert cfg["checks"]["round"]["timeout_minutes"] == 90  # nested defaults survive


@pytest.mark.parametrize("cfg, message", [
    ({"tracker": {"type": "jira"}}, "tracker.type"),
    ({"code_host": {"type": "gitlab"}}, "code_host.type"),
    ({"checks": {"runner": "ssh"}}, "checks.runner"),
    ({"merge_method": "fast"}, "merge_method"),
    ({"concurrency": 0}, "concurrency"),
    ({"workers": {"split_model": None}}, "workers.split_model"),
    ({"workers": {"split_model": " "}}, "workers.split_model"),
    ({"checks": {"round": {"targets": [{"name": "x"}]}}}, "checks.round.targets"),
    ({"checks": {"full": {"commands": [{"command": "x"}]}}}, "checks.full.commands"),
])
def test_unusable_config_is_refused_naming_the_key(project, cfg, message):
    project.config(**cfg)
    with pytest.raises(common.ConfigError, match=message):
        common.load_config(project.path)


def test_invalid_json_is_refused(project):
    (project.path / ".factory").mkdir()
    (project.path / ".factory" / "config.json").write_text("{nope")
    with pytest.raises(common.ConfigError, match="not valid JSON"):
        common.load_config(project.path)


def test_repo_root_from_the_project_and_from_a_job_worktree(project):
    project.make_job("001-a")
    assert common.repo_root(project.path / "sub" if (project.path / "sub").exists() else project.path) == project.path
    wt = project.path / ".factory" / "worktrees" / "001-a"
    assert common.repo_root(wt) == project.path
    assert common.jobs_dir(common.repo_root(wt)) == project.jobs


def test_repo_root_outside_git_is_refused(tmp_path):
    with pytest.raises(common.Refused, match="not inside a git repository"):
        common.repo_root(tmp_path)


def test_factory_repo_overrides(project, monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_REPO", str(project.path))
    assert common.repo_root(tmp_path) == project.path


def test_plugin_root_prefers_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
    assert common.plugin_root() == tmp_path.resolve()
    assert common.plugin_bin() == tmp_path.resolve() / "bin"
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT")
    assert (common.plugin_root() / "bin" / "factory-job").exists()


def test_path_matches_star_crosses_slashes_and_trailing_slash_means_under():
    assert common.path_matches("a/b/c.txt", ["a/*"])
    assert common.path_matches("a/b/c.txt", ["a/"])
    assert not common.path_matches("b/c.txt", ["a/", "a/*"])
    assert common.path_matches(".factory/config.json", [".factory/config.json"])
    assert common.path_matches("services/a/src/db/migration/V1.sql", ["services/*/db/migration/"])
    assert not common.path_matches("services/a/db/migrations.sql", ["services/*/db/migration/"])


@pytest.mark.parametrize("pattern", ["services/pricing", "services/pricing/", "./services/pricing/", "/services/pricing", " services/pricing/ ", "services/pri*"])
def test_a_held_folder_is_held_however_it_is_written(pattern):
    held = common.held_patterns(common.merge_config({"merge": {"held_paths": [pattern]}}))
    assert common.path_matches("services/pricing/src/Quote.java", held) and common.path_matches(".factory/config.json", held)
    assert not common.path_matches("services/dispatch/a.java", held)


@pytest.mark.parametrize("pattern, path", [
    ("**/migrations/", "migrations/1.sql"), ("**/migrations/", "a/b/migrations/1.sql"), ("src/**/auth/", "src/auth/a.py"), ("*", "a/b.py"), ("infra/", "infra")])
def test_a_held_pattern_errs_towards_holding(pattern, path):
    assert common.path_matches(path, common.held_patterns({"merge": {"held_paths": [pattern]}}))


@pytest.mark.parametrize("pattern", ["/", "./", ".", "db//migrations/", "db/{a,b}/", "!db/", "src/../db/", "..", "db\\migrations"])
def test_a_held_path_that_would_hold_nothing_is_refused(pattern):
    (problem,) = common.problems(common.merge_config({"merge": {"held_paths": ["src/", pattern]}}))
    assert "would hold nothing" in problem


def test_brackets_name_a_file_and_still_work_as_a_pattern():
    assert common.path_matches("app/trips/[tripId].tsx", ["app/trips/[tripId].tsx"])
    assert common.path_matches("app/[shop]/[id]/page.tsx", ["app/[shop]/*"]) and common.path_matches("a/x.ts", ["a/*.[jt]s"])
    assert not common.path_matches("app/trips/[other].tsx", ["app/trips/[tripId].tsx"])


def test_git_helper_sanity(project):
    assert git(project.path, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert json.loads(json.dumps(common.DEFAULTS))["max_rounds"] == 3
