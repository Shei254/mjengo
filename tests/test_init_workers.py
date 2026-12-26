"""`/factory init`'s Workers round: what opencode offers, what happens to the code it is sent, and the files a yes writes."""

import json
import os
import shlex
import subprocess
import sys

import pytest

import common
import init_workers as W
import taskqueue as Q
from conftest import BIN, PLUGIN, git

MODELS = ["opencode/big-pickle", "opencode/deepseek-v4.1-flash-free", "opencode-go/deepseek-v4.1-flash",
          "opencode-go/muse-ember-1.1", "opencode/brand-new-free", "anthropic/claude-sonnet-5-6"]
FREE, GO = "opencode/deepseek-v4.1-flash-free", "opencode-go/deepseek-v4.1-flash"


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "my.app"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / ".factory").mkdir()
    (path / ".factory" / "config.json").write_text(json.dumps({"concurrency": 3, "merge": {"auto": False}}))
    return path


@pytest.fixture
def opencode(tmp_path, monkeypatch):
    """A stand-in for opencode on the PATH; it records how it was called."""
    tools = tmp_path / "tools"
    tools.mkdir()

    def make(models=MODELS, fail=None):
        lines = "\n".join(models)
        (tools / "opencode").write_text(
            "#!/bin/sh\n"
            f"echo \"$*\" >> {shlex.quote(str(tmp_path / 'calls'))}\n"
            "case \"$*\" in *--version*) echo 2.5.1; exit 0;; esac\n"
            + (f"echo {shlex.quote(fail)} >&2; exit 1\n" if fail else f"cat <<'EOF'\n{lines}\nEOF\n"))
        (tools / "opencode").chmod(0o755)
        return tmp_path / "calls"

    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    return make


def no_opencode(monkeypatch, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "git").symlink_to("/usr/bin/git")
    monkeypatch.setenv("PATH", str(empty))


def cli(repo, *args, stdin=None):
    return subprocess.run([sys.executable, str(BIN / "factory-init"), *args], cwd=repo, input=stdin, capture_output=True, text=True)


# ---- what there is to choose from ------------------------------------------------------------------------------


def test_the_models_come_with_what_happens_to_the_code_safest_first(repo, opencode):
    calls = opencode()
    out = W.survey(repo)
    assert out["version"] == "2.5.1" and out["error"] is None
    kinds = {m["model"]: m["data"] for m in out["models"]}
    assert kinds == {FREE: "not kept", GO: "not kept", "opencode-go/muse-ember-1.1": "kept", "opencode/big-pickle": "may train",
                     "opencode/brand-new-free": "unknown", "anthropic/claude-sonnet-5-6": "unknown"}
    assert [m["data"] for m in out["models"]] == ["not kept", "not kept", "kept", "unknown", "unknown", "may train"]
    assert all(m["note"] for m in out["models"])
    assert out["data_checked"] and all(p.startswith("https://opencode.ai/") for p in out["data_pages"])
    assert "models --standalone" in calls.read_text()  # else opencode leaves a background server running


def test_a_model_the_notes_do_not_know_is_never_called_safe():
    for model in ("opencode/some-new-model", "opencode-go/some-new-model", "ollama/qwen", "opencode/deepseek-v9"):
        assert W.data_note(model)[0] == "unknown"


def test_no_opencode_is_an_answer_not_an_error(repo, monkeypatch, tmp_path):
    no_opencode(monkeypatch, tmp_path)
    out = W.survey(repo)
    assert out["opencode"] is None and out["models"] == [] and "not installed" in out["error"]


def test_an_opencode_that_cannot_list_its_models_says_why(repo, opencode):
    opencode(fail="unknown flag: --standalone")
    out = W.survey(repo)
    assert out["models"] == [] and "unknown flag" in out["error"]


def test_ignored_files_that_look_like_secrets_are_named_and_never_opened(repo, opencode):
    opencode()
    (repo / ".gitignore").write_text("*.json\n*.pem\n.env*\nsecrets/\nnode_modules/\nnotes.txt\n")
    for name in ("push-credentials.json", "a.pem", ".env", "tsconfig.json", "notes.txt", "node_modules/x/key.pem", "secrets/x"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("TOPSECRET")
    (repo / "a.pem").chmod(0)
    out = W.survey(repo)
    assert out["secrets"] == ["a.pem", "push-credentials.json", "secrets/"]  # .env is always blocked, so it is not asked about
    assert "TOPSECRET" not in json.dumps(out)


def test_jobs_that_already_build_are_named(repo, opencode):
    opencode()
    for job, stage in (("001-a", "merged"), ("002-b", "build"), ("003-c", "awaiting-merge")):
        d = repo / ".factory" / "jobs" / job
        d.mkdir(parents=True)
        (d / "job.json").write_text(json.dumps({"id": job, "stage": stage}))
    assert W.survey(repo)["unfinished_jobs"] == ["002-b (build)", "003-c (awaiting-merge)"]


# ---- what a yes writes -----------------------------------------------------------------------------------------


def test_a_yes_turns_the_queue_on_and_the_rest_of_the_config_stays(repo, opencode):
    opencode()
    out = W.add(repo, {"models": [{"model": FREE, "slots": 1}, {"model": GO}]})
    raw = json.loads((repo / ".factory" / "config.json").read_text())
    assert raw["concurrency"] == 3 and raw["merge"] == {"auto": False}
    assert raw["workers"] == {"sources": ["claude", "opencode"]}
    assert raw["protected_paths"] == [".factory/config.json", ".factory/workers/"]
    cfg = common.load_config(repo)
    ranking = [m for m in Q.load_ranking(repo, cfg) if m["model"] != "default"]
    assert [(m["model"], m["max_slots"]) for m in ranking] == [(FREE, 1), (GO, 3)]
    oc = json.loads((repo / ".factory" / "workers" / "opencode.json").read_text())
    assert {m["agent"]: m["model"] for m in ranking} == {k: a["model"] for k, a in oc["agent"].items()}
    assert oc["model"] == oc["small_model"] == GO  # the session that hands out the work: the model with the most places
    assert "provider-a" not in json.dumps(oc) and "_doc" not in oc
    assert sorted(out["written"]) == [".factory/config.json", ".factory/workers/opencode.json", ".factory/workers/ranking.json",
                                      ".factory/workers/start.sh"]


def test_the_settings_a_project_already_has_are_kept(repo, opencode):
    opencode()
    (repo / ".factory" / "config.json").write_text(json.dumps(
        {"workers": {"lease_minutes": 45}, "protected_paths": [".factory/config.json", "scripts/x.sh"],
         "agent_notes": {"builder": "Prüfe → alles"}}, ensure_ascii=False))
    W.add(repo, {"models": [{"model": GO}]})
    text = (repo / ".factory" / "config.json").read_text()
    raw = json.loads(text)
    assert "Prüfe → alles" in text  # not \\u escapes: the diff shows only what changed
    assert raw["workers"] == {"lease_minutes": 45, "sources": ["claude", "opencode"]}
    assert raw["protected_paths"] == [".factory/config.json", "scripts/x.sh", ".factory/workers/"]


def test_workers_are_kept_from_pushing_from_secrets_and_from_the_rest_of_the_disk(repo, opencode):
    opencode()
    W.add(repo, {"models": [{"model": GO}], "secrets": ["config/push-credentials.json", "secrets/"]})
    p = json.loads((repo / ".factory" / "workers" / "opencode.json").read_text())["permission"]
    # opencode lets the last matching rule win, so the order is part of the rule
    assert list(p["bash"])[0] == "*" and p["bash"]["*"] == "allow" and list(p["read"])[0] == "*"
    for rule in ("git push*", "gh *", "* .env*", "*/.env*", "*<.env*", "*push-credentials.json*", "*secrets/*"):
        assert p["bash"][rule] == "deny"
    assert p["read"]["*.env"] == p["read"]["*.env.*"] == "deny" and p["read"]["*.env.example"] == "allow"
    assert list(p["read"]).index("*.env.example") > list(p["read"]).index("*.env.*")
    assert p["read"]["*push-credentials.json"] == p["read"]["*secrets/*"] == "deny"
    assert p["external_directory"] == {"*": "deny", "~/.local/state/mjengo/*": "allow"}
    assert p["webfetch"] == p["websearch"] == "deny"  # opencode allows both unless told not to


@pytest.mark.parametrize("answers, message", [
    ({"models": []}, "at least one model"),
    ({}, "at least one model"),
    ({"models": [{"model": "opencode-go/not-there"}]}, "does not list"),
    ({"models": [{"model": "x; touch pwned"}]}, "does not list"),
    ({"models": [{"model": GO}, {"model": GO}]}, "twice"),
    ({"models": [{"model": GO, "slots": 0}]}, "slots"),
    ({"models": [{"model": GO, "slots": True}]}, "slots"),
    ({"models": [{"model": GO}], "secrets": ["*"]}, "secret"),
    ({"models": [{"model": GO}], "secrets": ["a\nb.json"]}, "secret"),
    ({"models": [{"model": GO}], "secrets": "x.json"}, "secret"),
])
def test_wrong_answers_write_nothing(repo, opencode, answers, message):
    opencode()
    before = (repo / ".factory" / "config.json").read_text()
    with pytest.raises(common.Refused, match=message):
        W.add(repo, answers)
    assert (repo / ".factory" / "config.json").read_text() == before
    assert not (repo / ".factory" / "workers").exists()


def test_files_that_are_there_are_replaced_only_with_force(repo, opencode):
    opencode()
    d = repo / ".factory" / "workers"
    d.mkdir()
    (d / "ranking.json").write_text("mine")
    before = (repo / ".factory" / "config.json").read_text()
    with pytest.raises(common.Refused, match="ranking.json.*--force"):
        W.add(repo, {"models": [{"model": GO}]})
    assert (d / "ranking.json").read_text() == "mine" and not (d / "opencode.json").exists()
    assert (repo / ".factory" / "config.json").read_text() == before
    W.add(repo, {"models": [{"model": GO}]}, force=True)
    assert GO in (d / "ranking.json").read_text()


def test_it_needs_a_config_and_an_opencode(repo, opencode, monkeypatch, tmp_path):
    opencode()
    (repo / ".factory" / "config.json").unlink()
    with pytest.raises(common.Refused, match="config.json"):
        W.add(repo, {"models": [{"model": GO}]})
    (repo / ".factory" / "config.json").write_text("{}")
    no_opencode(monkeypatch, tmp_path)
    with pytest.raises(common.Refused, match="not installed"):
        W.add(repo, {"models": [{"model": GO}]})


# ---- the start script ------------------------------------------------------------------------------------------


def test_the_start_script_starts_opencode_with_the_projects_workers(repo, opencode, tmp_path):
    opencode()
    out = W.add(repo, {"models": [{"model": GO}]})
    script = repo / ".factory" / "workers" / "start.sh"
    assert os.access(script, os.X_OK)
    assert shlex.split(out["start"]) == [str(script), str(common.plugin_root())]
    tmux = shlex.split(out["start_in_tmux"])
    assert tmux[:4] == ["tmux", "new", "-s", "my-app-workers"] and shlex.split(tmux[4]) == shlex.split(out["start"])
    (tmp_path / "tools" / "opencode").write_text(
        '#!/bin/sh\nprintf "%s\\n" "$PWD" "$FACTORY_REPO" "$FACTORY_TASK" "$OPENCODE_DISABLE_CLAUDE_CODE" "$1" "$2" "$3" "$4" "$5"\n'
        'printf "%s" "$OPENCODE_CONFIG_CONTENT" > "$SEEN"\n')
    seen = tmp_path / "seen"
    res = subprocess.run(shlex.split(out["start"]), cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "SEEN": str(seen), "MJENGO_STATE": str(tmp_path / "state")})
    assert res.returncode == 0, res.stderr
    # the model is given on the command line too: opencode's window can start on another one than the config's
    assert res.stdout.splitlines() == [str(repo), str(repo), str(PLUGIN / "bin" / "factory-task"), "1", "mini", "--standalone",
                                       "--model", GO, "--prompt"]
    assert json.loads(seen.read_text())["model"] == GO


def test_the_start_script_asks_for_the_plugin_folder(repo, opencode):
    opencode()
    W.add(repo, {"models": [{"model": GO}]})
    res = subprocess.run([str(repo / ".factory" / "workers" / "start.sh")], capture_output=True, text=True)
    assert res.returncode != 0 and "mjengo plugin" in res.stderr


# ---- the command -----------------------------------------------------------------------------------------------


def test_the_cli_surveys_then_adds(repo, opencode):
    opencode()
    seen = cli(repo, "workers")
    assert seen.returncode == 0, seen.stderr
    assert json.loads(seen.stdout)["models"][0]["data"] == "not kept"
    assert not (repo / ".factory" / "workers").exists()
    added = cli(repo, "workers-add", stdin=json.dumps({"models": [{"model": FREE}]}))
    assert added.returncode == 0, added.stderr
    assert "start.sh" in json.loads(added.stdout)["start"]
    again = cli(repo, "workers-add", stdin=json.dumps({"models": [{"model": FREE}]}))
    assert again.returncode == 1 and "--force" in again.stderr


def test_the_skill_asks_and_no_is_the_default():
    skill = (PLUGIN / "skills" / "factory" / "SKILL.md").read_text()
    init = skill[skill.index("## /factory init"):skill.index("## /factory <anything>")]
    assert "**Workers**" in init and "factory-init workers" in init and "factory-init workers-add" in init
    assert "default no" in init[init.index("**Workers**"):]
