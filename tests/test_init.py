"""/factory init: detection on small fixture repositories, the config it writes, the label, the dry check."""

import json
import os
import shlex
import shutil
import subprocess
import sys

import pytest

import common
import detect
import init_config
import tracker
from conftest import BIN, git


def make_repo(tmp_path, files, remote="https://github.com/acme/app.git", branch="main"):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", branch)
    if remote:
        git(repo, "remote", "add", "origin", remote)
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if isinstance(text, str) else json.dumps(text))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


NODE = {
    "package.json": {"name": "root", "private": True, "workspaces": ["packages/*"],
                     "devDependencies": {"typescript": "5", "react": "18"},
                     "scripts": {"lint": "eslint .", "test:e2e": "playwright test"}},
    "pnpm-lock.yaml": "",
    "tsconfig.json": "{}",
    "AGENTS.md": "Run `pnpm lint` before you push.\n",
    "packages/web/package.json": {"name": "web", "scripts": {"test": "vitest run"}},
    "packages/api/package.json": {"name": "api", "scripts": {"test": "jest"}},
    "packages/docs/package.json": {"name": "docs", "scripts": {}},
}
MAVEN = {
    "pom.xml": "<project><modules><module>core</module><module>web</module></modules></project>",
    "core/pom.xml": "<project/>", "web/pom.xml": "<project/>", "mvnw": "#!/bin/sh\n",
    ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: ./mvnw -q verify\n",
}
PYTHON = {
    "pyproject.toml": "[project]\nname='x'\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n",
    "src/x.py": "x = 1\n", "tests/test_x.py": "def test_x():\n    assert True\n",
    "CLAUDE.md": "Use `make test`.\n",
}


def test_a_node_workspace(tmp_path):
    out = detect.detect(make_repo(tmp_path, NODE))
    p = out["proposal"]
    assert p["base_branch"] == "main" and p["tracker"] == "github"
    assert p["checks"]["unit"] == "pnpm -r test"
    assert p["checks"]["lint"] == "pnpm run lint" and p["checks"]["e2e"] == "pnpm run test:e2e"
    assert p["checks"]["typecheck"] == "pnpm exec tsc --noEmit"
    names = {t["name"]: t for t in p["targets"]}
    assert set(names) == {"web", "api"}  # the package with no test script is left out
    assert names["web"]["match"] == ["packages/web/**"] and names["web"]["command"] == "pnpm --filter web test"
    assert p["screens"]["has_screens"] is True
    assert p["context_files"] == ["AGENTS.md"]
    assert any("package.json" in e for e in out["evidence"]["checks"]["lint"])
    assert "pnpm-workspace" in " ".join(out["stacks"][0]["evidence"]) or "pnpm" in " ".join(out["stacks"][0]["evidence"])


def test_screens_are_found_in_a_workspace_package_not_only_the_root(tmp_path):
    # wheels_and_rides (the M7 pilot): the root package.json has no UI dependency, its apps (React, Expo) do.
    repo = make_repo(tmp_path, {
        "package.json": {"name": "root", "private": True, "workspaces": ["apps/*"], "scripts": {"test": "x"}},
        "package-lock.json": "{}",
        "apps/driver/package.json": {"name": "driver", "dependencies": {"expo": "58", "react-native": "0.88"},
                                     "scripts": {"test": "jest"}},
    })
    p = detect.detect(repo)["proposal"]
    assert p["screens"]["has_screens"] is True
    assert init_config.config_from_answers(p).get("surface_reviewers") is None  # the UX review stays routed


def test_a_maven_multi_module(tmp_path):
    out = detect.detect(make_repo(tmp_path, MAVEN, remote=None, branch="master"))
    p = out["proposal"]
    assert p["base_branch"] == "master"
    assert p["tracker"] == "markdown" and any("markdown" in n.lower() for n in out["notes"])
    assert p["checks"]["unit"] == "./mvnw -q test"
    assert {t["name"] for t in p["targets"]} == {"core", "web"}
    assert [t["command"] for t in p["targets"] if t["name"] == "core"] == ["./mvnw -q -pl core -am -amd test"]  # its dependants too
    assert p["screens"]["has_screens"] is False


def test_a_python_project_and_a_make_target(tmp_path):
    out = detect.detect(make_repo(tmp_path, PYTHON))
    p = out["proposal"]
    assert p["checks"] == {"unit": "python3 -m pytest -q", "typecheck": "mypy .", "lint": "ruff check .", "e2e": None}
    assert [s["kind"] for s in out["stacks"]] == ["python"]  # tests/ is not a project of its own
    assert p["targets"][0]["command"] == "python3 -m pytest -q"


def test_ci_files_and_instructions_fill_what_no_stack_gave(tmp_path):
    out = detect.detect(make_repo(tmp_path, {
        "ci.txt": "", ".github/workflows/ci.yml": "steps:\n  - run: |\n      npm ci\n      ruff check src\n",
        "CLAUDE.md": "Before pushing: `make verify` and `pytest -q`.\n"}))
    p = out["proposal"]
    assert p["checks"]["lint"] == "ruff check src"
    assert p["checks"]["unit"] == "pytest -q"
    assert out["evidence"]["checks"]["lint"] == ["found in .github/workflows/ci.yml"]


def test_an_older_factory_folder_is_noted(tmp_path):
    out = detect.detect(make_repo(tmp_path, {"factory/checks.sh": "true\n"}))
    assert any("factory/ folder" in n for n in out["notes"])
    assert out["proposal"]["checks"]["unit"] is None and out["evidence"]["checks"]["unit"] == ["nothing found"]


def test_gradle_modules_and_subfolder_stacks(tmp_path):
    out = detect.detect(make_repo(tmp_path, {
        "backend/build.gradle": "", "backend/gradlew": "", "backend/settings.gradle": "include 'api', ':worker'\n",
        "frontend/package.json": {"name": "fe", "scripts": {"test": "vitest", "typecheck": "tsc"}},
        "frontend/package-lock.json": ""}))
    p = out["proposal"]
    assert p["checks"]["unit"] == "(cd backend && ./gradlew test) && (cd frontend && npm test)"
    cmds = {t["name"]: t["command"] for t in p["targets"]}
    assert cmds["api"] == "cd backend && ./gradlew :api:test" and cmds["worker"].endswith(":worker:test")
    assert {t["name"]: t["match"] for t in p["targets"]}["frontend tests"] == ["frontend/**"]


def test_a_cd_does_not_leak_into_the_next_stacks_command(tmp_path):
    out = detect.detect(make_repo(tmp_path, {"a/go.mod": "module a\n", "b/Cargo.toml": ""}))
    cmd = out["proposal"]["checks"]["unit"]
    assert cmd == "(cd a && go test ./...) && (cd b && cargo test)"
    subprocess.run(["bash", "-n", "-c", cmd], check=True)


# ---- the config written ---------------------------------------------------------------------------


ANSWERS = {
    "base_branch": "main", "label": "build-me", "tracker": "github",
    "checks": {"unit": "pytest -q", "typecheck": None, "lint": "ruff check .", "e2e": None},
    "targets": [{"name": "py", "match": ["*.py"], "command": "pytest -q"}],
    "screens": {"has_screens": False, "command": None, "reference": None},
    "runner": "local", "hosts": [], "concurrency": 2, "max_rounds": 3,
    "context_files": ["AGENTS.md", "CLAUDE.md"], "worktree_link": [],
}


def test_config_from_answers_is_valid_and_short():
    cfg = init_config.config_from_answers(ANSWERS)
    assert init_config.validate(cfg) == []
    assert cfg["labels"] == {"queue": "build-me"}
    assert [c["name"] for c in cfg["checks"]["full"]["commands"]] == ["unit", "lint"]
    assert "base_branch" not in cfg and "concurrency" not in cfg  # defaults are not written
    merged = common.merge_config(cfg)
    assert "ui" not in merged["surface_reviewers"] and "security" in merged["surface_reviewers"]
    assert merged["labels"]["needs_info"] == "factory:needs-info"


def test_a_markdown_tracker_is_recorded_and_the_scripts_accept_it():
    cfg = init_config.config_from_answers({**ANSWERS, "tracker": "markdown", "runner": "remote", "hosts": ["dev1"],
                                           "screens": {"has_screens": True, "command": "pnpm shots", "reference": "design"}})
    assert init_config.validate(cfg) == []
    assert cfg["tracker"] == {"type": "markdown"} and cfg["hosts"] == ["dev1"]
    assert cfg["screens"] == {"command": "pnpm shots", "reference": "design"}
    assert common.problems(common.merge_config(cfg)) == []
    assert "ui" in common.merge_config(cfg)["surface_reviewers"]


@pytest.mark.parametrize("answers, message", [
    ({"concurrency": 0}, "concurrency"),
    ({"hosts": ["a b"], "runner": "remote", "isolate": ["cargo"]}, "isolate"),
    ({"tracker": "jira"}, "tracker.type"),
    ({"checks": {"unit": "x"}, "targets": [{"name": "a", "match": [], "command": "x"}]}, "targets"),
])
def test_invalid_answers_are_refused(answers, message, tmp_path):
    cfg = init_config.config_from_answers({**ANSWERS, **answers})
    with pytest.raises(common.ConfigError, match=message):
        init_config.write_config(tmp_path, cfg)
    assert not (tmp_path / ".factory").exists()


def test_write_config_and_gitignore(tmp_path):
    repo = make_repo(tmp_path, {".gitignore": "node_modules"})
    path = init_config.write_config(repo, init_config.config_from_answers(ANSWERS))
    assert json.loads(path.read_text())["labels"] == {"queue": "build-me"}
    assert common.load_config(repo)["labels"]["queue"] == "build-me"
    with pytest.raises(common.Refused, match="--force"):
        init_config.write_config(repo, {})
    assert init_config.update_gitignore(repo) == [".factory/jobs/", ".factory/worktrees/"]
    assert init_config.update_gitignore(repo) == []
    assert (repo / ".gitignore").read_text() == "node_modules\n.factory/jobs/\n.factory/worktrees/\n"


def test_the_cli_detects_then_writes_then_checks(tmp_path):
    repo = make_repo(tmp_path, PYTHON | {"tests/test_x.py": "def test_x():\n    assert True\n"})
    env_run = lambda *a, stdin=None: subprocess.run([sys.executable, str(BIN / "factory-init"), *a], cwd=repo,
                                                    input=stdin, capture_output=True, text=True)
    det = env_run("detect")
    assert det.returncode == 0, det.stderr
    proposal = json.loads(det.stdout)["proposal"]
    # a command that always passes and one that fails stand in for the project's tools
    proposal["checks"] = {"unit": "true", "lint": "echo broken >&2; exit 3", "typecheck": None, "e2e": None}
    proposal["targets"] = []
    wrote = env_run("write", stdin=json.dumps(proposal))
    assert wrote.returncode == 0, wrote.stderr
    assert json.loads(wrote.stdout)["gitignore_added"] == [".factory/jobs/", ".factory/worktrees/"]
    assert env_run("write", stdin=json.dumps(proposal)).returncode != 0  # exists; needs --force
    assert env_run("write", "--force", stdin=json.dumps(proposal)).returncode == 0
    chk = env_run("check")
    assert chk.returncode == 1
    assert "PASS  unit" in chk.stdout and "FAIL  lint" in chk.stdout and "broken" in chk.stdout


def test_the_dry_check_runs_on_the_base_branch_not_on_the_current_one(tmp_path):
    repo = make_repo(tmp_path, {"flag.txt": "base\n"})
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "flag.txt").write_text("feature\n")
    git(repo, "commit", "-qam", "change")
    cfg = common.merge_config({"checks": {"full": {"commands": [
        {"name": "base", "command": "grep -q base flag.txt"}]}}})
    res = init_config.dry_check(repo, cfg)
    assert [(r["name"], r["ok"]) for r in res] == [("base", True)]
    assert git(repo, "worktree", "list").count("\n") == 0  # the throwaway worktree is gone


def test_every_label_the_factory_sets_is_created_and_one_that_exists_counts_as_done(tmp_path, monkeypatch):
    calls = []

    class R:
        def __init__(self, code, err):
            self.returncode, self.stdout, self.stderr = code, "", err

    def run(cmd, **k):
        calls.append(cmd)
        return {"factory": R(1, 'label with name "factory" already exists; use `--force` to update its color and description'),
                "ask": R(1, "HTTP 403")}.get(cmd[3], R(0, ""))

    monkeypatch.setattr(tracker, "run", run)
    made = init_config.create_labels(tmp_path, common.DEFAULTS["labels"])
    assert [(m["label"], m["ok"]) for m in made] == [("factory", True), ("factory:needs-info", True), ("factory:needs-human", True)]
    assert all(c[:3] == ["gh", "label", "create"] and "--force" not in c for c in calls)  # an existing label keeps its look
    made = init_config.create_labels(tmp_path, {"queue": "q", "needs_info": "ask", "needs_human": "h", "ticket_ready": "go"})
    assert [(m["label"], m["ok"]) for m in made] == [("q", True), ("ask", False), ("h", True), ("go", True)]


@pytest.mark.parametrize("labels, message", [
    ({"needs_info": ""}, "labels.needs_info"), ({"needs_human": None}, "labels.needs_human"), ({"ticket_ready": 3}, "ticket_ready"),
])
def test_label_names_that_cannot_work_are_refused(labels, message):
    (problem,) = common.problems(common.merge_config({"labels": labels}))
    assert message in problem


@pytest.mark.parametrize("command", ["detect", "write", "check"])
def test_init_stops_with_a_clear_message_where_there_is_no_flock(tmp_path, command):
    repo = make_repo(tmp_path, PYTHON)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "git").symlink_to(shutil.which("git"))
    res = subprocess.run([sys.executable, str(BIN / "factory-init"), command], cwd=repo, input="{}", capture_output=True,
                         text=True, env={**os.environ, "PATH": str(tools)})
    assert res.returncode == 1 and "runs on Linux" in res.stderr and "macOS is not supported" in res.stderr
    assert not (repo / ".factory").exists()


# ---- names from the repository are data, never shell syntax ---------------------------------------------


HOSTILE = ["a$(touch pwned)", "a;touch pwned", "a b|touch pwned", "a`touch pwned`", "a'\"&touch pwned"]


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_workspace_module_script_and_folder_names_stay_one_argument(tmp_path, name):
    out = detect.detect(make_repo(tmp_path, {
        "package.json": {"name": "r", "workspaces": ["packages/*"], "scripts": {"look" + name: "x", "screenshots": "y"}},
        "pnpm-lock.yaml": "",
        "packages/p/package.json": {"name": name, "scripts": {"test": "t"}},
    }))
    (target,) = out["proposal"]["targets"]
    assert shlex.split(target["command"]) == ["pnpm", "--filter", name, "test"]
    shot = out["proposal"]["screens"]["command"]
    assert shot is None or shlex.split(shot) == ["pnpm", "run", "screenshots"] or shlex.split(shot)[-1].startswith("look")
    assert len(shlex.split(shot)) == 3  # one script name, whatever it holds


@pytest.mark.parametrize("name", HOSTILE[:3])
def test_hostile_maven_gradle_and_folder_names_never_run(tmp_path, name):
    repo = make_repo(tmp_path, {
        "pom.xml": f"<project><modules><module>{name.replace('&', '')}</module></modules></project>",
        "gradle/build.gradle": "", "gradle/settings.gradle": f"include '{name.replace(chr(39), '')}'\n",
    })
    out = detect.detect(repo)
    for t in out["proposal"]["targets"]:
        parts = shlex.split(t["command"])
        assert not any(p in (";", "|", "&") for p in parts[:-1])
    # the dry check is the one place these commands run: nothing in the repository's names may create a file
    cfg = common.merge_config({"checks": {"full": {"commands": [
        {"name": t["name"], "command": t["command"]} for t in out["proposal"]["targets"]]}}})
    init_config.dry_check(repo, cfg, timeout_minutes=1)
    assert not list(repo.rglob("pwned")) and not list(tmp_path.rglob("pwned"))


def test_a_hostile_folder_name_is_quoted_in_cd(tmp_path):
    repo = make_repo(tmp_path, {"go$(touch pwned)/go.mod": "module a\n"})
    cmd = detect.detect(repo)["proposal"]["checks"]["unit"]
    assert shlex.split(cmd)[:2] == ["cd", "go$(touch pwned)"]


def test_init_suggests_auto_merge_and_what_to_hold_back(tmp_path):
    repo = make_repo(tmp_path, {
        ".github/workflows/ci.yml": "jobs: {}\n", "db/migrations/1.sql": "x", "services/identity/src/session/a.py": "x", "src/billing/é.py": "x",
        "src/orders/a.py": "x", "tests/auth/test_a.py": "x", "docs/security/a.md": "x", "Dockerfile": "x", "web/compose.dev.yaml": "x", ".agents/auth/a.md": "x"})
    out = detect.detect(repo)
    assert out["proposal"]["merge_auto"] is True
    assert out["proposal"]["held_paths"] == [".github/workflows/", "Dockerfile", "db/migrations/", "services/identity/", "src/billing/", "web/compose.dev.yaml"]
    assert "db/migrations/: database migrations" in out["evidence"]["held_paths"]
    cfg = init_config.config_from_answers(out["proposal"])
    assert cfg["merge"] == {"auto": True, "held_paths": out["proposal"]["held_paths"]} and common.problems(common.merge_config(cfg)) == []
    assert init_config.config_from_answers({"merge_auto": False, "held_paths": ["db/"]})["merge"] == {"auto": False, "held_paths": ["db/"]}


def test_a_project_with_nothing_to_hold_by_name_is_asked(tmp_path):
    out = detect.detect(make_repo(tmp_path, PYTHON))
    assert out["proposal"]["held_paths"] == [] and "ask which folders" in out["evidence"]["held_paths"][0]


def test_write_names_held_paths_that_match_no_file(tmp_path):
    repo = make_repo(tmp_path, {"src/auth/a.py": "x"})
    out = subprocess.run([sys.executable, str(BIN / "factory-init"), "write"], cwd=repo, capture_output=True, text=True,
                         input=json.dumps({"merge_auto": True, "held_paths": ["src/auth", "src/uath/", "db/"]}))
    assert json.loads(out.stdout)["held_paths_without_files"] == ["src/uath/", "db/"], out.stderr


def test_a_file_name_that_is_not_utf8_does_not_stop_init(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x"})
    open(os.path.join(os.fsencode(repo), b"caf\xe9.txt"), "w").close()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "latin1")
    run = lambda *a, stdin=None: subprocess.run([sys.executable, str(BIN / "factory-init"), *a], cwd=repo, capture_output=True, text=True, input=stdin)
    assert run("detect").returncode == 0
    out = run("write", stdin=json.dumps({"merge_auto": True, "held_paths": ["db/"]}))
    assert out.returncode == 0 and json.loads(out.stdout)["held_paths_without_files"] == ["db/"]
