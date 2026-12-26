"""When each agent was at work and what it cost, read from Claude Code's transcripts for the dashboard."""

import json
import os
import time

import pytest

import common
import transcripts

NOW = int(time.time())


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture
def passes(project, tmp_path, monkeypatch):
    """write(name, job, [(kind, seconds ago, ...)]) adds a transcript; the fixture is (write, Passes)."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    d = transcripts.folder(project.path) / "session" / "subagents"
    d.mkdir(parents=True)

    def write(name, job, said, meta=None, round=1):
        (project.jobs / job).mkdir(parents=True, exist_ok=True)
        lines = [{"type": "user", "timestamp": stamp(NOW - said[0][1]), "message": {"content": f"Job: {job}. Job folder: {project.jobs / job}/. Round {round}."}}]
        for i, (kind, ago, *end) in enumerate(said[1:]):
            msg = {"content": "x"} if kind == "user" else {"id": f"{name}{i}", "model": "claude-opus-5-6", "usage": {"output_tokens": 100_000},
                                                          "content": [], "stop_reason": end[0] if end else None}
            lines.append({"type": kind, "timestamp": stamp(NOW - ago), "message": msg})
        path = d / f"agent-{name}.jsonl"
        path.write_text("".join(json.dumps(l) + "\n" for l in lines))
        if meta:
            path.with_suffix(".meta.json").write_text(json.dumps(meta))
        return path

    return write, transcripts.Passes(project.path, project.jobs, common.load_config(project.path, validate=False)["prices_usd_per_mtok"])


def test_an_agent_that_is_sent_another_message_worked_twice_and_the_wait_between_does_not_count(passes):
    write, p = passes
    write("a", "001-a", [("user", 900), ("assistant", 800, "end_turn"), ("user", 200), ("assistant", 100, "end_turn")], {"agentType": "mjengo:builder"})
    [one] = p.by_job()["001-a"]
    assert [b - a for a, b in one["spans"]] == [100, 100] and not one["live"]
    assert (one["agent"], one["model"], one["round"], one["cost"]) == ("builder", "Opus 5.6", 1, 4.0)


def test_an_agent_is_live_until_it_ends_was_stopped_or_has_long_been_silent(passes):
    write, p = passes
    write("a", "001-a", [("user", 60), ("assistant", 30)])
    write("b", "002-b", [("user", 60), ("assistant", 30)], {"agentType": "mjengo:intake", "stoppedByUser": True})
    write("c", "003-c", [("user", 9000), ("assistant", 8000)])
    assert {j: x[0]["live"] for j, x in p.by_job().items()} == {"001-a": True, "002-b": False, "003-c": False}


def test_a_growing_or_broken_transcript_is_read_as_far_as_it_goes(passes):
    write, p = passes
    path = write("a", "001-a", [("user", 60), ("assistant", 50)])
    assert p.by_job()["001-a"][0]["tokens"] == 100_000
    with path.open("a") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": stamp(NOW - 5), "message": {"id": "z", "model": "claude-opus-5-6", "usage": {"output_tokens": 1}, "content": []}}) + "\n{\"type\": \"assi")
    assert p.by_job()["001-a"][0]["tokens"] == 100_001
    path.with_name("agent-b.jsonl").write_text("not json\n")
    assert list(p.by_job()) == ["001-a"]


def test_other_projects_and_unchanged_transcripts_are_not_read_again(passes, project, monkeypatch):
    write, p = passes
    write("a", "001-a", [("user", 60), ("assistant", 50, "end_turn")])
    foreign = write("b", "002-b", [("user", 60), ("assistant", 50)])
    foreign.write_text(foreign.read_text().replace(str(project.jobs), "/elsewhere/.factory/jobs"))
    assert list(p.by_job()) == ["001-a"]
    monkeypatch.setattr(transcripts, "read_pass", lambda *a: pytest.fail("read again"))
    assert list(p.by_job()) == ["001-a"]


@pytest.mark.parametrize("model, name", [("claude-opus-5-6", "Opus 5.6"), ("claude-haiku-5-5-20260101", "Haiku 5.5"), ("claude-fable-5", "Fable 5"),
                                         ("opencode/deepseek-v4.1-flash", "deepseek-v4.1-flash"), (None, None)])
def test_a_model_is_called_what_people_call_it(model, name):
    assert transcripts.model_name(model) == name
