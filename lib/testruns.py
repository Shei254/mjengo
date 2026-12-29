"""How long tests take on this machine, so that the dashboard can tell a slow run from a normal one.

Three sources, all of them only read: the test queue's log (one line when a run starts and one when it ends, for every project
on the machine), the project's kept results (.factory/jobs/.results: the output of each check, which many test tools end with the
time of each test file), and /proc for how busy a run is now.
"""

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

import common
import runners
import testqueue

LINE = re.compile(r"(\S+ \S+) (start|end)(?: \(exit (\d+)\))? (?P<who>.*?, started (\d\d):(\d\d), pid \d+: .*)")
ENOUGH = 3   # runs of a command before its usual time means something
LATEST = 20  # and no more than the latest so many count: suites grow
DAY = 86400


# ---- what ran before -----------------------------------------------------------------------------------------------

_read = {}  # the queue's log: {path: ((mtime, size), its runs without names)}


def _ended(path):
    """[(project, command, started, seconds, waited, exit)] of the runs in the queue's log that ended, oldest first."""
    try:
        stat = path.stat()
        mark = (stat.st_mtime_ns, stat.st_size)
        if _read.get(path, (None,))[0] == mark:
            return _read[path][1]
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    begun, runs = {}, []
    for m in filter(None, map(LINE.match, lines)):
        try:
            at = datetime.fromisoformat(m[1])
        except ValueError:
            continue
        if m[2] == "start":
            begun[m["who"]] = at
        elif m["who"] in begun:
            start, e = begun.pop(m["who"]), testqueue.ENTRY.match(m["who"])
            asked = start.replace(hour=int(m[5]), minute=int(m[6]), second=0)
            asked -= timedelta(days=asked > start)
            waited = int((start - asked).total_seconds()) // 60 * 60  # the log knows the minute it asked, no more
            runs.append((e["project"], e["what"], start.timestamp(), int((at - start).total_seconds()), waited, int(m[3] or 0)))
    _read[path] = (mark, runs)
    return runs


def history(cfg):
    """Every run in the queue's log that ended: {"project", "what", "command", "started", "seconds", "waited", "exit"}, oldest first."""
    return [{"project": p, "what": testqueue.named(c, cfg), "command": c, "started": t, "seconds": s, "waited": w, "exit": x}
            for p, c, t, s, w, x in _ended(testqueue.folder() / "log")]


def usual(seconds):
    """{"usual", "longest", "runs"} of these runs' seconds, oldest first, or None while there are too few."""
    last = list(seconds)[-LATEST:]
    return {"usual": int(median(last)), "longest": max(last), "runs": len(last)} if len(last) >= ENOUGH else None


def slow(seconds, known):
    """True when a run takes clearly longer than its kind does, and longer than it ever did lately."""
    return bool(known) and seconds > max(known["usual"] * 1.5, known["usual"] + 60, known["longest"])


def kind_of(r):
    """What a run is compared with: runs of the same name in the same project, and on the same machine when that isn't this one."""
    return (r["project"], r["what"], r["host"]) if r.get("host") else (r["project"], r["what"])


def by_kind(runs):
    """{kind_of(): usual() of its runs that passed}: a run that failed may have stopped early."""
    found = {}
    for r in runs:
        if r["exit"] == 0 and r["what"] != testqueue.MIXED:
            found.setdefault(kind_of(r), []).append(r["seconds"])
    return {k: usual(v) for k, v in found.items()}


def now(repo, cfg, jobs, load):
    """The queue's entries, each with what is usual for its command; the one that runs also with how busy it is and if it is slow."""
    entries, kinds = testqueue.entries(repo, cfg, jobs), by_kind(history(cfg))
    for i, e in enumerate(entries):
        e["running"], e["usual"] = i == 0, kinds.get((e["project"], e["what"]))
        if e["running"]:
            e["slow"] = slow(time.time() - e["since"], e["usual"])
            e["load"] = load.of(e["pid"])
    return entries


def light(cfg, results):
    """The runs of the checks that don't queue (types, lint), from the kept results, in the shape of history()."""
    runs = []
    for meta in _metas(results):
        if runners.KINDS.get(meta.get("kind")) == "light":
            runs.append({"project": None, "what": testqueue.named(meta["command"], cfg), "command": meta["command"], "started": meta["ended"] - meta["seconds"],
                         "seconds": meta["seconds"], "waited": 0, "exit": meta["exit_code"]})
    return sorted(runs, key=lambda r: r["started"])


def commands(runs, limit=10):
    """This project's commands, the slowest first: {"what", "runs", "failed", "usual", "longest", "last", "slow", "waited", "at"}."""
    found = {}
    for r in runs:
        if r["what"] != testqueue.MIXED:
            found.setdefault(r["what"], []).append(r)
    often = {what: rs for what, rs in found.items() if len(rs) >= ENOUGH}
    out = []
    for what, rs in (often or found).items():
        passed, last = [r["seconds"] for r in rs if r["exit"] == 0], rs[-1]
        before = usual(passed[:-1] if last["exit"] == 0 else passed)
        out.append({"what": what, "runs": len(rs), "failed": sum(r["exit"] != 0 for r in rs), "usual": int(median(passed[-LATEST:] or [r["seconds"] for r in rs])),
                    "longest": max(r["seconds"] for r in rs), "last": last["seconds"], "slow": slow(last["seconds"], before),
                    "waited": int(median(r["waited"] for r in rs[-LATEST:])), "at": last["started"] + last["seconds"]})
    return sorted(out, key=lambda c: -c["usual"])[:limit]


def latest(repo, cfg, jobs, runs, limit=15):
    """The runs that ended last, of every project, the newest first, each with its job when its command names one."""
    kinds, out = by_kind(runs), []
    for r in reversed(runs[-limit:]):
        known = kinds.get(kind_of(r))
        out.append({**{k: r[k] for k in ("project", "what", "started", "seconds", "waited", "exit")}, "usual": known and known["usual"], "host": r.get("host"),
                    "job": r["job"] if "job" in r else testqueue.job_in(r["command"], common.worktrees_dir(repo), jobs), "slow": bool(known) and r["seconds"] > max(known["usual"] * 1.5, known["usual"] + 60)})
    return out


def shares(runs, since):
    """Who used the queue after this time: [{"project", "runs", "seconds"}], the most first."""
    found = {}
    for r in runs:
        if r["started"] + r["seconds"] >= since:
            s = found.setdefault(r["project"], {"project": r["project"], "runs": 0, "seconds": 0})
            s["runs"] += 1
            s["seconds"] += r["seconds"]
    return sorted(found.values(), key=lambda s: -s["seconds"])


# ---- which test files are slow ---------------------------------------------------------------------------------------

UNIT = {"ms": 0.001, "s": 1, "m": 60}
# Each gives (name, number, unit). A tool that writes no times (Gradle, Maven with -q) has none to show.
TIMES = [
    (re.compile(r"Time elapsed: (?P<n>[\d.]+) s\b.*? in (?P<name>[\w.$]+)"), "s"),                                              # Surefire
    (re.compile(r"^\s*[✓✔❯×✗]\s+(?:\|[^|]*\|\s+)?(?P<name>\S+\.\w+)\s+\(\d+ tests?[^)]*\)\s+(?P<n>[\d.]+)\s?(?P<u>ms|s)"), None),  # Vitest
    (re.compile(r"^\s*[✓✔✘]\s+\d+\s+(?:\[[^\]]*\] › )?(?P<name>[^\s:]+):\d+.*\((?P<n>[\d.]+)(?P<u>ms|s|m)\)$"), None),            # Playwright
    (re.compile(r"^(?P<n>[\d.]+)s (?:call|setup|teardown)\s+(?P<name>[^\s:]+)::"), "s"),                                          # pytest --durations
    (re.compile(r"^(?:PASS|FAIL)\s+(?P<name>\S+\.\w+)\s+\((?P<n>[\d.]+) ?(?P<u>ms|s)\)"), None),                                  # Jest
    (re.compile(r"^ok\s+(?P<name>\S+)\s+(?P<n>[\d.]+)s\b"), "s"),                                                                 # Go
    (re.compile(r"^[✔✖] (?P<name>.+) \((?P<n>[\d.]+)ms\)$"), "ms"),                                                               # node --test
]
MAYBE = r"Time elapsed: |^( |.\[[0-9;]*m)*(✓|✔|✘|✖|✗|❯|×)( |.\[)|^[0-9.]+s +(call|setup|teardown) |^(.\[[0-9;]*m| )*(PASS|FAIL).*\(|^ok\s"  # for grep: a log can be 300 MB
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def timings(path):
    """{test file (or class, or test): seconds} that the test tools wrote in this log."""
    found = {}
    picked = subprocess.run(["grep", "-a", "-E", "-e", MAYBE, "--", str(path)], capture_output=True, env={**os.environ, "LC_ALL": "C"})
    for raw in picked.stdout.splitlines():
        line = COLOUR.sub("", raw[:1000].decode(errors="replace")).rstrip()
        for pattern, unit in TIMES:
            if m := pattern.search(line):
                try:
                    found[m["name"]] = found.get(m["name"], 0) + float(m["n"]) * UNIT[unit or m["u"]]
                except ValueError:
                    pass  # a version number, say
                break
    return found


_timed = {}  # {(log, when it was written): its timings}: a kept log never changes, and some are hundreds of megabytes


def _metas(results):
    """The kept results' facts, newest first: {"command", "kind", "seconds", "exit_code", "ended", "log"}."""
    out = []
    for path in Path(results).glob("*.json"):
        try:
            data = json.loads(path.read_text())
            out.append({"command": data["command"], "kind": data.get("kind"), "seconds": int(data["seconds"]), "exit_code": data["exit_code"],
                        "ended": path.stat().st_mtime, "log": path.with_suffix(".log")})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda m: -m["ended"])


def files(cfg, results, limit=12):
    """The project's slowest test files by the latest output of each check: {"name", "seconds", "check", "at"}."""
    found, seen = {}, set()
    for meta in _metas(results):
        if meta["command"] in seen:
            continue
        try:
            key = (str(meta["log"]), meta["log"].stat().st_mtime_ns)
            if key not in _timed:
                _timed[key] = timings(meta["log"])
        except OSError:
            continue
        if _timed[key]:
            seen.add(meta["command"])
        for name, seconds in _timed[key].items():
            found.setdefault(name, {"name": name, "seconds": round(seconds, 1), "check": testqueue.named(meta["command"], cfg), "at": meta["ended"]})
    return sorted((f for f in found.values() if f["seconds"] >= 1), key=lambda f: -f["seconds"])[:limit]


# ---- how busy a run is now -------------------------------------------------------------------------------------------


class Load:
    """How much processor and memory a run uses, with every program it started. Asked every few seconds while someone looks at the
    page; the processor is what was used since the last time, so the first answer has none."""

    GAP = 60  # seconds without a look, after which what was seen before says nothing about now

    def __init__(self):
        self.seen = {}  # {pid: (when, processor seconds, since when it did nothing)}

    def of(self, pid):
        """{"cpu": percent of one core or None, "memory": bytes, "busiest": a program's name, "idle": seconds it did nothing}."""
        family, at = self._family(pid), time.time()
        if not family:
            return None
        used = sum(p["used"] for p in family)
        before, idle_since = self.seen.get(pid), None
        cpu = None
        if before and 0 < at - before[0] < self.GAP:
            cpu = max(0, 100 * (used - before[1]) / (at - before[0]))
            idle_since = (before[2] or before[0]) if cpu < 2 else None
        self.seen = {pid: (at, used, idle_since)}  # only one run holds the queue
        big = max(family, key=lambda p: p["memory"])
        return {"cpu": None if cpu is None else round(cpu), "memory": sum(p["memory"] for p in family), "busiest": big["name"],
                "idle": int(at - idle_since) if idle_since else 0}

    @staticmethod
    def _family(pid):
        every, children = {}, {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                text = Path(f"/proc/{name}/stat").read_text(errors="replace")
            except OSError:
                continue  # it ended meanwhile
            rest = text[text.rindex(")") + 2:].split()
            # with the time of the children it has seen end, so that a program that ends takes nothing away from the sum
            every[int(name)] = {"name": text[text.index("(") + 1:text.rindex(")")], "used": sum(map(int, rest[11:15])) / os.sysconf("SC_CLK_TCK"),
                                "memory": int(rest[21]) * os.sysconf("SC_PAGE_SIZE")}
            children.setdefault(int(rest[1]), []).append(int(name))
        family, todo = [], [pid] if pid in every else []
        while todo:
            p = todo.pop()
            family.append(every[p])
            todo += children.get(p, [])
        return family
