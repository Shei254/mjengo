"""M6b: the second Claude account's worker (settings, fallback timer) and the retro add-on; and that off means unchanged."""

import json
import re

import pytest

import common
import retro as R
import taskqueue as Q
from common import Refused
from conftest import PLUGIN, git, spec_with
from test_task_cli import BANNED
from test_taskqueue import Clock, Env

SETTINGS = json.loads((PLUGIN / "examples" / "claude-worker-settings.json").read_text())["permissions"]


# ---- the worker's settings file -----------------------------------------------------------------------------------

def test_the_settings_never_ask_and_cannot_be_bypassed():
    assert SETTINGS["defaultMode"] == "dontAsk"
    assert SETTINGS["disableBypassPermissionsMode"] == "disable"


@pytest.mark.parametrize("rule", [
    "Bash(git push*)", "Bash(git -C * push*)", "Bash(git fetch*)", "Bash(git pull*)", "Bash(gh *)",
    "Bash(curl *)", "Bash(wget *)", "Bash(ssh *)", "Bash(scp *)", "Bash(rsync *)", "WebFetch", "WebSearch",
    "Bash(kill *)", "Bash(pkill *)", "Bash(killall *)", "Bash(systemctl *)", "Bash(sudo *)",
    "Bash(git reset --hard*)", "Bash(git worktree*)", "Bash(git checkout -b*)",
])
def test_the_settings_deny(rule):
    assert rule in SETTINGS["deny"]


@pytest.mark.parametrize("name", ["task.json", "brief.md", "composed.md"])
def test_the_settings_deny_editing_a_tasks_files(name):
    assert f"Edit(~/.local/state/mjengo/tasks/*/{name})" in SETTINGS["deny"]
    assert "Edit(~/.local/state/mjengo/tasks/ledger.jsonl)" in SETTINGS["deny"]
    assert "Edit(.factory/config.json)" in SETTINGS["deny"]


def test_the_settings_allow_only_the_queue_commands_task_worktrees_and_reading():
    allow = SETTINGS["allow"]
    bash = [r for r in allow if r.startswith("Bash(")]
    # the task tool is allowed by its full path only, with arguments
    assert "Bash(@PLUGIN@/bin/factory-task *)" in bash
    for rule in bash:
        body = rule[5:-1]
        assert not body.startswith("*") and body != "*", rule
        assert not re.match(r"(git push|gh|curl|wget|ssh|kill|pkill|sudo|rm|python|bash|sh|npm|pnpm)\b", body), rule
    edits = [r for r in allow if r.startswith(("Edit(", "Write("))]
    assert edits and all(
        re.fullmatch(r"Edit\((\.factory/worktrees/tasks/\*\*|~/\.local/state/mjengo/tasks/\*/report\.md)\)", r)
        for r in edits), edits
    assert {"Read", "Glob", "Grep"} <= set(allow)
    assert not set(allow) & set(SETTINGS["deny"])


WT = "@PROJECT@/.factory/worktrees/tasks/*"


@pytest.mark.parametrize("verb", ["add", "commit", "rm", "mv", "restore"])
def test_git_writes_are_allowed_only_inside_a_task_worktree(verb):
    assert f"Bash(git -C {WT} {verb} *)" in SETTINGS["allow"]
    assert f"Bash(git {verb} *)" in SETTINGS["deny"]  # a forgotten cd can't write to the project's own checkout
    assert f"Bash(git {verb} *)" not in SETTINGS["allow"]
    assert "Bash(git -C *..* *)" in SETTINGS["deny"]


def test_no_allowed_command_writes_with_git_outside_a_task_worktree_or_runs_arbitrary_code():
    for rule in SETTINGS["allow"]:
        if rule.startswith("Bash(git"):
            body = rule[5:-1]
            writes = re.match(r"git (-C \S+ )?(add|commit|rm|mv|restore|checkout|reset|merge|rebase|stash|branch|tag|apply|clean)( |\*|$)", body)
            assert not writes or body.startswith(f"git -C {WT} "), rule
        assert not rule.startswith(("Bash(timeout", "Bash(sed", "Bash(awk", "Bash(xargs", "Bash(env", "Bash(bash", "Bash(sh ")), rule


def test_nothing_the_settings_allow_is_one_of_the_denied_commands():
    for rule in SETTINGS["allow"]:
        assert not any(rule.startswith(f"Bash({c}") for c in ("git push", "git fetch", "gh", "curl", "ssh", "kill"))


def test_the_prompt_in_the_docs_is_the_prompt_file():
    docs = (PLUGIN / "docs" / "workers.md").read_text()
    prompt = (PLUGIN / "workers" / "claude-prompt.md").read_text().strip()
    assert prompt in docs
    assert "--harness claude" in prompt and "git push" in prompt  # it only claims claude tasks and never pushes


def test_the_setup_command_leaves_no_placeholder_behind():
    for name in ("examples/claude-worker-settings.json", "workers/claude-prompt.md"):
        text = (PLUGIN / name).read_text().replace("@PLUGIN@", "/opt/plugin").replace("@PROJECT@", "/work/project")
        assert "@" not in text, name  # only @PLUGIN@ and @PROJECT@ are placeholders


# ---- the fallback timer -------------------------------------------------------------------------------------------

@pytest.fixture
def env(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    clock = Clock()
    monkeypatch.setattr(Q, "now", clock.now)
    e = Env(project, clock)
    e.reload(sources=["claude", "opencode", "claude-account"])
    return e


def test_a_task_nobody_claims_is_unclaimed_after_the_minutes_and_taken(env):
    a = env.add("a", harness="claude")
    started = env.clock.now()
    assert Q.claude_wait_step(env.repo, a, 30, started) == (None, started)
    env.clock.minutes(29)
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] is None
    env.clock.minutes(2)
    line, _ = Q.claude_wait_step(env.repo, a, 30, started)
    assert line == f"UNCLAIMED {a}"
    assert Q.load(a)["state"] == "foreman"
    assert env.claim(harness="claude")["id"] is None  # no worker can take it now
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] == f"BACK {a} foreman"


def test_a_task_a_worker_handed_back_is_back(env):
    a = env.add("a", harness="claude")
    c = env.claim(by="acct2", harness="claude")
    assert c["id"] == a and c["model"] == "claude"
    started = env.clock.now()
    line, started = Q.claude_wait_step(env.repo, a, 30, started)
    assert line is None
    env.finish(c)
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] == f"BACK {a} done"
    Q.merged(a)
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] == f"BACK {a} merged"


def test_a_blocked_task_is_back_too(env):
    a = env.add("a", harness="claude")
    c = env.claim(harness="claude")
    env.finish(c, outcome="blocked", error="brief unclear")
    assert Q.claude_wait_step(env.repo, a, 30, env.clock.now())[0] == f"BACK {a} blocked"


def test_the_minutes_start_again_when_a_worker_holds_the_task_and_loses_it(env):
    a = env.add("a", harness="claude")
    started = env.clock.now()
    env.clock.minutes(10)
    c = env.claim(harness="claude")
    _, started = Q.claude_wait_step(env.repo, a, 30, started)  # claimed: the timer restarts here
    env.clock.minutes(25)  # the lease (20) runs out at 30 minutes in; the task is ready again at minute 30
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] is None
    assert Q.load(a)["state"] == "ready" and c["id"] == a
    env.clock.minutes(29)
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] is None
    env.clock.minutes(2)
    assert Q.claude_wait_step(env.repo, a, 30, started)[0] == f"UNCLAIMED {a}"


def test_a_task_waiting_for_an_earlier_one_does_not_run_down_the_timer(env):
    first = env.add("first", "src/s.py", harness="claude")
    second = env.add("second", "src/s.py", harness="claude")
    started = env.clock.now()
    env.clock.minutes(40)
    assert Q.claude_wait_step(env.repo, second, 30, started)[0] is None  # it waits for the first
    assert Q.claude_wait_step(env.repo, first, 30, started)[0] == f"UNCLAIMED {first}"


def test_only_a_claude_task_of_this_project_can_be_waited_for(env):
    a = env.add("a")  # opencode
    with pytest.raises(Refused, match="not for the claude harness"):
        Q.claude_wait_step(env.repo, a, 30, env.clock.now())
    with pytest.raises(Refused, match="belongs to another project"):
        Q.claude_wait_step(env.repo / "elsewhere", a, 30, env.clock.now())


def test_the_foremans_own_fallback_leaves_the_second_accounts_tasks_alone(env, project):
    a = env.add("a", harness="claude")
    b = env.add("b")
    env.clock.minutes(60)
    assert [t["id"] for t in Q.fallback(env.repo, "001-a", 30, skip_harness=("claude",))] == [b]
    assert {t["id"] for t in Q.fallback(env.repo, "001-a", 30)} == {a, b}


def run_task(project, *args):
    return project.run("factory-task", *args, env={"MJENGO_POLL_SECONDS": "0.05"})


def test_claude_wait_on_the_command_line(env, project, tmp_path):
    a = env.add("a", harness="claude")
    r = run_task(project, "claude-wait", a, "--minutes", "0")
    assert r.returncode == 0 and r.stdout.strip() == f"UNCLAIMED {a}", r.stderr
    r = run_task(project, "claude-wait", a, "--minutes", "0")
    assert r.stdout.strip() == f"BACK {a} foreman"
    # the foreman's fallback command leaves a second-account task alone, and lists an opencode one
    env.add("b", harness="claude")
    c = env.add("c")
    r = run_task(project, "fallback", "--job", "001-a", "--minutes", "0")
    assert [json.loads(l)["id"] for l in r.stdout.splitlines()] == [c]


def test_claude_wait_refuses_when_the_second_account_is_off(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.make_job("001-a", stage="build", spec=spec_with("src/a.py"))
    project.config(workers={"sources": ["claude", "opencode"]})
    r = run_task(project, "claude-wait", "x")
    assert r.returncode == 1 and "second account is off" in r.stderr


def test_without_the_second_account_the_foremans_fallback_takes_every_ready_task(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    clock = Clock()
    monkeypatch.setattr(Q, "now", clock.now)
    e = Env(project, clock)
    a = e.add("a", harness="claude")
    clock.minutes(31)
    assert [t["id"] for t in Q.fallback(e.repo, "001-a", 30)] == [a]
    r = run_task(project, "fallback", "--job", "001-a", "--minutes", "0")
    assert [json.loads(l)["id"] for l in r.stdout.splitlines()] == [a]


# ---- the retro: which inputs it reads ----------------------------------------------------------------------------

@pytest.fixture
def rp(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config(workers={"sources": ["claude", "opencode"]}, retro={"enabled": True})
    return project


def write_job_files(project, job):
    d = project.jobs / job
    (d / "round-1").mkdir(parents=True, exist_ok=True)
    (d / "round-2").mkdir(exist_ok=True)
    for name, text in (("round-1/checks.md", "GATE: FAIL\n"), ("round-1/checks.log", "boom\n"),
                       ("round-1/review-code.md", "VERDICT: CHANGES\n- fix\n"),
                       ("round-1/review-ux.md", "VERDICT: PASS\n"), ("round-2/checks.md", "GATE: PASS\n"),
                       ("round-2/full-checks.md", "PASS\n"), ("round-2/review-code.md", "VERDICT: PASS\n"),
                       ("build.md", "STATUS: READY\n"), ("decision.md", "APPROVE\n"), ("feedback-1.md", "more\n"),
                       ("notes.md", "not an input\n")):
        (d / name).write_text(text)


def test_the_retro_reads_the_jobs_files_its_tasks_ledger_and_numbers_only(rp, tmp_path):
    rp.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    rp.make_job("002-b", stage="build", spec=spec_with("src/b.py"))
    write_job_files(rp, "001-a")
    write_job_files(rp, "002-b")
    cfg = common.load_config(rp.path)
    brief = "do it\n"
    mine = Q.add(rp.path, cfg, "001-a", "mine", "my task", brief, ["src/a.py"])
    other = Q.add(rp.path, cfg, "002-b", "other", "other task", brief, ["src/b.py"])
    c = Q.claim(rp.path, cfg, "w1")
    Q.finish(c["id"], c["token"], "done", "report\n")
    Q.merged(c["id"])
    rp.make_job("001-a", stage="merged", worktree=False)  # the job has merged since
    got = R.inputs(rp.path, "001-a")
    paths = {f["path"].split("/001-a/")[1]: f["first_line"] for f in got["files"]}
    assert set(paths) == {"job.json", "round-1/checks.md", "round-1/checks.log", "round-1/review-code.md",
                          "round-2/checks.md", "round-2/full-checks.md", "build.md", "decision.md", "feedback-1.md"}
    assert paths["round-1/review-code.md"] == "VERDICT: CHANGES"  # a review that passed is not an input
    assert [t["id"] for t in got["tasks"]] == [mine] and other not in json.dumps(got["tasks"])
    assert {r["task"] for r in got["ledger"]} == {mine} and got["ledger"]
    assert got["metrics"] is None and got["changes"] == []


def test_the_retro_inputs_on_the_command_line_and_a_missing_job(rp):
    rp.make_job("001-a", stage="merged", worktree=False)
    r = rp.run("factory-retro", "inputs", "001-a")
    assert r.returncode == 0 and json.loads(r.stdout)["job"] == "001-a"
    r = rp.run("factory-retro", "inputs", "009-none")
    assert r.returncode == 1 and "no job" in r.stderr


def test_task_numbers_join_the_metrics_row_only_when_tasks_were_built(rp):
    rp.make_job("001-a", stage="build", worktree=False)
    rp.make_job("002-b", stage="merged", worktree=False, round=1, ended="2026-01-01T00:30:00Z")
    cfg = common.load_config(rp.path)
    Q.add(rp.path, cfg, "001-a", "x", "x", "b\n", ["src/x.py"])
    Q.add(rp.path, cfg, "001-a", "y", "y", "b\n", ["src/y.py"], harness="claude")
    c = Q.claim(rp.path, cfg, "w1")
    Q.finish(c["id"], c["token"], "done", "r\n")
    Q.merged(c["id"])
    rp.make_job("001-a", stage="merged", worktree=False, round=1, ended="2026-01-01T00:30:00Z")
    row = json.loads(rp.run("factory-metrics", "record", "001-a").stdout.strip().splitlines()[-1])
    assert row["tasks"] == 2 and row["rework_rate"] == 0.0 and row["claude_share"] == 0.5
    row = json.loads(rp.run("factory-metrics", "record", "002-b").stdout.strip().splitlines()[-1])
    assert "tasks" not in row and "claude_share" not in row


# ---- the retro: what it may change -------------------------------------------------------------------------------

CFG = common.merge_config({"protected_paths": [".factory/config.json", "ci/**"]})


@pytest.mark.parametrize("path", [".factory/workers/playbook.md", ".factory/workers/brief-template.md",
                                  ".factory/workers/ranking.json", ".factory/retro/changes.json"])
def test_the_retro_may_change_the_worker_texts_and_its_log(path):
    assert R.refused(CFG, [path], "", "") == []


@pytest.mark.parametrize("path", ["src/app.py", "tests/test_app.py", ".factory/config.json", "ci/build.yml", "agents/retro.md",
                                  "bin/factory-gate", "skills/factory/SKILL.md", "../x", "/etc/passwd", ".git/config",
                                  ".factory/jobs/001-a/job.json", ".factory/workers/../config.json", "README.md"])
def test_the_retro_may_not_change_code_tests_config_or_its_own_guardrails(path):
    assert [p for p, _ in R.refused(CFG, [path])] == [path]


def test_a_ranking_that_asks_for_more_is_a_draft():
    old = json.dumps({"models": [{"model": "a", "max_slots": 2}, {"model": "b", "max_slots": 1, "disabled": True, "easy_only": True}]})
    path = ".factory/workers/ranking.json"

    def why(new):
        return [w for _, w in R.refused(CFG, [path], old, json.dumps(new))]

    assert why({"models": [{"model": "b", "max_slots": 1, "disabled": True, "easy_only": True},
                           {"model": "a", "max_slots": 1}]}) == []  # reordered, fewer slots
    assert "more slots" in why({"models": [{"model": "a", "max_slots": 3}]})[0]
    assert "adds the model c" in why({"models": [{"model": "c"}]})[0]
    assert "enables b" in why({"models": [{"model": "b", "max_slots": 1, "easy_only": True}]})[0]
    assert "easy-only" in why({"models": [{"model": "b", "max_slots": 1, "disabled": True}]})[0]
    assert R.refused(CFG, [path], old, "not json")


def test_guard_judges_the_worktrees_real_changes(rp):
    base = rp.path
    (base / ".factory" / "workers").mkdir(parents=True)
    (base / ".factory" / "workers" / "playbook.md").write_text("rule\n")
    git(base, "add", "-A")
    git(base, "commit", "-q", "-m", "workers")
    git(base, "push", "-q", "origin", "main")
    git(base, "checkout", "-q", "-b", "factory/retro-001-a")
    (base / ".factory" / "workers" / "playbook.md").write_text("sharper rule\n")
    (base / ".factory" / "retro").mkdir()
    (base / ".factory" / "retro" / "changes.json").write_text("{}")
    git(base, "add", "-A")
    git(base, "commit", "-q", "-m", "retro")
    r = rp.run("factory-retro", "guard", "--base", "origin/main")
    got = json.loads(r.stdout)
    assert r.returncode == 0 and got["refused"] == [] and ".factory/workers/playbook.md" in got["changed"]
    (base / "src.py").write_text("x = 1\n")  # an untracked file of the project's code
    r = rp.run("factory-retro", "guard", "--base", "origin/main")
    assert r.returncode == 1 and json.loads(r.stdout)["refused"][0]["path"] == "src.py"


# ---- the retro: the revert rule ----------------------------------------------------------------------------------

def rows(project, *numbers):
    """Merged jobs with the given (rounds, findings) in order."""
    out = []
    for i, (rounds, findings) in enumerate(numbers, 1):
        out.append({"job": f"{i:03d}-j", "issue": i, "stage": "merged", "ended": f"2026-01-{i:02d}T00:00:00Z",
                    "rounds": rounds, "cost_usd": 1.0, "minutes": 10, "findings": findings})
    project.jobs.mkdir(parents=True, exist_ok=True)
    (project.jobs / "metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out))


PLAYBOOK = ".factory/workers/playbook.md"


def land(project, text="sharper\n", push=True):
    """A commit that changes the playbook; on main and pushed (it reached the base), or only on a side branch."""
    p = project.path
    side = None if push else "retro-side"
    if side:
        git(p, "checkout", "-q", "-b", side)
    (p / PLAYBOOK).parent.mkdir(parents=True, exist_ok=True)
    (p / PLAYBOOK).write_text(text)
    git(p, "add", PLAYBOOK)
    git(p, "commit", "-q", "-m", "retro change")
    sha = git(p, "rev-parse", "HEAD")
    if push:
        git(p, "push", "-q", "origin", "main")
    else:
        git(p, "checkout", "-q", "main")
    return sha


def log_change(project, topic="a", job="003-j", sha=None, **kw):
    return R.add_change(project.path, topic, job, [PLAYBOOK], "x", "rounds", "2026-01-02", commit=sha, **kw)


def test_a_change_waits_until_it_is_in_the_base_and_enough_jobs_merged_after_it_landed(rp):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    log_change(rp, sha=land(rp, push=False))  # its PR is still open
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "waiting" and "not in the base" in j["why"]
    assert "landed_after" not in R.load_changes(rp.path)[0]


def test_jobs_that_ran_before_the_change_reached_the_base_are_not_held_against_it(rp):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    sha = land(rp, push=False)
    log_change(rp, job="003-j", sha=sha)  # logged after 003-j, merged to the base only after three more jobs ran without it
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    assert R.judge(rp.path, 3)[0]["verdict"] == "waiting"
    git(rp.path, "merge", "-q", "--no-ff", "retro-side", "-m", "merge the retro PR")
    git(rp.path, "push", "-q", "origin", "main")
    [j] = R.judge(rp.path, 3)  # it landed after job 006-j: three more jobs must run with it
    assert j["verdict"] == "waiting" and "0 of 3" in j["why"]
    assert R.load_changes(rp.path)[0]["landed_after"] == "006-j"
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0), (3, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "kept"  # judged from job 006-j on: (3, 3, 3) against (3, 3, 3), not (1, 1, 1) against (3, 3, 3)


def test_a_squash_merged_change_counts_as_landed(rp):
    sha = land(rp, push=False)
    git(rp.path, "checkout", "-q", "main")
    git(rp.path, "merge", "-q", "--squash", "retro-side")
    git(rp.path, "commit", "-q", "-m", "squashed")
    git(rp.path, "push", "-q", "origin", "main")
    assert not R.git_ok(rp.path, "merge-base", "--is-ancestor", sha, "origin/main").returncode == 0
    log_change(rp, sha=sha)
    rows(rp, (1, 1.0))
    assert R.judge(rp.path, 3)[0]["why"] == "0 of 3 jobs since it landed"


def test_a_change_with_no_commit_or_one_nobody_has_is_not_judged(rp):
    log_change(rp, topic="a")
    log_change(rp, topic="b", sha="0" * 40)
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    assert [j["verdict"] for j in R.judge(rp.path, 3)] == ["waiting", "waiting"]


def test_a_change_whose_pr_was_closed_is_dropped_and_its_topic_stays_open(rp):
    log_change(rp, sha=land(rp, push=False))
    R.mark(rp.path, "c1", "dropped")
    assert R.judge(rp.path, 3) == []
    log_change(rp, topic="a")  # not banned: it never ran


def test_a_change_that_did_not_make_numbers_worse_is_kept(rp):
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0))
    log_change(rp, sha=land(rp))
    assert R.judge(rp.path, 3)[0]["why"] == "0 of 3 jobs since it landed"
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0), (1, 0.5), (2, 1.0), (2, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "kept" and j["worse"] == {}
    R.mark(rp.path, "c1", "kept")
    assert R.judge(rp.path, 3) == []  # no longer watched
    with pytest.raises(Refused, match="already kept"):
        R.mark(rp.path, "c1", "undone")


def test_a_change_the_numbers_got_worse_after_is_undone_and_never_proposed_again(rp):
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0))
    sha = land(rp, "shorter\n")
    log_change(rp, topic="shorter-brief", sha=sha)
    R.judge(rp.path, 3)  # sees it in the base after job 003-j
    rows(rp, (1, 1.0), (1, 1.0), (1, 1.0), (3, 1.0), (3, 1.0), (2, 1.0))
    [j] = R.judge(rp.path, 3)
    assert j["verdict"] == "undo" and j["worse"] == {"rounds": (1.0, 2.67)} and j["commit"] == sha
    R.mark(rp.path, "c1", "undone", {"rounds": [1.0, 2.67]})
    with pytest.raises(Refused, match="never propose it again"):
        R.add_change(rp.path, "shorter-brief", "006-j", [PLAYBOOK], "x", "rounds", "2026-01-09")
    R.add_change(rp.path, "another-topic", "006-j", [PLAYBOOK], "x", "rounds", "2026-01-09")
    assert [c["status"] for c in R.load_changes(rp.path)] == ["undone", "watching"]


def test_worse_means_more_than_ten_percent_on_a_listed_metric(rp):
    rows(rp, (10, 1.0), (10, 1.0))
    log_change(rp, job="002-j", sha=land(rp))
    R.judge(rp.path, 3)
    rows(rp, (10, 1.0), (10, 1.0), (11, 1.0), (11, 1.0), (11, 1.0))  # exactly 10% more is not worse
    assert R.judge(rp.path, 3)[0]["verdict"] == "kept"
    rows(rp, (10, 1.0), (10, 1.0), (11, 1.0), (11, 1.0), (12, 1.0))
    assert R.judge(rp.path, 3)[0]["verdict"] == "undo"


def test_the_log_is_kept_in_the_worktree_the_retro_works_in_not_the_main_checkout(rp, tmp_path):
    wt = tmp_path / "retro-wt"
    git(rp.path, "worktree", "add", "-q", "-b", "factory/retro-001-j", str(wt), "origin/main")
    r = rp.run("factory-retro", "add", "--topic", "t", "--job", "001-j", "--file", PLAYBOOK, "--cause", "c",
               "--metric", "rounds", "--commit", "abc", cwd=wt)
    assert r.returncode == 0, r.stderr
    assert (wt / ".factory" / "retro" / "changes.json").is_file()  # in the branch, to be committed with the change
    assert not (rp.path / ".factory" / "retro").exists()  # the main checkout stays clean
    git(wt, "add", ".factory/retro/changes.json")
    assert ".factory/retro/changes.json" in git(wt, "diff", "--cached", "--name-only")
    assert rp.run("factory-retro", "list", cwd=wt).stdout.count("\n") == 1
    assert rp.run("factory-retro", "list").stdout == ""  # the main checkout has no log of its own


def test_the_log_refuses_bad_entries(rp):
    for kw in ({"topic": "Bad Topic"}, {"metric": "luck"}, {"files": []}):
        args = {"topic": "ok", "job": "001-j", "files": ["f"], "cause": "c", "metric": "rounds", "date": "2026-01-01", **kw}
        with pytest.raises(Refused):
            R.add_change(rp.path, **args)
    R.add_change(rp.path, "ok", "001-j", ["f"], "c", "rounds", "2026-01-01")
    with pytest.raises(Refused, match="already being watched"):
        R.add_change(rp.path, "ok", "001-j", ["f"], "c", "rounds", "2026-01-01")


def test_the_retro_log_on_the_command_line(rp):
    r = rp.run("factory-retro", "add", "--topic", "t", "--job", "003-j", "--file", ".factory/workers/playbook.md",
               "--cause", "two tasks lacked the test command", "--metric", "rounds", "--commit", "abc")
    assert r.returncode == 0, r.stderr
    rows(rp, (2, 1.0), (2, 1.0), (2, 1.0), (2, 1.0))
    assert json.loads(rp.run("factory-retro", "judge").stdout)["verdict"] == "waiting"
    r = rp.run("factory-retro", "mark", "c1", "undone", "--numbers", "{\"rounds\": [1, 2]}")
    assert json.loads(r.stdout)["status"] == "undone"
    assert rp.run("factory-retro", "add", "--topic", "t", "--job", "001-j", "--file", "f", "--cause", "c",
                  "--metric", "rounds").returncode == 1
    assert (rp.path / ".factory" / "retro" / "changes.json").is_file()


# ---- everything off: nothing changes -----------------------------------------------------------------------------

def test_the_defaults_turn_all_of_it_off():
    cfg = common.merge_config({})
    assert cfg["workers"]["sources"] == ["claude"] and cfg["retro"]["enabled"] is False
    assert not Q.enabled(cfg) and not R.enabled(cfg)


def test_with_everything_off_the_commands_refuse_and_write_nothing(project, tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("MJENGO_STATE", str(state))
    project.config()
    project.make_job("001-a", stage="merged", worktree=False)
    before = sorted(p.name for p in (project.path / ".factory").rglob("*"))
    for args in (("factory-retro", "inputs", "001-a"), ("factory-retro", "judge"), ("factory-retro", "list"),
                 ("factory-retro", "guard"), ("factory-task", "claude-wait", "x"), ("factory-task", "fallback", "--job", "001-a")):
        r = project.run(*args)
        assert r.returncode == 1 and ("off" in r.stderr), (args, r.stderr)
    assert sorted(p.name for p in (project.path / ".factory").rglob("*")) == before
    assert not state.exists()
    assert not (project.path / ".factory" / "retro").exists()


def test_with_everything_off_a_metrics_row_is_what_it_was(project, tmp_path, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(tmp_path / "state"))
    project.config()
    project.make_job("001-a", stage="merged", worktree=False, round=2, cost_usd=1.5, ended="2026-01-01T00:30:00Z")
    row = json.loads(project.run("factory-metrics", "record", "001-a").stdout.strip().splitlines()[-1])
    assert set(row) == {"job", "issue", "stage", "ended", "rounds", "cost_usd", "minutes", "findings"}


def test_init_records_the_retro_and_the_second_account_only_on_a_yes():
    import init_config
    base = {"base_branch": "main"}
    assert "retro" not in init_config.config_from_answers({**base, "retro": False})
    cfg = init_config.config_from_answers({**base, "retro": True, "workers": ["claude", "opencode", "claude-account"]})
    assert cfg["retro"] == {"enabled": True} and cfg["workers"]["sources"] == ["claude", "opencode", "claude-account"]
    assert init_config.validate(cfg) == []


def test_the_skill_runs_a_retro_and_the_second_account_only_when_the_settings_say_so():
    skill = (PLUGIN / "skills" / "factory" / "SKILL.md").read_text()
    assert "With `retro.enabled` true" in skill and "With the setting off,\nno retro runs" in skill
    assert "Without `claude-account` the foreman never replies `CLAUDE`" in skill


# ---- the files say nothing about a project, a person, a tool or a machine ----------------------------------------

NEW_FILES = ["lib/retro.py", "bin/factory-retro", "agents/retro.md", "docs/retro.md", "docs/workers.md",
             "docs/adr/0019-retro-edits-only-its-own-texts.md", "docs/adr/0020-second-account-fallback-is-the-orchestrators.md",
             "examples/claude-worker-settings.json", "workers/claude-prompt.md"]


@pytest.mark.parametrize("name", NEW_FILES)
def test_the_m6b_files_name_no_project_person_tool_or_machine(name):
    text = (PLUGIN / name).read_text()
    banned = BANNED
    assert not banned.search(text), banned.search(text).group(0)
