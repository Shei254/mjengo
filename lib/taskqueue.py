"""The task queue of the worker add-ons (docs/workers.md, ADR 0018).

Off unless .factory/config.json lists a worker source besides "claude". A foreman splits a job into small tasks and puts
them here; workers (in an opencode session) claim them one at a time and hand the result back.
Nothing here starts a worker.

State is plain files under ~/.local/state/mjengo/tasks ($MJENGO_STATE overrides the folder above it):
  queue.lock           every change takes an flock on it, so two workers never claim one task
  <id>/task.json       the task: state, claim, tries, history (written whole, atomically, under the lock)
  <id>/brief.md        the brief as the foreman wrote it; the worker is given a composed copy, composed.md
  <id>/report.md       what the worker sent back
  ledger.jsonl         one row per attempt (task, model, tokens when known, duration, outcome) and per verdict

States: ready, claimed, done, blocked, foreman (taken by the foreman after no worker came), merged, cancelled.
Every text that reaches a file name, a path or a command (task ids, titles, allowed paths, worker names) is checked
or cleaned here; a brief is only ever stored and read as text.
"""

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

import checks
import common
import envsetup
import scheduler
import testqueue
from common import Refused

STATES = {"ready", "claimed", "done", "blocked", "foreman", "merged", "cancelled"}
FAILED = {"failed", "lapsed", "rework", "blocked"}  # an attempt that did not end well
HARNESSES = {"opencode"}
MAX_BRIEF = 256 * 1024
MAX_RESULT = 256 * 1024
ID_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,95}\Z")
JOB_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\Z")
WORKER_RE = re.compile(r"[A-Za-z0-9._-]{1,40}\Z")
TOKEN_RE = re.compile(r"[a-z0-9]{8,64}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
BEAT_SECONDS = 60          # how often setup renews the lease while it installs
SETUP_MINUTES = 30         # each command of setup, once it has its turn in the test queue
PLACEHOLDERS = ("id", "worktree", "branch", "base", "base_sha", "report", "task_tool", "by", "token")


def now():
    """Seconds since the epoch. Tests replace this to move time."""
    return time.time()


def stamp(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts if ts is not None else now()))


# ---- where things live, and the lock ---------------------------------------------------------------------------

def root():
    return scheduler.state_dir() / "tasks"


class Locked:
    """Held for the whole of one change to the queue. flock is dropped by the kernel when the process ends."""

    def __enter__(self):
        root().mkdir(parents=True, exist_ok=True)
        self.f = open(root() / "queue.lock", "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.f.close()


def enabled(cfg):
    return bool(set(cfg["workers"]["sources"]) - {"claude"})


def require_enabled(cfg):
    if not enabled(cfg):
        raise Refused('the task queue is off: list "opencode" in workers.sources of '
                      ".factory/config.json (docs/workers.md)")


def task_dir(tid):
    if not isinstance(tid, str) or not ID_RE.match(tid):
        raise Refused(f"{tid!r} is not a task id")
    return root() / tid


def load(tid):
    p = task_dir(tid) / "task.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        raise Refused(f"no task {tid}")


def save(t):
    d = task_dir(t["id"])
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".task.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(t, indent=1))
    os.replace(tmp, d / "task.json")


def all_tasks(repo=None):
    out = []
    try:
        names = sorted(p.name for p in root().iterdir() if p.is_dir())
    except OSError:
        return out
    for n in names:
        try:
            t = json.loads((root() / n / "task.json").read_text())
        except (OSError, ValueError):
            continue
        if repo is None or t.get("repo") == str(repo):
            out.append(t)
    out.sort(key=lambda t: t.get("seq", 0))
    return out


def hist(t, state, by, note=""):
    t.setdefault("history", []).append({"at": stamp(), "state": state, "by": by, "note": note})
    t["state"] = state
    if state == "ready":
        t["ready_at"] = now()
    if state in ("merged", "cancelled"):
        t["ended_at"] = now()


# ---- cleaning what comes from outside ---------------------------------------------------------------------------

def slug(text, limit=40):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:limit].strip("-")
    if not s:
        raise Refused(f"{text!r} leaves no letters or digits for a task name")
    return s


def line(text, limit=120):
    return re.sub(r"\s+", " ", CONTROL.sub(" ", str(text))).strip()[:limit]


def worker_name(by):
    if not isinstance(by, str) or not WORKER_RE.match(by):
        raise Refused(f"worker name {by!r} must be 1 to 40 letters, digits, dots, dashes or underscores")
    return by


def clean_path(p, protected=()):
    """An allowed path or glob: relative to the project, inside it, never in .git, never a protected path."""
    if not isinstance(p, str) or not p or len(p) > 300:
        raise Refused(f"path {str(p)[:40]!r}: must be 1 to 300 characters")
    if CONTROL.search(p) or "\\" in p:
        raise Refused(f"path {p!r}: control characters and backslashes are not allowed")
    q = p[2:] if p.startswith("./") else p
    if q.startswith(("/", "-", "~")) or re.match(r"^[A-Za-z]:", q):
        raise Refused(f"path {p!r}: must be relative to the project and must not start with - or ~")
    parts = q.split("/")
    if ".." in parts or "" in parts[:-1]:
        raise Refused(f"path {p!r}: no .. and no empty parts")
    if parts[0] == ".git":
        raise Refused(f"path {p!r}: .git is never a task's to change")
    if common.path_matches(q, protected):
        raise Refused(f"path {p!r} is protected (protected_paths)")
    return q


def literal_prefix(p):
    m = re.search(r"[*?]", p)
    return p[:m.start()] if m else p


def overlap(a, b):
    """Could one file match both patterns? Conservative: two globs overlap when one's literal start holds the other's."""
    if a == b:
        return True
    for x, y in ((a, b), (b, a)):
        if x.endswith("/") and y.startswith(x):
            return True
        if common.glob(y, x):
            return True
    wild = [p for p in (a, b) if re.search(r"[*?]", p)]
    if len(wild) == 2:
        pa, pb = literal_prefix(a), literal_prefix(b)
        return pa.startswith(pb) or pb.startswith(pa)
    return False


def norm_failure(s):
    """The same failure whatever its timings, ids and line numbers: what the repeat guard compares."""
    s = CONTROL.sub(" ", str(s or "")).lower()
    s = re.sub(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", "#", s)  # hashes: hex with a digit and a letter
    s = re.sub(r"\d{4}-\d\d-\d\d[t ]\d\d:\d\d(:\d\d(\.\d+)?)?z?", "#", s)  # timestamps
    s = re.sub(r"\d+(\.\d+)?\s*(ms|msec|seconds?|secs?|s|minutes?|mins?)\b", "#", s)  # durations
    s = re.sub(r"\bline \d+|:\d+(:\d+)?\b", lambda m: "line #" if m.group(0).startswith("line") else ":#", s)  # positions
    return re.sub(r"\s+", " ", s).strip()[:300]


def read_text(path_or_dash, limit, what, stdin=None):
    if path_or_dash == "-":
        text = stdin if stdin is not None else __import__("sys").stdin.read()
    else:
        try:
            raw = Path(path_or_dash).read_bytes()
        except OSError as e:
            raise Refused(f"can't read the {what} {path_or_dash}: {e.strerror}")
        if len(raw) > limit:
            raise Refused(f"the {what} is over {limit // 1024} KiB")
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            raise Refused(f"the {what} is not UTF-8 text")
    if len(text.encode()) > limit:
        raise Refused(f"the {what} is over {limit // 1024} KiB")
    if "\x00" in text:
        raise Refused(f"the {what} holds a NUL byte")
    if not text.strip():
        raise Refused(f"the {what} is empty")
    return text


# ---- the project's side: jobs, the ranking, the settings -------------------------------------------------------

def job_stage(repo, job):
    try:
        return json.loads((common.jobs_dir(repo) / job / "job.json").read_text()).get("stage")
    except (OSError, ValueError):
        return None


def job_caught_up_at(repo, job):
    """When the job caught up with the base (recorded by factory-job), or 0."""
    try:
        v = json.loads((common.jobs_dir(repo) / job / "job.json").read_text()).get("caught_up_at")
    except (OSError, ValueError):
        return 0
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def repo_key(repo):
    return hashlib.sha1(str(Path(repo).resolve()).encode()).hexdigest()[:4]


def limits(cfg):
    w = cfg["workers"]
    return {"lease_minutes": w["lease_minutes"], "max_minutes": w["max_minutes"], "max_attempts": w["max_attempts"],
            "same_failure_limit": w["same_failure_limit"], "fallback_minutes": w["fallback_minutes"]}


def load_ranking(repo, cfg):
    """The project's models, best first: .factory/workers/ranking.json, or one default model per harness."""
    path = common.state_dir(repo) / "workers" / "ranking.json"
    slots = cfg["workers"]["default_slots"]
    models = []
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise Refused(f"{path} is not valid JSON: {e}")
        listed = data.get("models") if isinstance(data, dict) else None
        if not isinstance(listed, list):
            raise Refused(f'{path} must be {{"models": [{{"model": ..., "max_slots": ...}}, ...]}}, best model first')
        for i, m in enumerate(listed):
            ok = (isinstance(m, dict) and isinstance(m.get("model"), str) and m["model"].strip()
                  and m.get("harness", "opencode") in HARNESSES
                  and isinstance(m.get("max_slots", slots), int) and not isinstance(m.get("max_slots", slots), bool)
                  and 0 <= m.get("max_slots", slots) <= 64 and (m.get("agent") is None or isinstance(m["agent"], str)))
            if not ok:
                raise Refused(f"{path}: entry {i + 1} needs model (text), harness (opencode), max_slots (0 to 64)")
            models.append({"model": m["model"].strip(), "harness": m.get("harness", "opencode"),
                           "agent": m.get("agent"), "max_slots": m.get("max_slots", slots),
                           "easy_only": bool(m.get("easy_only")), "disabled": bool(m.get("disabled"))})
        if len({m["model"] for m in models}) != len(models):
            raise Refused(f"{path}: a model is listed twice")
    for h in sorted(HARNESSES):
        if not any(m["harness"] == h for m in models):
            models.append({"model": "default", "harness": h, "agent": None,
                           "max_slots": slots, "easy_only": False, "disabled": False})
    return models


# ---- the ledger --------------------------------------------------------------------------------------------------

def ledger_path():
    return root() / "ledger.jsonl"


def ledger_rows(limit=3000):
    try:
        lines = ledger_path().read_text().splitlines()[-limit:]
    except OSError:
        return []
    rows = []
    for l in lines:
        try:
            r = json.loads(l)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


def ledger_add(**row):
    root().mkdir(parents=True, exist_ok=True)
    row = {"at": stamp(), "ts": now(), **row}
    with open(ledger_path(), "a") as f:
        f.write(json.dumps(row) + "\n")


def streak(rows, key, value):
    """How many bad outcomes in a row the most recent rows of one model (or worker) have, and when the last was."""
    n, last = 0, 0
    for r in reversed(rows):
        if r.get(key) != value:
            continue
        o = r.get("outcome")
        if r.get("kind") == "verdict":
            if o == "accepted":
                break
            n, last = n + 1, last or r["ts"]
        elif o in ("failed", "lapsed", "blocked"):
            n, last = n + 1, last or r["ts"]
        elif o == "released":
            continue
    return n, last


def effective_slots(m, rows):
    """A model that keeps failing gets fewer tasks at once: one slot fewer per failure in a row, never below one."""
    if m["max_slots"] <= 0:
        return 0
    n, _ = streak(rows, "model", m["model"])
    return max(1, m["max_slots"] - n)


def paused(model, rows, minutes):
    """A model whose last attempt hit a rate limit rests for a few minutes."""
    for r in reversed(rows):
        if r.get("model") == model and r.get("kind") == "attempt":
            return r.get("outcome") == "rate-limited" and now() - r["ts"] < minutes * 60
    return False


def worker_cooldown(rows, by):
    """Seconds a worker that failed three or more times in a row must wait: 1 min, doubling, at most 30."""
    n, last = streak(rows, "worker", by)
    if n < 3:
        return 0
    return max(0, min(1800, 60 * 2 ** (n - 3)) - (now() - last))


# ---- ordering ----------------------------------------------------------------------------------------------------

def cancel_job(repo, job):
    """Cancel every unfinished task of a job that has ended, so no worker starts one."""
    with Locked():
        for t in all_tasks(repo):
            if t["job"] == job and not terminal(t):
                t.update(claimed_by=None, token=None, lease_until=None)
                hist(t, "cancelled", "factory-job", f"job {job} ended")
                save(t)


def terminal(t):
    return t["state"] in ("merged", "cancelled")


def waiting_on(t, tasks):
    """Why a ready task can't be claimed yet: [(kind, what)], empty when it can.
    after: a task it names is not merged. file: an earlier task of the same job allows a path this one allows, so they
    run in order. job: another job holds the files it touches (hold_for) and has not ended."""
    by_id = {x["id"]: x for x in tasks}
    out = []
    for d in t.get("after") or []:
        x = by_id.get(d)
        if x is not None and not terminal(x):
            out.append(("after", d))
    named = set(t.get("after") or [])
    for x in tasks:
        if x["id"] == t["id"] or x.get("repo") != t.get("repo") or x.get("job") != t.get("job") or x["id"] in named:
            continue
        if x.get("seq", 0) < t.get("seq", 0) and not terminal(x) and any(
                overlap(a, b) for a in t["allowed"] for b in x["allowed"]):
            out.append(("file", x["id"]))
    hold = t.get("hold_for")
    if job_stage(t["repo"], t["job"]) in ("merged", "rejected", None):
        out.append(("job-ended", t["job"]))
    if hold and (job_stage(t["repo"], t["job"]) == "queued"
                 or (common.jobs_dir(t["repo"]) / t["job"] / "catch-up-conflict.md").exists()):
        # Held for the waiting job's own sake: until it has caught up with the base the holding job changed, which is
        # when it leaves queued, or, after a conflict, when the foreman reports it resolved. Then the hold is over,
        # whatever the holding job is doing.
        out.append(("job", hold) if job_stage(t["repo"], hold) not in ("merged", "rejected", None) else ("catch-up", t["job"]))
    return out


def claimable_since(t, tasks):
    """When the task could first have been claimed: its last ready time, or when the last thing it waited for ended."""
    since = t.get("ready_at") or t.get("created") or 0
    by_id = {x["id"]: x for x in tasks}
    for x in list(map(by_id.get, t.get("after") or [])) + [
            x for x in tasks if x.get("job") == t.get("job") and x.get("repo") == t.get("repo")
            and x.get("seq", 0) < t.get("seq", 0) and any(overlap(a, b) for a in t["allowed"] for b in x["allowed"])]:
        if x is not None and x.get("ended_at"):
            since = max(since, x["ended_at"])
    if t.get("hold_for"):
        since = max(since, job_caught_up_at(t["repo"], t["job"]))
    return since


# ---- adding ------------------------------------------------------------------------------------------------------

def require_states(brief):
    """A worker builds no state its brief leaves out, so a brief lists them. That the list is there is all a script can check."""
    found = re.search(r"^## States[ \t\r]*\n(.*?)(?=^## |\Z)", brief, re.M | re.S)
    said = re.sub(r"<!--.*?-->", "", found.group(1), flags=re.S).strip() if found else ""
    if not said:
        raise Refused("the brief has no `## States`: list each state that what the task changes can be in, and what happens there "
                      "(empty, failed, the last one removed, open beside another form), or `None: <why>`")
    if re.fullmatch(r"[\W_]*none[\W_]*", said, re.I):
        raise Refused("`## States` says None without a reason: write `None: <why nothing this task changes has more than one state>`")


def add(repo, cfg, job, name, title, brief, allowed, allow_delete=(), after=(), easy=False, harness="opencode",
        hold_for=None, by="foreman", no_install=False):
    """Put a task on the queue and return its id. The brief is text; it is stored, never run."""
    require_enabled(cfg)
    repo = Path(repo).resolve()
    if not isinstance(job, str) or not JOB_RE.match(job):
        raise Refused(f"{job!r} is not a job id")
    if job_stage(repo, job) in (None, "merged", "rejected"):
        raise Refused(f"job {job} is {job_stage(repo, job) or 'missing'}: no tasks for it")
    if harness not in HARNESSES:
        raise Refused(f"harness must be one of {', '.join(sorted(HARNESSES))}")
    if hold_for is not None and (not JOB_RE.match(str(hold_for)) or hold_for == job):
        raise Refused(f"{hold_for!r} is not another job's id")
    protected = cfg["protected_paths"]
    allowed = [clean_path(p, protected) for p in allowed]
    allow_delete = [clean_path(p.split(":", 1)[0], protected) for p in allow_delete]
    if not allowed:
        raise Refused("a task needs at least one allowed path (--allow)")
    if not isinstance(brief, str) or not brief.strip() or "\x00" in brief or len(brief.encode()) > MAX_BRIEF:
        raise Refused(f"the brief must be text of at most {MAX_BRIEF // 1024} KiB")
    require_states(brief)
    title = line(title)
    if not title:
        raise Refused("a task needs a title")
    tid = f"{repo_key(repo)}-{job}-{slug(name)}"[:96].rstrip(".-")
    with Locked():
        tasks = all_tasks()
        if (task_dir(tid) / "task.json").exists():
            raise Refused(f"task {tid} exists")
        mine = {t["id"]: t for t in tasks if t.get("repo") == str(repo)}
        for a in after:
            if a not in mine:
                raise Refused(f"--after {a!r}: no such task in this project")
        t = {"id": tid, "repo": str(repo), "job": job, "title": title, "state": "ready", "harness": harness,
             "easy": bool(easy), "no_install": bool(no_install), "allowed": allowed, "allow_delete": allow_delete, "after": list(after),
             "hold_for": hold_for, "seq": max([x.get("seq", 0) for x in tasks], default=0) + 1, "created": now(),
             "attempts": 0, "claims": 0, "rework": 0, "tries": [], "exhausted": [], "guard_from": 0,
             "limits": limits(cfg), "history": []}
        task_dir(tid).mkdir(parents=True, exist_ok=True)
        (task_dir(tid) / "brief.md").write_text(brief)
        hist(t, "ready", by)
        save(t)
    return tid


# ---- failing, lapsing, retrying ----------------------------------------------------------------------------------

def end_try(t, outcome, failure="", tokens=None, rows=True):
    tries = t["tries"]
    if not tries or tries[-1].get("outcome") is not None:
        return
    tr = tries[-1]
    tr.update(outcome=outcome, failure=norm_failure(failure), ended=now())
    if rows:
        ledger_add(kind="attempt", task=t["id"], repo=t["repo"], job=t["job"], harness=tr["harness"], model=tr["model"],
                   worker=tr["by"], attempt=tr["n"], outcome=outcome, seconds=round(tr["ended"] - tr["started"], 1),
                   tokens=tokens, failure=tr["failure"])


def counted(t):
    return [x for x in t["tries"][t.get("guard_from", 0):] if x.get("outcome") not in (None, "rate-limited", "released")]


def after_failure(t, by, why):
    """Where a task goes after an attempt failed, lapsed or was sent back: ready again, or
    blocked for the foreman. The same normalised failure twice in a row blocks it; so do too many attempts."""
    lim = max(1, int(t["limits"]["same_failure_limit"]))
    tries = [x for x in counted(t) if x.get("outcome") in FAILED]
    last = counted(t)[-lim:]
    if (len(last) == lim and all(x.get("outcome") in FAILED for x in last) and last[0].get("failure")
            and len({x.get("failure") for x in last}) == 1):
        t["block_reason"] = f"failed the same way {lim} times in a row: {last[0]['failure']}"
        hist(t, "blocked", by, t["block_reason"])
        return
    if len(tries) >= int(t["limits"]["max_attempts"]):
        t["block_reason"] = f"{len(tries)} attempts used up ({why})"
        hist(t, "blocked", by, t["block_reason"])
        return
    hist(t, "ready", by, why)


def reap_locked(by="reaper"):
    """A lease that ran out without a heartbeat, or a claim over its time limit, frees the task."""
    n = 0
    for t in all_tasks():
        if t["state"] != "claimed":
            continue
        if t["worktree"] and testqueue.waits_in(t["worktree"]):  # it can't send a heartbeat while its command waits
            t.update(lease_until=now() + t["limits"]["lease_minutes"] * 60, counted_from=now())
            save(t)
            continue
        over = now() - (t.get("counted_from") or t["claimed_at"]) > t["limits"]["max_minutes"] * 60
        if not (now() > t["lease_until"] or over):
            continue
        why = (f"ran over {t['limits']['max_minutes']} min" if over
               else f"no heartbeat for {t['limits']['lease_minutes']} min")
        t.update(claimed_by=None, token=None, lease_until=None)
        end_try(t, "lapsed", why)
        t["resume_note"] = (f"A previous attempt stopped ({why}). This attempt starts in a fresh worktree from the "
                            "job branch; its commits are not here.")
        after_failure(t, by, why)
        save(t)
        n += 1
    return n


def reap():
    with Locked():
        return reap_locked()


# ---- claiming ----------------------------------------------------------------------------------------------------

def base_for(repo, cfg, job):
    ref = f"factory/{job}"
    if subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{ref}"], cwd=repo,
                      capture_output=True).returncode == 0:
        return ref
    return common.base_ref(cfg, repo)


def attempt(repo, t, n):
    """(name, worktree, branch) of a task's n-th claim."""
    name = f"{t['id']}--a{n}"
    return name, common.worktrees_dir(repo) / "tasks" / name, f"factory-task/{name}"


def make_worktree(repo, cfg, t):
    base = base_for(repo, cfg, t["job"])
    sha = common.run(["git", "rev-parse", "--verify", "-q", base], cwd=repo, check=False)
    if sha.returncode != 0:
        raise Refused(f"the task's base {base} does not exist in {repo}")
    _, wt, branch = attempt(repo, t, t["claims"] + 1)
    wt.parent.mkdir(parents=True, exist_ok=True)
    common.run(["git", "worktree", "add", "-q", "-B", branch, str(wt), sha.stdout.strip()], cwd=repo)
    return base, sha.stdout.strip(), branch, str(wt)


def plugin_file(repo, name):
    mine = common.state_dir(repo) / "workers" / name
    return mine if mine.is_file() and not mine.is_symlink() else common.plugin_root() / "workers" / name


SETUP_STEP = """## Set up first

Your worktree is a fresh checkout without the project's packages. Before any other step run

    {task_tool} setup {id} --by {by} --token {token}

It installs them there and can take many minutes: give your shell tool a timeout of 3600000 ms, and wait for it. When it
prints `"setup": "ready"`, go on. When it fails, block with its last lines as the reason. Never install anything yourself:
without this step your tests would run on another folder's packages, and `done` is refused."""


def compose(repo, t, vals):
    """playbook + the setup step when the worktree needs one + the foreman's brief + any rework notes + footer, with {id}-style placeholders filled in one pass,
    so a placeholder written inside a brief is never expanded twice."""
    d = task_dir(t["id"])
    parts = [plugin_file(repo, "playbook.md").read_text()]
    if t.get("setup") == "needed":
        parts.append(SETUP_STEP)
    parts.append((d / "brief.md").read_text())
    for k in range(1, t.get("rework", 0) + 1):
        f = d / f"rework-{k}.md"
        if f.exists():
            parts.append(f"## Sent back (round {k})\n\n" + f.read_text())
    if t.get("resume_note"):
        parts.append("## Note\n\n" + t["resume_note"])
    parts.append(plugin_file(repo, "playbook-footer.md").read_text())
    text = "\n\n".join(parts)
    text = re.sub(r"\{(" + "|".join(PLACEHOLDERS) + r")\}", lambda m: vals[m.group(1)], text)
    (d / "composed.md").write_text(text)
    return str(d / "composed.md")


def claim(repo, cfg, by, harness="opencode", model=None):
    """The next ready task of this project for a worker of this harness, with the best model that has a free slot.
    Returns the claim, or {"id": None, "reason": ...}. Two workers never get the same task."""
    require_enabled(cfg)
    worker_name(by)
    if harness not in HARNESSES:
        raise Refused(f"harness must be one of {', '.join(sorted(HARNESSES))}")
    repo = Path(repo).resolve()
    with Locked():
        reap_locked()
        rows = ledger_rows()
        wait = worker_cooldown(rows, by)
        if wait:
            return {"id": None, "reason": f"worker {by} failed several tasks in a row; it rests {int(wait // 60) + 1} min"}
        tasks = all_tasks()
        ranking = load_ranking(repo, cfg)
        pause = cfg["workers"]["pause_minutes"]
        notes = []
        for t in [x for x in tasks if x["state"] == "ready" and x.get("repo") == str(repo) and x["harness"] == harness]:
            w = waiting_on(t, tasks)
            if w:
                notes.append(f"{t['id']} waits for {w[0][1]}")
                continue
            pick = None
            for m in ranking:
                busy = sum(1 for x in tasks if x["state"] == "claimed" and x.get("model_used") == m["model"]
                           and x["repo"] == t["repo"])
                if (m["harness"] == harness and not m["disabled"] and m["model"] not in t["exhausted"]
                        and (not model or m["model"] == model) and (t["easy"] or not m["easy_only"])
                        and not paused(m["model"], rows, pause) and busy < effective_slots(m, rows)):
                    pick = m
                    break
            if not pick:
                notes.append(f"{t['id']} has no model with a free slot")
                continue
            base, sha, branch, wt = make_worktree(repo, cfg, t)
            notes = envsetup.prepare_task(repo, wt, Path(wt).name, cfg["worktree"])
            install = not t.get("no_install") and envsetup.setup_commands(wt, cfg["worktree"])
            t["setup"] = "needed" if install else None
            token = secrets.token_hex(8)
            t["attempts"] += 1
            t["claims"] += 1
            lease = now() + t["limits"]["lease_minutes"] * 60
            t.update(claimed_by=by, claimed_at=now(), counted_from=None, lease_until=lease, token=token, model_used=pick["model"],
                     worktree=wt, branch=branch, base=base, base_sha=sha)
            t["tries"].append({"n": t["attempts"], "harness": harness, "model": pick["model"], "by": by,
                               "started": now(), "outcome": None, "token": token})
            hist(t, "claimed", by, f"attempt {t['attempts']}, {pick['model']}")
            vals = {"id": t["id"], "worktree": wt, "branch": branch, "base": base, "base_sha": sha,
                    "report": str(task_dir(t["id"]) / "report.md"),
                    "task_tool": str(common.plugin_bin() / "factory-task"), "by": by, "token": token}
            brief = compose(repo, t, vals)
            t["resume_note"] = None
            save(t)
            return {"id": t["id"], "job": t["job"], "title": t["title"], "brief": brief, "worktree": wt, "branch": branch,
                    "base": base, "base_sha": sha, "report": vals["report"], "attempt": t["attempts"],
                    "harness": harness, "model": pick["model"], "agent": pick["agent"], "token": token,
                    "environment": notes,
                    "lease_until": lease, "lease_minutes": t["limits"]["lease_minutes"]}
        return {"id": None, "reason": "; ".join(notes) if notes else "empty"}


# ---- what a worker does with a claim -----------------------------------------------------------------------------

class Stop(Refused):
    """The claim ended (a lapsed lease, another worker, a foreman's decision): the worker stops and changes nothing."""


def held(t, token, by=None):
    if (t["state"] != "claimed" or not isinstance(token, str) or not TOKEN_RE.match(token)
            or not secrets.compare_digest(token, t.get("token") or "") or (by and by != t.get("claimed_by"))):
        last = (t.get("history") or [{}])[-1].get("note", "")
        raise Stop(f"STOP: task {t['id']} is {t['state']}; your claim ended ({last}). Stop now, change nothing more.")


def heartbeat(tid, token, by=None):
    with Locked():
        reap_locked()
        t = load(tid)
        held(t, token, by)
        t["lease_until"] = now() + t["limits"]["lease_minutes"] * 60
        save(t)
        return t["lease_until"]


def setup(cfg, tid, token, by=None):
    """Install the project's packages in the claim's worktree, as a job's worktree gets them, and keep the lease meanwhile.
    Returns (exit code, output): (0, "") when the worktree is ready, at once when it already was. A second call waits for one
    that is still running."""
    with Locked():
        reap_locked()
        held(load(tid), token, by)
    with open(task_dir(tid) / "setup.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        heartbeat(tid, token, by)
        t = load(tid)
        if t.get("setup") != "needed":
            return 0, ""
        finished = threading.Event()

        def beat():
            while not finished.wait(BEAT_SECONDS):
                try:
                    heartbeat(tid, token, by)
                except Refused:
                    return  # the claim ended: the check below says so

        beating = threading.Thread(target=beat, daemon=True)
        beating.start()
        try:
            for folder, command in envsetup.setup_commands(t["worktree"], cfg["worktree"]):
                res = checks.run_check(command, folder, SETUP_MINUTES, runner="local", kind="unit", name="installing dependencies",
                                       wait_minutes=cfg["checks"]["wait_minutes"])
                if res.exit_code:
                    return res.exit_code, f"{command}: exit {res.exit_code}\n{res.output}"
        finally:
            finished.set()
            beating.join()
        with Locked():
            t = load(tid)
            held(t, token, by)
            t["setup"] = "ready"
            save(t)
        return 0, ""


def finish(tid, token, outcome, text, by=None, tokens=None, error=""):
    """outcome: done, failed or blocked. text is the worker's result, kept as report.md."""
    if outcome not in ("done", "failed", "blocked"):
        raise Refused("outcome must be done, failed or blocked")
    if not isinstance(text, str) or "\x00" in text or len(text.encode()) > MAX_RESULT:
        raise Refused("the result must be text without NUL bytes")
    if tokens is not None:
        if (not isinstance(tokens, dict) or any(k not in ("in", "out") for k in tokens)
                or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in tokens.values())):
            raise Refused("tokens is {in: n, out: n} with whole numbers")
    with Locked():
        reap_locked()
        t = load(tid)
        held(t, token, by)
        if outcome == "done" and t.get("setup") == "needed":
            raise Refused(f"task {tid} was never set up, so its tests ran on another folder's packages: run setup, then "
                          "every Verify command again, then done")
        (task_dir(tid) / "report.md").write_text(text)
        who = by or t["claimed_by"]
        t.update(claimed_by=None, token=None, lease_until=None)
        if outcome == "done":
            if t["worktree"] and Path(t["worktree"]).is_dir():
                head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=t["worktree"], capture_output=True, text=True)
                t["head"] = head.stdout.strip() or None
            end_try(t, "done", tokens=tokens)
            hist(t, "done", who, f"head {(t.get('head') or '')[:12]}")
        elif outcome == "blocked":
            t["block_reason"] = line(error or "no reason given", 300)
            end_try(t, "blocked", t["block_reason"], tokens)
            hist(t, "blocked", who, t["block_reason"])
        else:
            end_try(t, "failed", error, tokens)
            after_failure(t, who, f"failed: {line(error, 200)}")
        save(t)
        return t


def release(tid, token, reason, by=None):
    """The worker never really ran (a rate limit, the network): the attempt doesn't count and the model rests."""
    with Locked():
        reap_locked()
        t = load(tid)
        held(t, token, by)
        t.update(claimed_by=None, token=None, lease_until=None)
        t["attempts"] = max(0, t["attempts"] - 1)
        end_try(t, "rate-limited", reason)
        hist(t, "ready", by or "worker", f"rate-limited on {t.get('model_used')}")
        save(t)


# ---- what the foreman does ---------------------------------------------------------------------------------------

def rework(tid, reason, notes, brief=None, failure=None, by="foreman"):
    """Send a done or blocked task back. The reason is the finding in one line: the same one twice blocks the task, and
    only a new brief starts the count again."""
    reason = line(reason, 300)
    if not reason:
        raise Refused("rework needs a reason: one line, the finding")
    if brief is not None:
        require_states(brief)
    with Locked():
        t = load(tid)
        if t["state"] not in ("done", "blocked"):
            raise Refused(f"task {tid} is {t['state']}: send back a done or blocked task")
        t["rework"] = t.get("rework", 0) + 1
        (task_dir(tid) / f"rework-{t['rework']}.md").write_text(notes)
        if brief is not None:
            (task_dir(tid) / "brief.md").write_text(brief)
            t["guard_from"] = len(t["tries"])
        if t["tries"] and t["tries"][-1].get("outcome") in ("done", "blocked"):
            t["tries"][-1].update(outcome="rework", failure=norm_failure(failure or reason))
            ledger_add(kind="verdict", task=tid, repo=t["repo"], job=t["job"], harness=t["tries"][-1]["harness"],
                       model=t["tries"][-1]["model"], worker=t["tries"][-1]["by"], outcome="rework",
                       failure=t["tries"][-1]["failure"])
        t["block_reason"] = None
        after_failure(t, by, f"rework {t['rework']}: {reason}")
        save(t)
        return t


def merged(tid, by="foreman"):
    with Locked():
        t = load(tid)
        if t["state"] not in ("done", "foreman"):
            raise Refused(f"task {tid} is {t['state']}: merge only a done task")
        tr = t["tries"][-1] if t["tries"] else {"harness": t["harness"], "model": "foreman", "by": by}
        ledger_add(kind="verdict", task=tid, repo=t["repo"], job=t["job"], harness=tr["harness"], model=tr["model"],
                   worker=tr["by"], outcome="accepted")
        hist(t, "merged", by)
        save(t)
        return t


def git_ok(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True).returncode == 0


def clean_task(repo, cfg, t):
    """Remove the worktree, the branch and the caches of every attempt at a task. Its record and report stay."""
    for n in range(1, t["claims"] + 1):
        name, wt, branch = attempt(repo, t, n)
        if wt.exists() and not git_ok(repo, "worktree", "remove", "--force", str(wt)):
            shutil.rmtree(wt, ignore_errors=True)  # something still wrote there, or git no longer knows it
            git_ok(repo, "worktree", "prune")
        git_ok(repo, "branch", "-D", branch)
        envsetup.cleanup(repo, name, cfg["worktree"]["isolate"])


def clean_merged(cfg, t):
    """Clean up after a merged task, if the job branch really holds its commits. Otherwise they stay until the job ends."""
    if t["claims"] and not git_ok(t["repo"], "merge-base", "--is-ancestor", attempt(t["repo"], t, t["claims"])[2],
                                  f"factory/{t['job']}"):
        return False
    clean_task(t["repo"], cfg, t)
    return True


def clean_job(repo, cfg, job):
    """Clean up after every task of a job that has ended."""
    for t in all_tasks(repo):
        if t["job"] == job:
            clean_task(repo, cfg, t)


def cancel(tid, by="foreman"):
    with Locked():
        t = load(tid)
        if terminal(t):
            raise Refused(f"task {tid} is {t['state']}")
        t.update(claimed_by=None, token=None, lease_until=None)
        hist(t, "cancelled", by)
        save(t)


def needing_foreman(repo, job):
    """Tasks of a job that wait for the foreman: done ones to review, blocked ones to rewrite or split."""
    with Locked():
        reap_locked()
        return [t for t in all_tasks(repo) if t["job"] == job and t["state"] in ("done", "blocked")]


def take_over(t, by, minutes):
    """Under the lock: a ready task becomes the foreman's to build; no worker can claim it."""
    t["tries"].append({"n": t["attempts"] + 1, "harness": t["harness"], "model": "foreman", "by": by,
                       "started": now(), "outcome": "fallback", "ended": now(), "failure": ""})
    ledger_add(kind="attempt", task=t["id"], repo=t["repo"], job=t["job"], harness=t["harness"],
               model="foreman", worker=by, attempt=t["attempts"] + 1, outcome="fallback", seconds=0,
               tokens=None, failure="")
    hist(t, "foreman", by, f"no worker claimed it in {minutes} min")
    save(t)


def fallback(repo, job, minutes, take=False, by="foreman"):
    """Ready tasks of a job that no worker claimed for `minutes` minutes since they could be. With take, they are
    the foreman's to build itself: no worker can claim them any more."""
    with Locked():
        reap_locked()
        tasks = all_tasks()
        out = []
        for t in tasks:
            if t.get("repo") != str(Path(repo).resolve()) or t["job"] != job or t["state"] != "ready" or waiting_on(t, tasks):
                continue
            if now() - claimable_since(t, tasks) >= minutes * 60:
                out.append(t)
                if take:
                    take_over(t, by, minutes)
        return out


def job_scope(repo, job):
    """allowed and allow_delete of the job's merged tasks: what the fixed check lets the job's branch change."""
    allowed, deleted = [], []
    for t in all_tasks(repo):
        if t["job"] == job and t["state"] in ("merged", "done", "foreman"):
            allowed += [p for p in t["allowed"] if p not in allowed]
            deleted += [p for p in t["allow_delete"] if p not in deleted]
    return allowed, deleted


def models_view(repo, cfg):
    rows = ledger_rows()
    tasks = all_tasks(repo)
    out = []
    for m in load_ranking(repo, cfg):
        n, _ = streak(rows, "model", m["model"])
        out.append({**m, "claimed": sum(1 for t in tasks if t["state"] == "claimed" and t.get("model_used") == m["model"]),
                    "slots_now": effective_slots(m, rows), "failing_in_a_row": n,
                    "paused": paused(m["model"], rows, cfg["workers"]["pause_minutes"])})
    return out


def ledger_stats(by="model"):
    if by not in ("model", "harness", "worker", "job"):
        raise Refused("group by model, harness, worker or job")
    groups = {}
    for r in ledger_rows():
        g = groups.setdefault(str(r.get(by) or "?"), {"attempts": 0, "accepted": 0, "rework": 0, "failed": 0, "seconds": 0.0})
        if r.get("kind") == "verdict":
            g["accepted" if r["outcome"] == "accepted" else "rework"] += 1
        elif r.get("kind") == "attempt":
            g["attempts"] += 1
            g["seconds"] += r.get("seconds") or 0
            g["failed"] += r.get("outcome") in ("failed", "lapsed", "blocked")
    return groups
