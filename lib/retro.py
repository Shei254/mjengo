"""The retro add-on: what the retro agent reads after a merge, what it may change, and the log that lets it undo itself.

Off unless .factory/config.json says retro.enabled (docs/retro.md, ADR 0019). Nothing here edits a file of the project:
the agent does that, in its own worktree, and this module only
  - names the inputs of one job (inputs),
  - refuses a changed path the retro may not touch, and a change that would loosen a limit (refused),
  - keeps .factory/retro/changes.json: every change, the job it started after and its status (add_change, judge, mark),
  - and judges a change by the numbers of the jobs merged after it (judge).
"""

import fnmatch
import json
import posixpath
import re
import subprocess
from datetime import datetime
from pathlib import Path

import common
import taskqueue as Q
from common import Refused

# the only places the retro changes on its own: the project's copies of the worker texts and its own log
EDITABLE = (".factory/workers/", ".factory/retro/")
# a metric is better when lower; the first four are in every row, the last three when worker tasks were used
METRICS = ["rounds", "cost_usd", "minutes", "findings", "rework_rate", "claude_share"]
STATUSES = {"watching", "kept", "undone", "dropped"}
TOPIC_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\Z")


def enabled(cfg):
    return bool(cfg["retro"]["enabled"])


def require_enabled(cfg):
    if not enabled(cfg):
        raise Refused('the retro is off: set retro.enabled to true in .factory/config.json (docs/retro.md)')


def mean(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    return sum(vals) / len(vals) if vals else None


def compare(before, after):
    """{metric: (before, after)} for the metrics that got worse by more than 10%."""
    worse = {}
    for k in METRICS:
        b, a = mean(before, k), mean(after, k)
        if b is not None and a is not None and a > b * 1.1 and a - b > 1e-9:
            worse[k] = (round(b, 2), round(a, 2))
    return worse


def task_numbers(repo, job):
    """The worker add-on's numbers of one job, or {} when it built no task: the share of verdicts that were rework and the
    share of tasks that went to the second account."""
    tasks = [t for t in Q.all_tasks(repo) if t["job"] == job]
    if not tasks:
        return {}
    verdicts = [r for r in Q.ledger_rows() if r.get("job") == job and r.get("kind") == "verdict"]
    rework = sum(1 for r in verdicts if r.get("outcome") != "accepted")
    return {"tasks": len(tasks),
            "rework_rate": round(rework / len(verdicts), 2) if verdicts else 0.0,
            "claude_share": round(sum(1 for t in tasks if t["harness"] == "claude") / len(tasks), 2)}


# ---- the inputs of one job ---------------------------------------------------------------------------------------

def first_line(path):
    try:
        with open(path) as f:
            return f.readline().strip()
    except OSError:
        return ""


def inputs(repo, job_id, log_root=None):
    """The files and rows the retro reads for one merged job, and nothing else: the job's own folder (every round's
    checks, fixed check and full run, the reviews that asked for changes, build.md, decision.md, the user's feedback),
    its worker tasks and their reports, the ledger rows of those tasks, and the metrics rows with the change log."""
    d = common.jobs_dir(repo) / job_id
    if not (d / "job.json").is_file():
        raise Refused(f"no job {job_id}")
    files = [d / "job.json"]
    rounds = sorted(d.glob("round-*"), key=lambda p: int(p.name.split("-")[1]) if p.name.split("-")[1].isdigit() else 0)
    for r in rounds:
        for name in ("checks.md", "checks.log", "fixed-check.md", "full-checks.md", "full-checks.log", "merge-failed.md"):
            if (r / name).is_file():
                files.append(r / name)
        for rev in sorted(r.glob("review-*.md")):
            if first_line(rev).startswith("VERDICT: CHANGES"):
                files.append(rev)
    for name in ("build.md", "decision.md"):
        if (d / name).is_file():
            files.append(d / name)
    files += sorted(d.glob("feedback-*.md"))
    tasks = []
    for t in Q.all_tasks(repo):
        if t["job"] != job_id:
            continue
        rep = Q.task_dir(t["id"]) / "report.md"
        tasks.append({"id": t["id"], "title": t["title"], "state": t["state"], "harness": t["harness"],
                      "model": t.get("model_used"), "attempts": t["attempts"], "report": str(rep) if rep.is_file() else None,
                      "tries": [{k: x.get(k) for k in ("n", "harness", "model", "outcome", "failure")} for x in t["tries"]]})
    ids = {t["id"] for t in tasks}
    ledger = [r for r in Q.ledger_rows() if r.get("job") == job_id and r.get("task") in ids]
    mfile = common.jobs_dir(repo) / "metrics.jsonl"
    rows = [json.loads(l) for l in mfile.read_text().splitlines() if l.strip()] if mfile.exists() else []
    return {"job": job_id,
            "files": [{"path": str(p), "first_line": first_line(p)} for p in files],
            "tasks": tasks, "ledger": ledger,
            "metrics": next((r for r in rows if r.get("job") == job_id), None),
            "earlier_metrics": [r for r in rows if r.get("job") != job_id and r.get("stage") == "merged"][-10:],
            "changes": load_changes(log_root or repo)}


# ---- what the retro may change -----------------------------------------------------------------------------------

def clean(path):
    p = posixpath.normpath(str(path).replace("\\", "/"))
    if p.startswith("/") or p == ".." or p.startswith("../") or "\x00" in p or p == ".":
        return None
    return p


def ranking_loosened(old, new):
    """Reasons a new ranking.json asks for more than the old one: a model added or enabled, or more slots."""
    def models(text):
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            return None
        return {m.get("model"): m for m in data.get("models", []) if isinstance(m, dict)} if isinstance(data, dict) else None

    o, n = models(old), models(new)
    if n is None:
        return ["ranking.json is not valid"]
    o = o or {}
    why = []
    for name, m in n.items():
        was = o.get(name)
        if was is None:
            why.append(f"adds the model {name}")
            continue
        if m.get("max_slots", 1 << 30) > was.get("max_slots", 0):
            why.append(f"gives {name} more slots")
        if was.get("disabled") and not m.get("disabled"):
            why.append(f"enables {name}")
        if was.get("easy_only") and not m.get("easy_only"):
            why.append(f"takes the easy-only limit off {name}")
    return why


def refused(cfg, paths, old_ranking=None, new_ranking=None):
    """[(path, why)] for every changed path the retro may not change on its own. Everything else it is allowed to change:
    the project's worker texts (.factory/workers/) and its own log (.factory/retro/). Application code, tests, the
    config, protected paths and the plugin's own scripts and agents are never its to change; so are the limits."""
    out = []
    for raw in paths:
        p = clean(raw)
        if p is None:
            out.append((raw, "not a path inside the project"))
        elif p.startswith(".git/") or p == ".git":
            out.append((raw, "git's own folder"))
        elif any(fnmatch.fnmatch(p, g) or p == g.rstrip("/") or p.startswith(g.rstrip("/") + "/")
                 for g in cfg["protected_paths"]):
            out.append((raw, "a protected path"))
        elif not p.startswith(EDITABLE):
            out.append((raw, "outside .factory/workers/ and .factory/retro/: draft it for the user instead"))
        elif p == ".factory/workers/ranking.json":
            for why in ranking_loosened(old_ranking, new_ranking if new_ranking is not None else ""):
                out.append((raw, f"{why}: draft it for the user instead"))
    return out


def changed_paths(repo_dir, base):
    """Paths a worktree changed against a base ref: commits, staged, unstaged and new files."""
    def git(*a):
        r = subprocess.run(["git", *a], cwd=repo_dir, capture_output=True, text=True)
        if r.returncode != 0:
            raise Refused(f"git {' '.join(a)} failed: {r.stderr.strip()}")
        return r.stdout
    names = set(git("diff", "--name-only", "--no-renames", base).splitlines())
    names |= set(git("ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(n for n in names if n)


def guard(repo_dir, cfg, base):
    paths = changed_paths(repo_dir, base)
    rank = ".factory/workers/ranking.json"
    old = subprocess.run(["git", "show", f"{base}:{rank}"], cwd=repo_dir, capture_output=True, text=True)
    new = Path(repo_dir) / rank
    bad = refused(cfg, paths, old.stdout if old.returncode == 0 else "", new.read_text() if new.is_file() else "")
    return paths, bad


# ---- the log of its own changes ----------------------------------------------------------------------------------

def log_path(repo):
    """The log lives in the checkout the retro works in (its own worktree, then the base once the PR merges): it travels
    with the change it describes. `repo` here is that checkout, not necessarily the main one."""
    return common.state_dir(repo) / "retro" / "changes.json"


def load_changes(repo):
    p = log_path(repo)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
        return data["changes"] if isinstance(data["changes"], list) else []
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused(f"{p} is not a retro log ({{\"changes\": [...]}})")


def save_changes(repo, changes):
    p = log_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"changes": changes}, indent=2) + "\n")


def add_change(repo, topic, job, files, cause, metric, date, commit=None):
    """Record a change as watching. A topic the retro already undid is never proposed again."""
    if not TOPIC_RE.match(topic or ""):
        raise Refused("topic is a short lowercase name such as brief-names-the-test-command")
    if metric not in METRICS:
        raise Refused(f"metric must be one of {', '.join(METRICS)}")
    if not files or not all(isinstance(f, str) and f for f in files):
        raise Refused("a change names the files it changed")
    changes = load_changes(repo)
    for c in changes:
        if c["topic"] == topic and c["status"] == "undone":
            raise Refused(f"{topic} was undone after job {c['job']} ({c.get('numbers')}): never propose it again")
        if c["topic"] == topic and c["status"] == "watching":
            raise Refused(f"{topic} is already being watched (change {c['id']})")
    entry = {"id": f"c{len(changes) + 1}", "topic": topic, "job": job, "date": date, "files": list(files),
             "cause": cause, "metric": metric, "commit": commit, "status": "watching", "numbers": None}
    changes.append(entry)
    save_changes(repo, changes)
    return entry


def merged_rows(repo):
    mfile = common.jobs_dir(repo) / "metrics.jsonl"
    if not mfile.exists():
        return []
    rows = [json.loads(l) for l in mfile.read_text().splitlines() if l.strip()]
    return [r for r in rows if r.get("stage") == "merged"]


def git_ok(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def landed_at(log_root, change, base):
    """When the change reached the base, as epoch seconds read from the base's own history, or None while it has not.
    Its commit is an ancestor of the base: the time of the first-parent commit that brought it in (the merge, or the commit
    itself when it was committed on the base). A squash merge: every file the commit changed has the content the commit
    gave it, and the time is that of the last commit on the base that touched them. A change with no commit, or one in an
    open or closed PR, has not landed. Nothing is stored: any checkout of the base gives the same answer."""
    sha = change.get("commit")
    if not sha:
        return None
    ref = next((r for r in (f"origin/{base}", base) if git_ok(log_root, "rev-parse", "--verify", "-q", r).returncode == 0), None)
    if ref is None or git_ok(log_root, "rev-parse", "--verify", "-q", f"{sha}^{{commit}}").returncode != 0:
        return None
    if git_ok(log_root, "merge-base", "--is-ancestor", sha, ref).returncode == 0:
        full = git_ok(log_root, "rev-parse", f"{sha}^{{commit}}").stdout.strip()
        line = git_ok(log_root, "rev-list", "--first-parent", ref).stdout.split()
        if full in line:
            when = git_ok(log_root, "log", "-1", "--format=%ct", full).stdout.strip()
        else:
            path = git_ok(log_root, "log", "--first-parent", "--ancestry-path", "--format=%ct", f"{sha}..{ref}").stdout.split()
            when = path[-1] if path else ""
        return int(when) if when.isdigit() else None
    for f in change["files"]:
        a, b = git_ok(log_root, "rev-parse", f"{sha}:{f}"), git_ok(log_root, "rev-parse", f"{ref}:{f}")
        if a.returncode != 0 or b.returncode != 0 or a.stdout != b.stdout:
            return None
    when = git_ok(log_root, "log", "-1", "--format=%ct", ref, "--", *change["files"]).stdout.strip()
    return int(when) if when.isdigit() else None


def ended_at(row):
    try:
        return datetime.fromisoformat(row["ended"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return None


def judge(repo, window, log_root=None, base="main"):
    """For each change still being watched: waiting (not in the base yet, or fewer than `window` jobs merged since it
    landed), kept (nothing got worse against the `window` jobs merged up to it) or undo (these numbers got worse). The
    jobs counted are those that ended after the change reached the base, by the base's own history (landed_at), so every
    retro, in any fresh worktree, reaches the same verdict, and jobs that ran without it are never held against it.
    `repo` holds the jobs and metrics; `log_root` the log and the git history (default: the same checkout)."""
    log_root = log_root or repo
    rows = [(ended_at(r), r) for r in merged_rows(repo)]
    rows = sorted((t, r) for t, r in rows if t is not None)
    out = []
    for c in load_changes(log_root):
        if c["status"] != "watching":
            continue
        head = {"id": c["id"], "topic": c["topic"]}
        when = landed_at(log_root, c, base)
        if when is None:
            out.append({**head, "verdict": "waiting", "why": "not in the base yet (its PR is open, closed or unmerged): "
                        "mark it dropped if the PR was closed"})
            continue
        before = [r for t, r in rows if t <= when][-window:]
        after = [r for t, r in rows if t > when][:window]
        if len(after) < window:
            out.append({**head, "verdict": "waiting", "why": f"{len(after)} of {window} jobs since it landed"})
            continue
        worse = compare(before, after)
        out.append({**head, "verdict": "undo" if worse else "kept", "worse": worse,
                    "commit": c.get("commit"), "files": c["files"]})
    return out


def mark(repo, cid, status, numbers=None):
    if status not in STATUSES - {"watching"}:
        raise Refused("mark a change kept, undone or dropped (its PR was closed)")
    changes = load_changes(repo)
    for c in changes:
        if c["id"] == cid:
            if c["status"] != "watching":
                raise Refused(f"{cid} is already {c['status']}")
            c["status"], c["numbers"] = status, numbers
            save_changes(repo, changes)
            return c
    raise Refused(f"no change {cid}")
