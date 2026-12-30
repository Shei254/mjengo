"""Why jobs lose rounds and stop: one line per event in .factory/jobs/causes.jsonl, and which causes came back in another job (ADR 0027).

factory-job writes an event when a check fails, a reviewer asks for changes, a job stops for a person, gets feedback, or ends. An event is never
changed: a name or a verdict given later is a line of its own ("on": the event's id), laid over it when the file is read.

Failed runs match by facts: the test, the suite with its kind of failure, the host's check. Findings, feedback and why the approver stopped a job are
prose, so an agent gives them a name from the project's list of causes (factory-causes). Two jobs with one cause make it a repeated one. Events read from jobs older than this record
("source": "import") are background: alone they repeat nothing.
"""

import fcntl
import json
import re
import time
from pathlib import Path

FILE = "causes.jsonl"
VERDICTS = ("intermittent", "broken", "timeout", "job")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+){0,9}\Z")
LABEL = {"intermittent": "fails now and then", "broken": "was already broken on the base", "timeout": "runs out of time"}


def add(jobs, *lines, file=FILE):
    path = Path(jobs) / file
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        whole = "" if not text or text.endswith("\n") else "\n"  # a line that was cut off stays alone
        f.write(whole + "".join(json.dumps(l) + "\n" for l in lines))


def read(jobs, file=FILE):
    """Every event once, oldest first, with what was said of it later."""
    try:
        text = (Path(jobs) / file).read_text()
    except OSError:
        return []
    events, later = {}, []
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if "on" in e:
            later.append(e)
        elif "id" in e:
            events.setdefault(e["id"], e)
    for l in later:
        if l["on"] in events:
            events[l["on"]] = {**events[l["on"]], **{k: v for k, v in l.items() if k != "on"}}
    return sorted(events.values(), key=lambda e: e["at"])


# ---- the events ----------------------------------------------------------------------------------------------------


def slug(text):
    return "-".join(re.findall(r"[a-z0-9]+", str(text).lower()))[:60] or "x"


def event(job, kind, where, tail="", source="script", at=None, **more):
    return {"id": ".".join(str(p) for p in (job["id"], job["round"], where, kind, tail) if p != ""), "at": at or time.time(), "job": job["id"],
            "issue": job["issue"], "round": job["round"], "kind": kind, "where": where, "source": source, "name": None, **more}


def failure(job, where, suite, verdict, tests, why="", lost_round=None, **kw):
    """A suite that failed. A failure that isn't the job's costs it no round."""
    return event(job, "failure", where, slug(suite) + (f".{verdict}" if verdict else ""), suite=suite, verdict=verdict, tests=tests, why=why,
                 lost_round=verdict in ("job", None) if lost_round is None else lost_round, **kw)


def finding(job, reviewer, found, **kw):
    return event(job, "finding", "review", reviewer, reviewer=reviewer, text="\n".join(found), lost_round=True, **kw)


def stop(job, where, why, said=""):
    """A job that stopped for a person. `said` is the approver's own `name: why it came to this` (agents/approver.md); what doesn't read so names nothing."""
    name, _, reason = " ".join(said.split()).partition(":")
    named = {"name": name, "why": reason.strip()[:500]} if NAME.match(name) and reason.strip() else {}
    return event(job, "stop", where, text=why[:2000], **named)


def host_checks(job, why, **kw):
    """The required checks a merge's report lists as `- name: link`."""
    return [event(job, "failure", "host", slug(name), suite=name, verdict=None, tests=[], why="", lost_round=True, **kw)
            for name in re.findall(r"^- (.+?): \S+$", why, re.M)]


# ---- what belongs together -----------------------------------------------------------------------------------------


def keys(e):
    if e["kind"] == "failure" and e["where"] == "host":
        found = [f"check:{e['suite']}"]
    elif e["kind"] == "failure":
        # A suite that fails because of what jobs did to it says nothing about the suite.
        found = [f"test:{t}" for t in e["tests"]] + ([f"suite:{e['suite']}:{e['verdict']}"] if e["verdict"] in LABEL else [])
    else:
        found = []
    return found + ([f"named:{e['name']}"] if e.get("name") else [])


def label(key):
    kind, _, rest = key.partition(":")
    if kind == "suite":
        suite, _, verdict = rest.rpartition(":")
        return f"{suite} {LABEL[verdict]}"
    if kind == "check":
        return f"{rest} fails on the pull request"
    return rest.replace("-", " ") if kind == "named" else rest


def grouped(events):
    """[{"key", "label", "kind", "jobs", "times", "rounds_lost", "last", "verdicts", "tests", "why", "repeats", "background"}], the most widespread first."""
    groups = {}
    for e in events:
        for k in keys(e):
            groups.setdefault(k, []).append(e)
    out = []
    for key, es in groups.items():
        jobs = list(dict.fromkeys(e["job"] for e in es))
        checked = any(e["source"] != "import" for e in es)
        out.append({"key": key, "label": label(key), "kind": key.partition(":")[0], "jobs": jobs, "issues": {e["job"]: e["issue"] for e in es},
                    "times": len(es), "rounds_lost": len({(e["job"], e["round"]) for e in es if e.get("lost_round")}),
                    "last": max(e["at"] for e in es), "verdicts": sorted({e["verdict"] for e in es if e.get("verdict")}),
                    "tests": sorted({t for e in es for t in e.get("tests") or []}) if not key.startswith("test:") else [],
                    "why": list(dict.fromkeys(e["why"] for e in es if e.get("why"))), "repeats": len(jobs) > 1 and checked, "background": not checked})
    return sorted(out, key=lambda g: (-len(g["jobs"]), -g["rounds_lost"], -g["last"]))


def names(events):
    """{name: the jobs it was given in}: the project's list of named causes."""
    out = {}
    for e in events:
        if e.get("name"):
            out.setdefault(e["name"], set()).add(e["job"])
    return {k: sorted(v) for k, v in sorted(out.items())}


def unnamed(events, job=None):
    """What only a reader can name: findings, feedback, failures that are the job's own, and why the approver stopped it."""
    return [e for e in events if not e.get("name") and (job is None or e["job"] == job)
            and (e["kind"] in ("finding", "feedback") or (e["kind"] == "stop" and e["where"] == "approve") or (e["kind"] == "failure" and e["where"] != "host" and e["verdict"] == "job"))]


def summary(jobs):
    """What the dashboard's Causes view shows."""
    events = read(jobs)
    return {"at": time.time(), "causes": grouped(events), "unnamed": len(unnamed(events)), "unjudged": sum(
        e["kind"] == "failure" and e["where"] not in ("host", "gate") and not e["verdict"] for e in events),
        "jobs": len({e["job"] for e in events}), "ended": sum(e["kind"] == "ended" for e in events),
        "lost": len({(e["job"], e["round"]) for e in events if e.get("lost_round")}),
        "spared": len({(e["job"], e["round"]) for e in events if e["kind"] == "failure" and e["verdict"] == "intermittent" and not e["lost_round"]})}
