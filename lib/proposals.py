"""What the retro proposes, what a person said to it, and what came of it (ADR 0027): .factory/jobs/proposals.jsonl, kept like the causes.

A repeated cause that nobody looked into is due (due). The retro takes it (start) and proposes a fix (propose), three open ones at most. A person accepts,
declines or says later on the dashboard (answer). Only then does something leave this machine, and only through carry_out:
  issue     an issue in this project's own tracker, with the queue label
  settings  a pull request with exactly the patch the person read: files of .factory/ and the project's context files
  mjengo    an issue in mjengo's public repository, with exactly the text the person read
"""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import causes
import common
import tracker
from common import Refused

FILE = "proposals.jsonl"
ROOM = 3  # open at once in one project
KINDS = ("issue", "settings", "mjengo")
ANSWERS = ("accept", "decline", "later")
MAX_TEXT = 10_000
MAX_PATCH = 40_000


def _hit(p, groups):
    """The jobs the causes of a proposal have hit so far."""
    return sorted({j for k in p["causes"] for j in groups.get(k, {}).get("jobs", ())})


def _groups(jobs):
    return {g["key"]: g for g in causes.grouped(causes.read(jobs))}


def listed(jobs, groups=None):
    """Every proposal, oldest first, with its state: open, later, accepted, stuck (it could not be carried out), declined or done.
    One put off for later is open again when its cause hits another job and there is room."""
    groups = _groups(jobs) if groups is None else groups
    rows = [p for p in causes.read(jobs, FILE) if p.get("kind")]
    for p in rows:
        p["state"] = ("done" if p.get("done") else "stuck" if p.get("failed") else {None: "open", "accept": "accepted", "decline": "declined", "later": "later"}[p.get("answer")])
    room = ROOM - sum(p["state"] == "open" for p in rows)
    for p in rows:
        p["back"] = p["state"] == "later" and room > 0 and bool(set(_hit(p, groups)) - set(p.get("seen") or ()))
        if p["back"]:
            p["state"], room = "open", room - 1
    return rows


def accepted(jobs):
    """What a person accepted and nobody began to carry out."""
    return [p for p in listed(jobs) if p["state"] == "accepted" and not p.get("started")]


def find(jobs, pid):
    p = next((p for p in listed(jobs) if p["id"] == pid), None)
    if not p:
        raise Refused(f"no proposal {pid}")
    return p


# ---- when the retro starts -----------------------------------------------------------------------------------------------


def due(jobs, asked=False):
    """The causes to look into now, the most widespread first, and no more than there is room to propose for. By itself: those that came back and
    that nobody looked into since their last job. When a person asks, also those looked into or declined before, and those from old jobs only."""
    groups = _groups(jobs)
    rows = listed(jobs, groups)
    looked = {}
    for line in causes.read(jobs, FILE):
        for key, seen in (line.get("looked") or {}).items():
            looked.setdefault(key, set()).update(seen)
    taken = {k for p in rows if not (asked and p["state"] == "declined") for k in p["causes"]}
    found = [g for k, g in groups.items() if k not in taken
             and (len(g["jobs"]) > 1 if asked else g["repeats"] and set(g["jobs"]) - looked.get(k, set()))]
    return found[:max(0, ROOM - sum(p["state"] == "open" for p in rows))]


def start(jobs, asked=False):
    """Take the causes that are due, so that no second retro starts for them, and say all that is known of them."""
    found, events = due(jobs, asked), causes.read(jobs)
    if found:
        run = "r" + str(1 + sum(bool(l.get("looked")) for l in causes.read(jobs, FILE)))
        causes.add(jobs, {"id": run, "at": time.time(), "looked": {g["key"]: g["jobs"] for g in found}}, file=FILE)
    else:
        run = None
    keys = {g["key"] for g in found}
    of = {k: [{f: e.get(f) for f in ("id", "job", "round", "kind", "where", "suite", "reviewer", "verdict", "tests", "text", "why", "lost_round") if e.get(f)}
              for e in events if k in causes.keys(e)] for k in keys}
    return {"run": run, "room": ROOM - sum(p["state"] == "open" for p in listed(jobs)),
            "causes": [{**{f: g[f] for f in ("key", "label", "jobs", "times", "rounds_lost")}, "events": of[g["key"]]} for g in found],
            "names": {n: len(j) for n, j in causes.names(events).items()},
            "unnamed": [{"id": e["id"], "text": (e.get("text") or "")[:400]} for e in causes.unnamed(events)],
            "proposals": [{f: p.get(f) for f in ("id", "kind", "title", "causes", "state")} for p in listed(jobs)]}


# ---- proposing ------------------------------------------------------------------------------------------------------------


def project_words(repo):
    """What would tell a reader of a public issue which project it came from."""
    words = {Path(repo).name, Path.home().name}
    url = re.sub(r"\.git$", "", common.origin_url(repo) or "")
    words |= set(re.split(r"[/:]", url)[-2:]) if url else set()
    return {w for w in words if len(w) > 2 and w.lower() not in ("mjengo", "home", "root", "origin")}


def tells(repo, text):
    """What in a text for mjengo's public repository belongs to this project: words the script knows. The person who reads it finds the rest."""
    found = [w for w in sorted(project_words(repo)) if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.I)]
    found += re.findall(r"(?<!\w)#\d+", text) + re.findall(r"\b\d{3}-[a-z0-9]+(?:-[a-z0-9]+)+", text)
    found += re.findall(r"(?:/home|/Users|/root)/\S+|~/\S+|[\w.+-]+@[\w-]+\.\w+|https?://\S+", text)
    return list(dict.fromkeys(found))


def git(cwd, *args, input=None, env=None):
    res = subprocess.run(["git", *args], cwd=cwd, input=input, capture_output=True, text=True, env={**os.environ, **(env or {})})
    if res.returncode != 0:
        raise Refused(f"git {' '.join(args[:2])} failed: {(res.stderr or res.stdout).strip()[:500]}")
    return res.stdout


def patch_paths(repo, cfg, patch):
    """The files a settings patch changes. Refused when one is no setting, or when it doesn't apply to the base as it is now."""
    if re.search(r"^(rename|copy) (from|to) |^(new|new file) mode 1[26]0000", patch, re.M):
        raise Refused("a patch of settings renames nothing and holds no links")
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": f"{tmp}/index"}
        git(repo, "read-tree", common.base_ref(cfg, repo), env=env)
        git(repo, "apply", "--cached", input=patch, env=env)
        paths = git(repo, "diff", "--cached", "--name-only", "--no-renames", common.base_ref(cfg, repo), env=env).splitlines()
    bad = [p for p in paths if p not in cfg["context_files"]
           and (not p.startswith(".factory/") or p.startswith((".factory/jobs/", ".factory/worktrees/")))]
    if bad or not paths:
        raise Refused(f"{', '.join(bad)}: not a setting of the factory. Propose an issue instead" if bad else "the patch changes nothing")
    return paths


def propose(repo, cfg, kind, title, text, keys, patch=None):
    jobs = common.jobs_dir(repo)
    groups = _groups(jobs)
    rows, title, text = listed(jobs, groups), " ".join((title or "").split()), (text or "").strip()
    if kind not in KINDS:
        raise Refused(f"a proposal is one of {', '.join(KINDS)}")
    if not title or len(title) > 120 or not text or len(text) > MAX_TEXT:
        raise Refused(f"a proposal has a title of at most 120 characters and a text of at most {MAX_TEXT}, on stdin")
    unknown = [k for k in keys if k not in groups]
    if unknown or not keys:
        raise Refused(f"no such cause: {', '.join(unknown)}" if unknown else "a proposal names the causes it removes")
    for p in rows:
        if p["state"] in ("open", "accepted", "stuck", "later") and set(keys) & set(p["causes"]):
            raise Refused(f"{p['id']} is already about that cause ({p['state']})")
    if sum(p["state"] == "open" for p in rows) >= ROOM:
        raise Refused(f"{ROOM} proposals are open: a person answers one first")
    if (kind == "settings") != bool(patch):
        raise Refused("a settings proposal, and no other, comes with its --patch")
    if patch and len(patch) > MAX_PATCH:
        raise Refused("the patch is too long for a person to read: propose an issue instead")
    files = patch_paths(repo, cfg, patch) if patch else []
    if kind == "mjengo" and (told := tells(repo, f"{title}\n{text}")):
        raise Refused(f"mjengo's issues are public, and this names the project: {', '.join(told[:6])}")
    p = {"id": f"p{len(rows) + 1}", "at": time.time(), "kind": kind, "title": title, "text": text, "causes": list(dict.fromkeys(keys)), "patch": patch, "files": files}
    p["jobs"] = _hit(p, groups)
    causes.add(jobs, p, file=FILE)
    return p


# ---- what a person said, and doing it --------------------------------------------------------------------------------------


def answer(jobs, pid, said):
    if said not in ANSWERS:
        raise Refused("the answer is accept, decline or later")
    groups = _groups(jobs)
    p = next((p for p in listed(jobs, groups) if p["id"] == pid), None)
    if not p or p["state"] not in ("open", "later"):
        raise Refused(f"{pid} is {p['state']} already" if p else f"there is no proposal {pid}")
    causes.add(jobs, {"on": pid, "answer": said, "answered": time.time(), "seen": _hit(p, groups)}, file=FILE)


def mjengo_repo():
    url = json.loads((common.plugin_root() / ".claude-plugin" / "plugin.json").read_text()).get("repository") or ""
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    if not m:
        raise Refused("this copy of mjengo names no repository on GitHub")
    return m.group(1)


def _issue(repo, cfg, p):
    n = tracker.get_tracker(cfg, repo).create_issue(p["title"], p["text"], [cfg["labels"]["queue"]])
    return f"issue #{n}"


def _mjengo(repo, cfg, p):
    if told := tells(repo, f"{p['title']}\n{p['text']}"):
        raise Refused(f"it names the project: {', '.join(told[:6])}")
    return common.run(["gh", "issue", "create", "-R", mjengo_repo(), "--title", p["title"], "--body-file", "-"], cwd=repo, input=p["text"]).stdout.strip().splitlines()[-1]


def _settings(repo, cfg, p):
    base, hosted = cfg["base_branch"], common.code_host_type(cfg, repo) == "github"
    if hosted:
        git(repo, "fetch", "-q", "origin", base)
    patch_paths(repo, cfg, p["patch"])  # the base may have moved since it was proposed
    branch, wt = f"factory/retro-{p['id']}", common.worktrees_dir(repo) / f"retro-{p['id']}"
    if wt.exists():
        raise Refused(f"{wt} is already there: look at what it holds, and remove it if nothing is lost")
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt), common.base_ref(cfg, repo))
    made = False
    try:
        git(wt, "apply", "--index", input=p["patch"])
        git(wt, "commit", "-q", "-m", p["title"])
        if not hosted:
            made = True
            return f"a commit on {branch}, to merge into {base}"
        git(wt, "push", "-q", "-u", "origin", branch)
        made = True
        host = tracker.get_host(cfg, repo)
        url = host.pr_open(base, branch, p["title"], p["text"])
        host.pr_ready(int(url.rstrip("/").rsplit("/", 1)[-1]))
        return url
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, capture_output=True)
        if not made:
            subprocess.run(["git", "branch", "-D", branch], cwd=repo, capture_output=True)


def carry_out(repo, cfg, pid, again=False):
    """Do what a person accepted, once. Returns where it is: a link, an issue's number or a branch."""
    jobs = common.jobs_dir(repo)
    p = find(jobs, pid)
    if p["state"] not in ("accepted", "stuck"):
        raise Refused(f"{pid} is {p['state']}: only a person accepts a proposal, on the dashboard")
    if p.get("started") and not again:
        raise Refused(f"{pid} was begun and never finished. Look whether it is there already; `carry-out {pid} --again` when it isn't")
    causes.add(jobs, {"on": pid, "started": time.time(), "failed": None}, file=FILE)
    try:
        done = {"issue": _issue, "settings": _settings, "mjengo": _mjengo}[p["kind"]](repo, cfg, p)
    except Refused as e:
        causes.add(jobs, {"on": pid, "started": None, "failed": str(e)[:500]}, file=FILE)
        raise
    causes.add(jobs, {"on": pid, "done": done, "finished": time.time()}, file=FILE)
    return done
