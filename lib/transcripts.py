"""Claude Code's transcripts of a job's agents: what each cost, on which model, and when it was at work.

Claude Code writes each subagent's messages, with model and token usage, to
<config>/projects/<project>/<session>/subagents/agent-<id>.jsonl. Every factory prompt starts with a header that holds
`Job folder: <path>/`, which ties a transcript to its job across sessions. Beside it agent-<id>.meta.json names the agent. That file is
Claude Code's own and may change, so nothing here needs it: without it a pass is only called "agent".
"""

import json
import os
import re
import time
from pathlib import Path

import common

OPEN_SECONDS = 45 * 60  # an agent without an end that has been silent this long is taken for dead
FOLDER = re.compile(r"Job folder: (.+?)/\.(?:\s|$)")
ROUND = re.compile(r"\b(?:[Rr]ound|Final round:) (\d+)")


def folder(repo):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    return config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))


def text_of(entry):
    content = entry["message"]["content"]
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content if isinstance(b, dict))


def prompt(transcript):
    """The agent's prompt: the first user message, which attachments may precede. Leaves the open transcript just after it."""
    entry = next((e for e in map(json.loads, iter(transcript.readline, "")) if e["type"] == "user"), None)
    return text_of(entry) if entry else ""


def usage(lines):
    """{message id: (model, token usage)} of the assistant messages; a message written in several lines counts once."""
    out = {}
    for line in lines:
        entry = json.loads(line)
        msg = entry.get("message")
        if entry.get("type") == "assistant" and isinstance(msg, dict) and msg.get("usage"):
            out[msg["id"]] = (msg["model"], msg["usage"])
    return out


def tokens(u):
    return (u.get("input_tokens", 0) + u.get("output_tokens", 0)
            + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0))


def price(messages, prices):
    """(dollars, the models with no price) for usage()'s messages. With a model missing, the dollars leave its messages out."""
    total, unpriced = 0.0, set()
    for model, u in messages.values():
        if tokens(u) == 0:
            continue
        if model not in prices:
            unpriced.add(model)
            continue
        p = prices[model]
        if p.get("long") and tokens(u) - u.get("output_tokens", 0) > p["long"]["above"]:
            p = p["long"]
        write_1h = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0)
        write_5m = u.get("cache_creation_input_tokens", 0) - write_1h
        total += (u.get("input_tokens", 0) * p["input"]
                  + u.get("output_tokens", 0) * p["output"]
                  + write_5m * p["cache_write_5m"]
                  + write_1h * p["cache_write_1h"]
                  + u.get("cache_read_input_tokens", 0) * p["cache_read"]) / 1e6
    return total, unpriced


def job_usage(repo, job_folder):
    """usage() of every subagent whose prompt names this job's folder, one after the other."""
    needle = f"Job folder: {job_folder}/"
    for path in folder(repo).glob("*/subagents/agent-*.jsonl"):
        with path.open() as f:
            if needle in prompt(f):
                yield usage(f)


# ---- for the dashboard: every agent's pass, read again only when its transcript grew -----------------------------


def model_name(model):
    """"claude-opus-5-6" as "Opus 5.6"; any other model by its own name, without the provider in front."""
    m = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?", model or "")
    if m:
        return f"{m.group(1).capitalize()} {m.group(2)}" + (f".{m.group(3)}" if m.group(3) else "")
    return (model or "").split("/")[-1] or None


def seconds(entry):
    return common.epoch(entry.get("timestamp"))


def work_spans(entries):
    """[[from, to]] of when the agent was at work: it stops at the end of a turn and starts at the next message to it."""
    spans, ended = [], True
    for e in entries:
        at = seconds(e)
        if at is None or e.get("type") not in ("user", "assistant"):
            continue
        if ended:
            if e["type"] != "user":  # the closing message can be written in more than one line
                if spans:
                    spans[-1][1] = max(spans[-1][1], at)
                continue
            spans.append([at, at])
            ended = False
        spans[-1][1] = max(spans[-1][1], at)
        if e["type"] == "assistant" and e["message"].get("stop_reason") == "end_turn":
            ended = True
    return spans, ended


def read_pass(path, prices, jobs):
    """One agent's pass, or None when it isn't one for a job in the folder `jobs`: {"folder", "agent", "model", "round", "spans",
    "ended", "last", "cost", "tokens", "unpriced"}."""
    with path.open() as f:
        asked = prompt(f)
        named = FOLDER.search(asked)
        if not named or Path(named.group(1)).parent != jobs or not Path(named.group(1)).is_dir():
            return None
        f.seek(0)
        entries, messages = [], {}
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue  # the last line of a transcript that is being written
            if e.get("type") in ("user", "assistant") and isinstance(e.get("message"), dict):
                entries.append(e)
                if e["type"] == "assistant" and e["message"].get("usage"):
                    messages[e["message"]["id"]] = (e["message"]["model"], e["message"]["usage"])
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text())
    except (OSError, ValueError):
        meta = {}
    spans, ended = work_spans(entries)
    used = {}
    for model, u in messages.values():
        used[model] = used.get(model, 0) + tokens(u)
    model = max(used, key=used.get) if used else None
    cost, unpriced = price(messages, prices)
    rounds = ROUND.findall(asked)
    return {"folder": named.group(1), "agent": str(meta.get("agentType") or "agent").split(":")[-1], "model": model_name(model),
            "round": int(rounds[-1]) if rounds else None, "spans": spans,
            "ended": ended or bool(meta.get("finished") or meta.get("stoppedByUser")),
            "last": spans[-1][1] if spans else None, "cost": cost, "tokens": sum(used.values()), "unpriced": sorted(unpriced)}


class Passes:
    """Every agent's pass for the jobs in one folder, by job id. A transcript is read again only when its file changed."""

    def __init__(self, repo, jobs, prices):
        self.repo, self.jobs, self.prices, self._seen = repo, Path(jobs), prices, {}

    def by_job(self):
        out, seen = {}, {}
        for path in folder(self.repo).glob("*/subagents/agent-*.jsonl"):
            try:
                st = path.stat()
                key = (st.st_mtime_ns, st.st_size)
                old = self._seen.get(path)
                seen[path] = old if old and old[0] == key else (key, read_pass(path, self.prices, self.jobs))
            except (OSError, ValueError, KeyError, TypeError):
                continue  # not a transcript this version can read: the page goes without it
            p = seen[path][1]
            if p and p["spans"]:
                live = not p["ended"] and time.time() - p["last"] < OPEN_SECONDS
                out.setdefault(Path(p["folder"]).name, []).append({**p, "live": live})
        self._seen = seen
        for passes in out.values():
            passes.sort(key=lambda p: p["spans"][0][0])
        return out
