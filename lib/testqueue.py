"""The machine's test queue as the dashboard shows it: who holds it, who waits, and which of them are this project's jobs.

bin/test-queue keeps one line per run in ~/.cache/test-queue ($TEST_QUEUE_DIR): the holder's in `holder`, each waiting run's in
`waiting/<pid>`. They are only read here: asking the lock itself would take it for a moment.
"""

import os
import re
from pathlib import Path

import common

ENTRY = re.compile(r"(?P<project>.*?), started \d\d:\d\d, pid (?P<pid>\d+): (?P<what>.*)", re.S)
MARKER = re.compile(r"^: (?:(?P<name>'[^']*'|[^\s>]+) )?> \S+; ")  # lib/runners.py puts it in front, to know when the command itself began
MIXED = "a check of the factory"  # a run from before its name was in front, cut before the part that tells the checks apart
VALUE = re.compile(r"(?!-?Dtest=)(?:-D[\w.]+|\b[A-Za-z_][A-Za-z0-9_]*)=(?:\"[^\"]*\"|'[^']*'|\S+)\s*")  # -Dtest= only names tests
PLACE = re.compile(r"^cd (?:'/[^']*'|\"/[^\"]*\"|/\S*) (?:&&|;) ")
LENGTH = 200  # bin/test-queue cuts a command here


def folder():
    return Path(os.environ.get("TEST_QUEUE_DIR") or Path.home() / ".cache" / "test-queue")


def writers(path):
    """The processes that have this file open to write to it: none once a background command and all it started are over."""
    real, found = os.path.realpath(path), []
    for pid in (p for p in os.listdir("/proc") if p.isdigit()):
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                if os.readlink(f"/proc/{pid}/fd/{fd}") == real:
                    flags = next(l for l in Path(f"/proc/{pid}/fdinfo/{fd}").read_text().splitlines() if l.startswith("flags:"))
                    if int(flags.split()[1], 8) & os.O_ACCMODE != os.O_RDONLY:
                        found.append(int(pid))
                        break
        except (OSError, StopIteration):
            continue  # it ended meanwhile, or isn't ours to look at
    return found


def waiting(pids):
    """True when one of these processes waits in the queue."""
    return any((folder() / "waiting" / str(pid)).exists() for pid in pids)


def held_by():
    """Who holds the queue, in the queue's own words; None when nobody does."""
    try:
        return (folder() / "holder").read_text().strip() or None
    except OSError:
        return None


def waits_in(where):
    """True while a run started in this folder, or below it, waits in the queue."""
    waiting, root = folder() / "waiting", os.path.realpath(where)
    for pid in (p.name for p in (waiting.iterdir() if waiting.is_dir() else []) if p.name.isdigit()):
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue  # gone, or not ours to look at
        if cwd == root or cwd.startswith(root + os.sep):
            return True
    return False


def job_in(text, worktrees, jobs):
    """The job whose worktree, or whose worker task's worktree, this text names, or None."""
    m = re.search(re.escape(str(worktrees)) + r"/(tasks/)?([^/'\"\s]+)", text)
    if not m:
        return None
    if not m.group(1):
        return m.group(2) if m.group(2) in jobs else None
    return next((j for j in sorted(jobs, key=len, reverse=True) if re.match(rf"[0-9a-f]{{4}}-{re.escape(j)}-", m.group(2))), None)


def named(command, cfg):
    """What to call a run: the name its check has in the settings, or its command without the values it sets, which may be secret."""
    if (m := MARKER.match(command)) and m["name"]:
        return m["name"].strip("'")
    command = MARKER.sub("", command)
    known = {c["name"] for c in [*cfg["checks"]["full"]["commands"], *cfg["checks"]["round"]["targets"]]
             if (own := c["command"].split("{files}")[0].replace("\n", " ")) and command.startswith(own[:len(command)])
             and len(command) >= min(len(own), LENGTH - 60)}
    if len(known) == 1:
        return known.pop()
    if known:
        return MIXED
    if cfg["worktree"]["setup"] and command.startswith(cfg["worktree"]["setup"]):
        return "installing dependencies"
    if "factory-task-check" in command:
        return "a worker task's tests"
    command = VALUE.sub("", PLACE.sub("", command)).strip()
    return command if len(command) <= 80 else command[:79] + "…"


def entry(path, repo, cfg, jobs):
    try:
        line, since = path.read_text(errors="replace").strip(), path.stat().st_mtime
    except OSError:
        return None
    m = ENTRY.match(line)
    if not m or not Path(f"/proc/{m['pid']}").exists():
        return None  # nobody, or a run that was killed before it could take its line away
    try:
        cwd = os.readlink(f"/proc/{m['pid']}/cwd")
    except OSError:
        cwd = ""
    worktrees = common.worktrees_dir(repo)
    job = job_in(cwd + "/", worktrees, jobs) or job_in(m["what"], worktrees, jobs)
    return {"pid": int(m["pid"]), "project": m["project"], "job": job, "kind": "job" if job else "ci" if "/_work/" in cwd else "other",
            "what": named(m["what"], cfg), "since": since}


def entries(repo, cfg, jobs):
    """[{"pid", "project", "job", "kind": job, ci or other, "what", "since"}], the holder first; empty when the queue is free."""
    waiting = folder() / "waiting"
    found = [entry(folder() / "holder", repo, cfg, jobs)]
    later = [entry(p, repo, cfg, jobs) for p in (waiting.iterdir() if waiting.is_dir() else [])]
    return [e for e in found if e] + sorted((e for e in later if e), key=lambda e: e["since"])
