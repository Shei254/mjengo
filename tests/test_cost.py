"""What a job cost: read from Claude Code's transcripts, and never shown as less than it was."""

import json

import pytest

import common


@pytest.fixture
def costs(load, project, tmp_path, monkeypatch):
    """costs((model, usage), ...) → the job module and a job whose one agent sent those messages."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"})
    mod = load("factory-job", project)

    def _costs(*messages, job_id="001-a"):
        job = project.make_job(job_id, stage="merged", worktree=False, ended="2026-01-01T00:30:00Z")
        d = mod.transcripts_dir() / "session" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "user", "message": {"content": f"Job folder: {mod.job_dir(job_id)}/."}}]
        lines += [{"type": "assistant", "message": {"id": f"m{i}", "model": m, "usage": u}} for i, (m, u) in enumerate(messages)]
        (d / f"agent-{job_id}.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        return mod, job

    return _costs


@pytest.mark.parametrize("model, dollars", [
    ("claude-opus-5-6", 24.0), ("claude-opus-5-5", 24.0), ("claude-sonnet-5-6", 12.0), ("claude-sonnet-5-5", 12.0),
])
def test_the_models_the_agents_run_on_have_prices(costs, model, dollars):
    mod, job = costs((model, {"input_tokens": 1_000_000, "output_tokens": 1_000_000}))
    assert mod.cost_usd(job) == dollars and job["unpriced_models"] == []


def test_a_long_prompt_is_priced_at_the_long_rate_with_its_cache_counted_in(costs):
    short, long = {"input_tokens": 100_000}, {"input_tokens": 50_000, "cache_read_input_tokens": 950_000}
    mod, job = costs(("claude-haiku-5-5", short))
    assert mod.cost_usd(job) == 0.01
    mod, job = costs(("claude-haiku-5-5", long), job_id="002-b")
    assert mod.cost_usd(job) == round(0.05 * 0.50 + 0.95 * 0.05, 2)


def test_a_model_with_no_price_makes_the_cost_unknown_not_small(costs, capsys):
    mod, job = costs(("claude-opus-5-6", {"output_tokens": 1_000_000}), ("claude-next-9", {"output_tokens": 5}))
    assert mod.cost_usd(job) is None and job["unpriced_models"] == ["claude-next-9"]
    costs(("claude-opus-5-6", {"output_tokens": 1_000_000}), job_id="002-b")
    mod.cmd_summary([])
    out = capsys.readouterr().out
    assert "unknown" in out.splitlines()[1] and "$20.00" in out.splitlines()[2]
    assert "total $20.00" in out and "without 1 job(s) of unknown cost" in out and "no price for claude-next-9" in out


def test_a_look_from_another_login_keeps_the_recorded_cost(costs, project, tmp_path, monkeypatch, capsys):
    mod, job = costs(("claude-opus-5-6", {"output_tokens": 1_000_000}))
    mod.save(mod.sync(mod.load("001-a")))
    assert project.job("001-a")["cost_usd"] == 20.0
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "another-login"))
    mod.cmd_summary([])
    assert "$20.00" in capsys.readouterr().out.splitlines()[1]
    mod.save(mod.sync(mod.load("001-a")))
    assert project.job("001-a")["cost_usd"] == 20.0


def test_a_look_that_finds_only_some_of_the_transcripts_keeps_the_higher_cost(costs):
    mod, job = costs(("claude-opus-5-6", {"output_tokens": 100_000}))
    assert mod.cost_usd({**job, "cost_usd": 20.0}) == 20.0 and mod.cost_usd({**job, "cost_usd": 1.0}) == 2.0


def test_a_job_with_no_transcripts_and_no_recorded_cost_is_unknown_not_free(load, project, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"})
    mod = load("factory-job", project)
    project.make_job("001-a", stage="merged", worktree=False, ended="2026-01-01T00:30:00Z")
    project.make_job("002-b", stage="intake", worktree=False)
    mod.cmd_summary([])
    out = capsys.readouterr().out
    assert "unknown" in out.splitlines()[1] and "$0.00" in out.splitlines()[2]  # no agent has run at intake yet
    assert "no transcripts to price from" in out and "no price for" not in out


def test_a_projects_own_price_for_one_model_leaves_the_others_alone():
    cfg = common.merge_config({"prices_usd_per_mtok": {"claude-opus-5-6": {"input": 9.0}}})
    prices = cfg["prices_usd_per_mtok"]
    assert prices["claude-opus-5-6"]["input"] == 9.0 and prices["claude-opus-5-5"]["input"] == 4.0
