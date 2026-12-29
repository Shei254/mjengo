"""Tests that run on other machines, for the dashboard: on mjengo's own hosts, from the slots lib/scheduler.py hands out, and those of a project's own
remote runner, from the command in `dashboard.remote_runs` (docs/config.md, "Tests that run on other machines").

Each run is shown in the shape lib/testqueue.py gives a run on this machine, with "host" besides.
"""

import json
import math
import os
import selectors
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

import common
import scheduler
import testqueue
import testruns

SECONDS = 10          # how long the command may take
MOST = 2_000_000      # and how many bytes it may print
STALE = 60            # an answer older than this says nothing about now
STATES = ("waiting", "running", "done")


# ---- mjengo's own hosts ----------------------------------------------------------------------------------------------


def _named(about, cfg):
    return about.get("what") or (testqueue.named(about["command"], cfg) if about.get("command") else None) or about.get("who") or "a run"


def _job(about, repo, jobs):
    return testqueue.job_in(str(about.get("cwd") or "") + "/", common.worktrees_dir(repo), jobs)


def on_hosts(repo, cfg, jobs):
    """What runs on mjengo's hosts and what waits for them. A waiting run takes the first free slot, so it can name several hosts."""
    out = []
    for r in scheduler.runs():
        job = _job(r, repo, jobs)
        out.append({"host": " or ".join(r.get("hosts") or ["a host"]), "project": r.get("project") or "another project", "what": _named(r, cfg), "job": job,
                    "kind": "job" if job else "other", "since": r["since"], "running": r["running"]})
    return out


_read = {}  # {path: ((mtime, size), its lines)}


def host_history(repo, cfg, jobs):
    """The runs on mjengo's hosts that ended, oldest first, in the shape of testruns.history() with "host" and "job"."""
    path = scheduler.state_dir() / "runs.jsonl"
    try:
        stat = path.stat()
        mark = (stat.st_mtime_ns, stat.st_size)
        if _read.get(path, (None,))[0] != mark:
            rows = []
            for line in path.read_text(errors="replace").splitlines():
                try:
                    r = json.loads(line)
                    rows.append({**r, "ended": r["started"] + r["seconds"]})
                except (ValueError, KeyError, TypeError):
                    continue  # cut short by a full disk, say
            _read[path] = (mark, sorted(rows, key=lambda r: r["ended"]))
    except OSError:
        return []
    return [{"host": r["host"], "project": r["project"], "what": _named(r, cfg), "command": r.get("command") or "", "started": r["started"],
             "seconds": r["seconds"], "waited": 0, "exit": r["exit"], "job": _job(r, repo, jobs)} for r in _read[path][1]]


# ---- a project's own remote runner -------------------------------------------------------------------------------------


def _output(command, cwd, seconds):
    """(exit code, what it printed, its errors). Refused when it takes too long or prints too much; it is killed then, with all it started. A program it
    leaves behind that keeps its output open, as ssh does, isn't waited for."""
    end = time.monotonic() + seconds
    proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    found = {proc.stdout: b"", proc.stderr: b""}
    try:
        with selectors.DefaultSelector() as sel:
            for pipe in found:
                sel.register(pipe, selectors.EVENT_READ)
            while sel.get_map():
                over = proc.poll() is not None  # asked before reading: what it printed last is still read
                ready = sel.select(0 if over else 0.1)
                for key, _ in ready:
                    data = os.read(key.fd, 65536)
                    found[key.fileobj] += data
                    if not data:
                        sel.unregister(key.fileobj)
                if sum(map(len, found.values())) > MOST:
                    raise common.Refused(f"it printed more than {MOST // 1_000_000} MB")
                if time.monotonic() > end:
                    raise common.Refused(f"it gave no answer within {seconds:g} seconds")
                if over and not ready:
                    break
        try:
            code = proc.wait(max(0.0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise common.Refused(f"it gave no answer within {seconds:g} seconds")
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()
    return code, found[proc.stdout].decode(errors="replace"), found[proc.stderr].decode(errors="replace")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _when(value):
    """Seconds since 1970 of a time given like that or as ISO 8601; without an offset it is this machine's time."""
    if _number(value):
        return float(value)
    if not isinstance(value, str):
        raise ValueError
    return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()


def _run(raw, project, ids):
    """One run as the command prints it, checked. Raises ValueError with what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError("is not an object")
    for key in ("host", "name"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"has no {key}")
    if raw.get("state") not in STATES:
        raise ValueError(f"has no state of {', '.join(STATES)}")
    done, started = raw["state"] == "done", raw.get("started")
    try:
        started = None if started is None and raw["state"] == "waiting" else _when(started)
    except (ValueError, OverflowError):
        raise ValueError("has no start time that can be read")
    if done and not (_number(raw.get("seconds")) and raw["seconds"] >= 0):
        raise ValueError("is done but doesn't say how many seconds it took")
    if done and (not isinstance(raw.get("exit"), int) or isinstance(raw["exit"], bool)):
        raise ValueError("is done but has no exit code")
    job = ids.get(str(raw["job"]).lstrip("#")) if raw.get("job") is not None else None
    where = raw["project"].strip()[:80] if isinstance(raw.get("project"), str) and raw["project"].strip() else project
    return {"host": raw["host"].strip()[:80], "project": where, "what": " ".join(raw["name"].split())[:120], "job": job, "state": raw["state"], "started": started,
            "seconds": int(raw["seconds"]) if done else None, "exit": raw["exit"] if done else None}


def read(text, project, jobs):
    """(runs, what is wrong or None) of what the command printed. `jobs` is {id: job.json}: a run names its job by id or by issue number."""
    try:
        rows = json.loads(text)
    except (ValueError, RecursionError):
        raise common.Refused("it didn't print JSON" if text.strip() else "it printed nothing")
    if not isinstance(rows, list):
        raise common.Refused("it must print a JSON list of runs")
    ids, runs, wrong = {**{str(j.get("issue")): i for i, j in jobs.items()}, **{i: i for i in jobs}}, [], []
    for n, raw in enumerate(rows, 1):
        try:
            runs.append(_run(raw, project, ids))
        except ValueError as e:
            wrong.append(f"run {n} {e}")
    return runs, f"{len(wrong)} of its {len(rows)} runs can't be read: {wrong[0]}" if wrong else None


def ask(command, cwd, jobs, seconds=SECONDS):
    """What the project's own command says: {"at", "runs", "trouble": a sentence or None}. It never raises for what the command does."""
    def answer(runs, trouble):
        return {"at": time.time(), "runs": runs, "trouble": trouble and f"The command in dashboard.remote_runs: {trouble}."}

    if not isinstance(command, str) or not command.strip():
        return answer([], None if command is None else "it must be a command, written as text")
    try:
        code, out, err = _output(command, cwd, seconds)
        if code:
            said = err.strip().splitlines()[-1].strip()[:200].rstrip(".") if err.strip() else ""
            raise common.Refused(f"it failed with exit {code}" + (f" ({said})" if said else ""))
        return answer(*read(out, Path(cwd).name, jobs))
    except common.Refused as e:
        return answer([], str(e))
    except OSError as e:
        return answer([], f"it can't be started ({e.strerror})")


# ---- both together ---------------------------------------------------------------------------------------------------


def asked_history(asked):
    return sorted(({"host": r["host"], "project": r["project"], "what": r["what"], "command": "", "started": r["started"], "seconds": r["seconds"], "waited": 0,
                    "exit": r["exit"], "job": r["job"]} for r in asked.get("runs", ()) if r["state"] == "done"), key=lambda r: r["started"] + r["seconds"])


def now(repo, cfg, jobs, asked):
    """{"runs": what runs or waits on other machines, those that run first, "trouble"}. `asked` is ask()'s answer, or {"loading": true}. A run is slow
    against earlier runs of the same name on the same machine. How busy it is there isn't known, so nothing is said of it."""
    fresh = time.time() - asked.get("at", 0) < STALE
    runs = on_hosts(repo, cfg, jobs) + [
        {"host": r["host"], "project": r["project"], "what": r["what"], "job": r["job"], "kind": "job" if r["job"] else "other", "since": r["started"],
         "running": r["state"] == "running"} for r in asked.get("runs", ()) if fresh and r["state"] != "done"]
    kinds = testruns.by_kind(host_history(repo, cfg, jobs) + asked_history(asked))
    for r in runs:
        r["usual"] = kinds.get(testruns.kind_of(r))
        r["slow"] = r["running"] and testruns.slow(time.time() - r["since"], r["usual"])
    trouble = f"What the project's own command runs could not be read: {asked['error']}." if asked.get("error") else asked.get("trouble") if fresh else None
    return {"runs": sorted(runs, key=lambda r: (not r["running"], r["host"], r["since"] or 0)), "trouble": trouble}
