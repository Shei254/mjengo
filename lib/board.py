"""What the dashboard shows of a job: the steps from issue to merge and where the job stands on them, what is happening there now, what
it needs from a person, and what happened before. Read from the job's folder, its agents' transcripts and its worker tasks. Writes nothing.
"""

import json
import os
import re
import time
from pathlib import Path

import common
import questions
import repeats
import reruns

STEPS = ["intake", "spec", "build", "gate", "review", "full", "approve", "merge"]
# Where each stage is on that line. A waiting or ended job stands where it stopped (Job.column).
COLUMN = {"queued": "build", "awaiting-merge": "merge", "merging": "merge", "merged": "merge", **{s: s for s in STEPS}}
WAITING = {"needs-info", "needs-human", "awaiting-merge"}  # for a person
ENDED = {"merged", "rejected"}
QUIET_SECONDS = 20 * 60  # a working job with no sign of an agent, a check or a worker for this long
LONG_RUN = 60  # a full run shorter than this was answered from kept results: it says nothing about how long one takes
AGENTS = {"intake": "Intake", "spec-writer": "Spec writer", "researcher": "Researcher", "builder": "Builder", "foreman": "Foreman",
          "approver": "Approver", "retro": "Retro", "reviewer-code": "Code review", "reviewer-ux": "UX review", "reviewer-ui": "UI review",
          "reviewer-security": "Security review"}
WORK_OF = {"intake": ("intake",), "spec": ("spec-writer", "researcher"), "build": ("builder", "foreman", "researcher"),
           "review": ("reviewer-",), "approve": ("approver",)}
REVIEWS = {"code": "code", "ux": "UX", "ui": "UI", "security": "security"}
SUITE_LINE = re.compile(r"^== (.+): exit (\d+) in (\d+)s(?: after (\d+)s of waiting)?( \(kept result)?", re.M)


# ---- the agents' files ---------------------------------------------------------------------------------------------


def head(text):
    """KEY: value lines at the top of an agent's file, up to the first blank line."""
    fields = {}
    for line in (text or "").splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(":")
        fields[key.strip().upper()] = value.strip()
    return fields


def gave_up_place(job):
    """True for a job whose suites failed through no fault of its own. One that was paused on purpose keeps its place."""
    return (job.get("paused") or {}).get("kind") not in (None, "asked")


def section(text, heading):
    m = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", text or "", re.M | re.S)
    return m.group(1).strip() if m else ""


def items(text):
    """The items of a bulleted or numbered list, each with the lines that go on under it."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"(?:[-*]|\d+\.)\s+(.*)", line)
        if m:
            out.append(m.group(1).strip())
        elif out and line.strip():
            out[-1] += " " + line.strip()
    return out


def blocks(text):
    """A text's paragraphs and list items, each as one line; "So:" goes with the paragraph after it."""
    out, item = [], False
    for part in re.split(r"\n\s*\n", (text or "").strip()):
        for line in part.splitlines():
            m = re.match(r"(?:[-*]|\d+\.)\s+(.*)", line)
            if m or line == part.splitlines()[0]:
                if not m and out and not item and out[-1].endswith(":"):
                    out[-1] += " " + line.strip()
                else:
                    out.append((m.group(1) if m else line).strip())
                item = bool(m)
            else:
                out[-1] += " " + line.strip()
    return [b for b in out if b]


def count(n, thing, many=None):
    return f"{n} {thing if n == 1 else many or thing + 's'}"


def listed(words):
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1] if words else ""


def clock(at):
    return time.strftime("%H:%M", time.localtime(at))


def union(spans):
    """Seconds covered by at least one of the spans."""
    total, end = 0, None
    for a, b in sorted(spans):
        if end is None or a > end:
            total, end = total + b - a, b
        elif b > end:
            total, end = total + b - end, b
    return total


def suites(log):
    """[{"name", "exit", "seconds", "waited", "kept"}] of a gate's log."""
    return [{"name": n, "exit": int(code), "seconds": int(s), "waited": int(w or 0), "kept": bool(kept)} for n, code, s, w, kept in SUITE_LINE.findall(log or "")]


def alive(pid, word):
    """True when this process runs and has `word` in its command line: a number alone can belong to another program by now."""
    try:
        return word in Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode(errors="replace")
    except (OSError, ValueError, TypeError):
        return False


def usual_full_run(folders):
    """The middle of the latest full runs' seconds, without their waits in the test queue, or None before there was one."""
    runs = []
    for f in (p for folder in folders for p in folder.glob("round-*/*-checks.md")):
        m = re.search(r"factory-full-checks passed in (\d+)s", f.read_text(errors="replace"))
        log = f.with_suffix(".log")
        took = int(m.group(1)) - sum(s["waited"] for s in suites(log.read_text(errors="replace") if log.exists() else "")) if m else 0
        if took >= LONG_RUN:
            runs.append((f.stat().st_mtime, took))
    last = sorted(s for _, s in sorted(runs)[-5:])
    return last[len(last) // 2] if last else None


# ---- the steps themselves ------------------------------------------------------------------------------------------


def agent_model(name):
    """The model an agent's file asks for, as a name to show."""
    m = re.search(r"^model:\s*(\S+)", (common.plugin_root() / "agents" / f"{name}.md").read_text(), re.M)
    return m.group(1).capitalize() if m else "Claude"


def steps(cfg, hosted):
    """[{"key", "name", "who", "what"}]: the way of every job in this project, from its settings."""
    workers = bool(set(cfg["workers"]["sources"]) - {"claude"})
    base, auto = cfg["base_branch"], cfg["merge"]["auto"]
    change = "pull request" if hosted else "branch"
    rows = [
        ("intake", "Intake", agent_model("intake"), "Decides whether the issue is clear enough to build, and how risky it is."),
        ("spec", "Spec", agent_model("spec-writer"), "Writes what to build: the acceptance criteria and the files it changes."),
        ("build", "Build", "foreman and workers", "A foreman splits the work into small tasks. Workers build them; the foreman checks and "
         "merges each one.") if workers else
        ("build", "Build", agent_model("builder"), f"Writes the code and its tests on the job's own branch{' and opens the pull request' if hosted else ''}."),
        ("gate", "Gate", "script", "Runs the tests the change touches. If one fails, the job goes back to Build."),
        ("review", "Review", "an agent per concern", "Code is always reviewed; UX, UI and security when the change touches them. "
         "If one asks for changes, the job goes back to Build."),
        ("full", "Full run", "script", f"Runs every test suite on the change with the newest {base} merged in."),
        ("approve", "Approve", agent_model("approver"), "Reads the whole change against the spec. It approves it, or asks you."),
        ("merge", "Merge", "script" if auto else "you", f"Catches up with {base}, tests again if it moved, and merges the {change}."
         + (f" It leaves that to you when the change touches a held path or CI on {base} is red." if auto else " It starts when you say so.")),
    ]
    return [dict(zip(("key", "name", "who", "what"), r)) for r in rows]


# ---- one job -------------------------------------------------------------------------------------------------------


class Job:
    """One job as the page shows it. passes: its agents' (transcripts.Passes); tasks: its worker tasks; queue: the test queue's
    entries, the holder first; usual: how long a full run takes; names: {job id: "#12"} to name other jobs by; remote: what runs or
    waits on other machines (lib/remoteruns.py); blocker: (job id, file) that keeps a queued job waiting now (lib/claims.py), None when its
    files are free, False when that can't be told."""

    def __init__(self, folder, data, cfg, passes=(), tasks=(), queue=(), usual=None, names=None, remote=(), blocker=None):
        self.dir, self.data, self.cfg = Path(folder), data, cfg
        self.passes, self.tasks, self.queue, self.usual, self.names = list(passes), list(tasks), list(queue), usual, names or {}
        self.remote, self.blocker = list(remote), blocker
        self.now = time.time()
        self.id, self.issue, self.stage, self.round = data["id"], data["issue"], data["stage"], data.get("round") or 0
        self.visits = self._visits()

    # -- files --

    def text(self, name):
        try:
            return (self.dir / name).read_text(errors="replace")
        except OSError:
            return ""

    def at(self, name):
        try:
            return (self.dir / name).stat().st_mtime
        except OSError:
            return None

    def reviews(self, n):
        """{reviewer: "PASS", "CHANGES" or "pending"} of round n."""
        wanted = list(((self.data.get("agents") or {}).get("reviewers") or {})) if n == self.round else []
        there = {p.stem.removeprefix("review-"): head(p.read_text(errors="replace")).get("VERDICT", "pending")
                 for p in sorted((self.dir / f"round-{n}").glob("review-*.md"))}
        return {r: there.get(r, "pending") for r in [*wanted, *(r for r in there if r not in wanted)]}

    def findings(self, n, reviewer):
        return repeats.findings(self.text(f"round-{n}/review-{reviewer}.md"))

    def passed(self, n):
        r = self.reviews(n)
        return bool(r) and all(v == "PASS" for v in r.values())

    # -- when it was where --

    def step(self):
        """The stage, or `full` while every suite runs: that happens inside the stage `review`."""
        return "full" if self.stage == "review" and self.passed(self.round) else self.stage

    def _visits(self):
        """[{"step", "round", "from", "to"}] in order; "to" is None where the job is now. From the steps job.json records, and for
        what came before there were any (jobs of versions before 0.5.0) from when the agents' files were written."""
        noted = [(s["step"], s.get("round") or 0, common.epoch(s["at"])) for s in self.data.get("steps") or []]
        first = noted[0][2] if noted else None
        starts = [s for s in self._from_files() if first is None or s[2] < first] + noted
        out = []
        for i, (step, rnd, at) in enumerate(starts):
            to = starts[i + 1][2] if i + 1 < len(starts) else at if step in ENDED else None
            if out and out[-1]["step"] == step and out[-1]["round"] == rnd:
                out[-1]["to"] = to
            else:
                out.append({"step": step, "round": rnd, "from": at, "to": to})
        return out

    def _from_files(self):
        start = common.epoch(self.data.get("started"))
        if start is None:
            return []
        out = [("intake", 0, start)]

        def reach(step, rnd, at):
            if at is not None:
                out.append((step, rnd, max(at, out[-1][2])))

        def ran(name):
            """When the gate behind this file started: it is written at the end and says how long it took."""
            m = re.search(r"(?:passed|failed with exit \d+) in (\d+)s", self.text(name))
            return self.at(name) - (int(m.group(1)) if m else 0) if self.at(name) else None

        if head(self.text("intake.md")).get("DECISION") == "ACCEPT":
            reach("spec", 0, self.at("intake.md"))
        if self.round or self.stage == "queued":
            reach("build" if self.round else "queued", self.round and 1, self.at("spec.md"))
        for n in range(1, self.round + 1):
            rd = f"round-{n}"
            reach("gate", n, ran(f"{rd}/checks.md"))
            if head(self.text(f"{rd}/checks.md")).get("GATE") == "PASS":
                reach("review", n, self.at(f"{rd}/checks.md"))
            if self.passed(n):
                reach("full", n, max(self.at(f"{rd}/review-{r}.md") for r in self.reviews(n)))
            if head(self.text(f"{rd}/full-checks.md")).get("GATE") == "PASS":
                reach("approve", n, self.at(f"{rd}/full-checks.md"))
            if n < self.round:
                told = [self.at(f"{rd}/{f}") for f in ("checks.md", "full-checks.md", "merge-failed.md")]
                told += [p.stat().st_mtime for p in (self.dir / rd).glob("review-*.md")]
                reach("build", n + 1, max((t for t in told if t), default=None))
        if self.stage in {"awaiting-merge", "merging", "merged"} and out[-1][0] == "approve":
            reach("awaiting-merge", self.round, self.at("decision.md"))
        if self.stage in {"merging", "merged"}:
            reach("merging", self.round, ran(f"round-{self.round}/merge-checks.md"))
        if out[-1][0] != self.step():
            reach(self.step(), self.round, common.epoch(self.data.get("ended")) or self.at("build.md" if self.stage == "gate" else "job.json"))
        return out

    def column(self):
        """The step the job stands at; for one that waits for a person or was rejected, the step it stopped at."""
        step = self.step()
        if step in COLUMN:
            return COLUMN[step]
        before = [v["step"] for v in self.visits if v["step"] in COLUMN]
        if step == "needs-human" and self.data.get("steps") is None:  # nothing recorded where it stopped
            rd = f"round-{self.round}"
            if self.at(f"{rd}/merge-checks.md"):
                return "merge"
            if head(self.text("build.md")).get("STATUS") == "BLOCKED":
                return "build"
        return COLUMN[before[-1]] if before else "intake"

    def spans_in(self, visit):
        """When agents and workers were at work during one visit, clipped to it."""
        lo, hi = visit["from"], visit["to"] or self.now
        kinds = WORK_OF.get(visit["step"], ())
        found = [(a, self.now if p["live"] and i == len(p["spans"]) - 1 else b) for p in self.passes
                 if p["agent"].startswith(kinds) and kinds for i, (a, b) in enumerate(p["spans"])]
        if visit["step"] == "build":
            found += [(t["started"], t.get("ended") or self.now) for task in self.tasks for t in task["tries"]]
        return [(max(a, lo), min(b, hi)) for a, b in found if b > lo and a < hi]

    def worked(self, visit):
        """Seconds of work in a visit: a session that was closed for the night in between doesn't count, where that is known."""
        whole = (visit["to"] or self.now) - visit["from"]
        spans = self.spans_in(visit)
        return min(union(spans), whole) if spans else whole

    # -- the worker tasks of a round --

    def tasks_of(self, n):
        starts = {v["round"]: v["from"] for v in reversed(self.visits) if v["step"] == "build"}
        lo = starts.get(n, 0) if n > 1 else 0
        hi = starts.get(n + 1, float("inf"))
        return [t for t in self.tasks if lo <= t["created"] < hi and t["state"] != "cancelled"]

    # -- what goes on now --

    def running_checks(self):
        """What the gate says of the checks it is running, or None when none runs."""
        try:
            run = json.loads(self.text(f"round-{self.round}/running.json"))
        except ValueError:
            return None
        return run if alive(run.get("pid"), "factory-gate") else None

    def waits_for_turn(self):
        """True while its full run or its merge waits for another job's: they take turns within a project."""
        try:
            return alive(json.loads(self.text(f"round-{self.round}/turn.json")).get("pid"), "factory-job")
        except ValueError:
            return False

    def in_queue(self):
        """The job's first entry in the machine's test queue, with its place in it: 0 runs, 1 is next."""
        return next(((i, e) for i, e in enumerate(self.queue) if e.get("job") == self.id), None)

    def queue_wait(self):
        """A sentence when a test of this job waits behind another run."""
        if self.waits_for_turn():
            return "It waits its turn: one job of this project at a time runs every suite."
        mine = self.in_queue()
        if not mine or mine[0] == 0:
            away = [r for r in self.remote if r["job"] == self.id]
            waits = away and not mine and not any(r["running"] for r in away)
            return f"Its tests wait for a free place on {away[0]['host']}." if waits else None
        holder = self.queue[0]
        place = "next in line" if mine[0] == 1 else f"number {mine[0]} in line"
        return f"Its tests wait in this machine's test queue, {place}. {self.holder(holder)} has held it since {clock(holder['since'])}."

    def holder(self, entry):
        if entry["job"]:
            return "This job" if entry["job"] == self.id else f"The job for {self.names.get(entry['job'], entry['job'])}"
        return f"A CI run of {entry['project']}" if entry["kind"] == "ci" else f"Another run in {entry['project']}"

    def last_sign(self):
        """When something last worked on this job, or None when something is at it right now."""
        if any(r["job"] == self.id for r in self.remote) or self.in_queue() or self.running_checks() or self.waits_for_turn() or any(t["state"] == "claimed" for t in self.tasks):
            return None
        signs = [p["last"] for p in self.passes if p["last"]] + [self.at("job.json"), self.visits[-1]["from"] if self.visits else None]
        return max((s for s in signs if s), default=None)

    def paused(self):
        """{"kind", "why", ...} while a suite that fails through no fault of this job keeps it from going on, or (kind "asked") while the
        orchestrator leaves it on purpose, else None."""
        return self.data.get("paused") if self.stage not in WAITING | ENDED else None

    def quiet(self):
        """Seconds without a sign of work, once that is long enough to wonder; else None. Only for a job that should be moving."""
        if self.stage in WAITING | ENDED | {"queued"} or self.paused():
            return None
        last = self.last_sign()
        return self.now - last if last and self.now - last > QUIET_SECONDS else None

    def research_open(self):
        return (self.dir / "questions.md").exists() or len(list(self.dir.glob("questions-*.md"))) > (self.data.get("researched") or 0)

    def why_back(self, n):
        """Why round n was needed: {"from": the step that sent the job back, "text"}, or None for the first."""
        if n < 2:
            return None
        rd = f"round-{n - 1}"
        ended = max((self.at(f"{rd}/{p.name}") or 0 for p in (self.dir / rd).glob("*.md")), default=0)
        until = next((v["from"] for v in self.visits if v["step"] == "build" and v["round"] == n), self.now) + 60
        if any(ended < p.stat().st_mtime <= until for p in self.dir.glob("feedback-*.md")):
            return {"from": "merge", "text": "you asked for changes"}
        if self.at(f"{rd}/merge-failed.md"):
            return {"from": "merge", "text": "it no longer fitted " + self.cfg["base_branch"]}
        if head(self.text(f"{rd}/full-checks.md")).get("GATE") == "FAIL":
            red = [s["name"] for s in suites(self.text(f"{rd}/full-checks.log")) if s["exit"]]
            return {"from": "full", "text": f"{listed(red)} failed" if red else "the full run failed"}
        asked = {r: len(self.findings(n - 1, r)) for r, v in self.reviews(n - 1).items() if v == "CHANGES"}
        if asked:
            return {"from": "review", "text": f"{listed(REVIEWS.get(r, r) for r in asked)} review asked for {count(sum(asked.values()), 'change')}"}
        red = [s["name"] for s in suites(self.text(f"{rd}/checks.log")) if s["exit"]]
        return {"from": "gate", "text": f"{listed(red)} failed" if red else "its tests failed"}

    def sentence(self):
        """What is happening to the job, as one would tell a colleague."""
        step, n = self.step(), self.round
        if self.paused() and self.paused()["kind"] == "asked":
            return f"Paused on purpose since {clock(common.epoch(self.paused()['at']))}: {self.paused()['why']}. It keeps its round and its place."
        if self.paused():
            return f"Paused: {self.paused()['why']}. It keeps its round" + (
                f" and goes on when {self.cfg['base_branch']} changes." if self.paused()["kind"] == "broken" else ".")
        if step in ("intake", "spec", "build") and self.research_open():
            return "An agent asked for facts from outside the project. The researcher is looking them up."
        if step == "intake":
            return "The intake agent is reading the issue to decide whether it can be built."
        if step == "needs-info":
            done = self.answered()
            if done:
                return f"Answered. It can't go on yet: {done['why'].rstrip('.')}." if done["why"] else "Answered. Starts when a place is free."
            return "It asked a question on the issue and goes on when that is answered."
        if step == "spec":
            return "The spec writer is working out what exactly to build."
        if step == "queued":
            if self.blocker is False:
                return "It waits for another job, which changes the same files."
            if not self.blocker:  # job.json names the job it was first queued behind, which may have merged long ago
                return "The files it waited for are free. It starts when there is a place for it."
            other, path = self.blocker
            return f"It waits for the job for {self.names.get(other, other)}, which changes the same file: {path}."
        if step == "build":
            return self._building()
        if step in ("gate", "full"):
            return self._checking(step)
        if step == "review":
            r = self.reviews(n)
            named = lambda verdict: listed(REVIEWS.get(k, k) for k, v in r.items() if v == verdict)
            parts = [f"{named('PASS')} passed" if named("PASS") else "", f"{named('CHANGES')} asked for changes" if named("CHANGES") else "",
                     f"{named('pending')} still reading" if named("pending") else ""]
            said = ", ".join(p for p in parts if p)
            if "pending" in r.values():
                return f"The reviewers are reading the change: {said}."
            return f"The reviews are in: {said}. It goes back to Build."
        if step == "approve":
            return "The approver is reading the whole change against the spec."
        if step == "awaiting-merge":
            return ("Your answers ask for no change. It waits for you to merge it." if self.settled() else "Approved. It waits for you to merge it.") + self.held()
        if step == "merging":
            run = self.running_checks()
            done = self._progress(run) if run else ""
            return f"It is being merged: brought up to {self.cfg['base_branch']}, then tested again.{done}"
        if step == "needs-human":
            return "It stopped and needs your decision."
        if step == "merged":
            return f"Merged into {self.cfg['base_branch']}."
        return "Rejected: " + (self.reason() or "see intake.md")

    def _building(self):
        n, tasks = self.round, self.tasks_of(self.round)
        back = self.why_back(n)
        lead = f"Round {n}, because {back['text']}. " if back else ""
        if not tasks:
            who = "The foreman is splitting the work into tasks." if set(self.cfg["workers"]["sources"]) - {"claude"} else \
                "The builder is writing the code and its tests."
            return lead + (who if not back else "The fix is being written.")
        states = [t["state"] for t in tasks]
        done = states.count("merged")
        parts = [f"{states.count('claimed')} being built" if "claimed" in states else "",
                 f"{states.count('done')} with the foreman to check" if "done" in states else "",
                 f"{states.count('foreman')} built by the foreman itself" if "foreman" in states else "",
                 f"{states.count('blocked')} blocked" if "blocked" in states else "",
                 f"{states.count('ready')} waiting for a worker or another task" if "ready" in states else ""]
        rest = ", ".join(p for p in parts if p)
        if not rest:
            return lead + f"{'The only task is' if len(tasks) == 1 else f'All {len(tasks)} tasks are'} done. The foreman is finishing the change."
        return lead + f"{done} of {count(len(tasks), 'task')} done: {rest}."

    @staticmethod
    def _progress(run):
        checks = run.get("checks") or []
        done = [c for c in checks if c["state"] == "done"]
        on = [c["name"] for c in checks if c["state"] == "running"]
        red = [c["name"] for c in done if c.get("exit")]
        return (f" {len(done)} of {len(checks)} done" + (f", now {listed(on)}" if on else "") + (f"; {listed(red)} failed" if red else "") + "."
                if checks else "")

    def _checking(self, step):
        run = self.running_checks()
        if step == "gate":
            return "The tests for the changed files are running." + (self._progress(run) if run else "")
        if run or (self.in_queue() or [None])[0] == 0 or any(r["job"] == self.id and r["running"] for r in self.remote):
            return "Every test suite is running on the change." + (self._progress(run) if run else "")
        return "Every review passed. Every test suite runs next, on the change with the newest " + self.cfg["base_branch"] + "."

    def reason(self):
        """Why the job was rejected, in a sentence or two."""
        said = [l for l in self.text("rejection.md").splitlines()[1:] if l.strip()]
        return " ".join(said) if said else " ".join(items(section(self.text("intake.md"), "Summary"))[:3])

    # -- what a person has to do --

    def unchecked(self):
        """Acceptance criteria build.md leaves open: what the factory could not check itself."""
        return [i[3:].strip() for i in items(section(self.text("build.md"), "Acceptance criteria")) if i.startswith("[ ]")]

    def settled(self):
        """True when the approver asked, and a person's answers on the dashboard sent the job on to its merge."""
        return self.stage == "awaiting-merge" and self.text("decision.md").startswith("ESCALATE")

    def held(self):
        """Why the factory left an approved job's merge to a person although merge.auto is on, as a sentence to add, or ""."""
        why = self.data.get("held_because") if self.stage == "awaiting-merge" else None
        return f" The factory didn't merge it by itself: {why}." if why else ""

    def ask(self):
        """What the page can take an answer to (questions.asked), with "given": the answers that wait for the factory, or None."""
        ask = questions.asked(self.dir, self.stage)
        return {**ask, "given": questions.pending(self.dir, self.data)} if ask else None

    def answered(self):
        """What a person answered to the question of a job that can't go on yet: {"at", "why", "answers": [{"title", "text"}]}, or None. The answers are
        on the issue, so the job needs nobody for them."""
        ask = questions.asked(self.dir, self.stage) if self.stage == "needs-info" else None
        done = questions.recorded(ask, self.data)
        return done and {"at": done["at"], "why": done.get("why"), "answers": [
            {"title": q["title"], "text": a["text"] if "text" in a else q["options"][a["option"]]["text"]} for q, a in zip(ask["questions"], done["answers"])]}

    def needs(self):
        """{"what", "why": [text], "file": where the rest of it is, "check": [text], "do": [{"say"} or {"open", "label"}], "ask"}, or None
        when it needs nobody."""
        link = {"open": self.data["pr_url"], "label": f"Pull request #{self.data['pr']}"} if self.data.get("pr") else None
        issue = {"open": self.data["issue_url"], "label": f"Issue #{self.issue}"} if self.data.get("issue_url") else None
        if self.stage == "awaiting-merge":
            settled = self.settled()
            return {"what": "Your answers ask for no change. Merge it when you're ready." if settled else "Approved. Merge it when you're ready.",
                    "why": [t for t in [self.held().strip()] if t] + items(section(self.text("decision.md"), "Summary"))[:3],
                    "file": "decision.md", "check": [] if settled else self.unchecked(), "do": [d for d in ({"say": f"/factory merge {self.issue}"}, link) if d]}
        if self.stage == "needs-human":
            text, ask = self.text("decision.md"), self.ask()
            drop = ask and any(o["drop"] and o["recommended"] for q in ask["questions"] for o in q["options"])  # then a merge is no advice to give
            can = [{"say": f"/factory merge {self.issue}", "label": "Or merge it as it is"}] if ask and ask["mergeable"] and not drop else []
            looks = ask and any(q["check"] for q in ask["questions"])  # then its own questions say what to look at
            return {"what": "It needs your decision.", "file": "decision.md" if text else None, "ask": ask,
                    "why": blocks(section(text, "Why"))[:5] if section(text, "For the human") else [],  # without that section the question holds the reason
                    "check": self.unchecked() if can and not looks else [],
                    "do": [*can, *([] if ask else [{"say": f"/factory #{self.issue}: ", "label": "Tell it what to change"}]), *([link] if link else [])]}
        if self.stage == "needs-info" and self.answered():
            return None
        if self.stage == "needs-info":
            ask = self.ask()
            return {"what": "It asked a question.", "why": [], "check": [], "ask": ask,
                    "do": [d for d in (issue, None if ask else {"say": "/factory run", "label": "Then go on"}) if d]}
        if self.paused() and self.paused()["kind"] != "asked":
            broken = self.paused()["kind"] == "broken"
            return {"what": f"Its tests are red on {self.cfg['base_branch']} too." if broken else "A test suite ran out of time twice.", "check": [],
                    "why": [f"{self.paused()['why'][:1].upper()}{self.paused()['why'][1:]}.",
                            f"Fix it on {self.cfg['base_branch']} and the job goes on with the next /factory run. If it passes by now, try again." if broken else
                            "That says nothing about the change. Try again when the machine that runs the tests is less busy."],
                    "file": f"round-{self.round}/{self.paused()['mode']}-checks.md", "do": [{"say": f"/factory run {self.issue}", "label": "Try again"}]}
        if self.quiet():
            return {"what": f"No sign of work since {clock(self.last_sign())}.", "check": [],
                    "why": ["If the Claude session that runs the factory was closed, this job waits for a new one."],
                    "do": [{"say": "/factory run"}]}
        return None

    # -- the line of steps --

    def cells(self):
        """[{"state", "seconds", "notes": [[text, tone]]}] for each of STEPS. State: done, now, you, wait, quiet, stopped or todo."""
        here = STEPS.index(self.column())
        mine = {"queued": "wait", "rejected": "stopped", "merged": "done"}.get(self.stage) or (
            "wait" if self.paused() or self.answered() else "you" if self.stage in WAITING else "quiet" if self.quiet() else "now")
        spent = {}
        for v in self.visits:
            col = COLUMN.get(v["step"])
            if col and v["step"] not in WAITING | {"queued"}:
                spent[col] = spent.get(col, 0) + self.worked(v)
        out = []
        for i, key in enumerate(STEPS):
            state = "done" if i < here else mine if i == here else "todo"
            out.append({"state": state, "seconds": int(spent[key]) if key in spent and state != "todo" else None,
                        "notes": getattr(self, f"_{key}_notes")() if state != "todo" else []})
        return out

    def _intake_notes(self):
        h = head(self.text("intake.md"))
        said = {"ACCEPT": ["accepted", "ok"], "REJECT": ["rejected", "bad"], "NEEDS-INFO": ["answered", "ok"] if self.answered() else ["asked you", "you"]}.get(h.get("DECISION"))
        return ([said] if said else []) + ([[f"{h['RISK']} risk", "risk" if h["RISK"] == "high" else ""]] if said and h.get("RISK") else [])

    def _spec_notes(self):
        text = self.text("spec.md")
        files, wanted = len(items(section(text, "Files"))), len(items(section(text, "Acceptance criteria")))
        return [[n, ""] for n in (count(files, "file") if files else "", count(wanted, "criterion", "criteria") if wanted else "") if n]

    def _build_notes(self):
        tasks = self.tasks_of(self.round)
        done = sum(t["state"] == "merged" for t in tasks)
        return [[f"{done} of {count(len(tasks), 'task')}", ""]] if tasks else []

    def _gate_notes(self):
        ran = suites(self.text(f"round-{self.round}/checks.log"))
        red = [s["name"] for s in ran if s["exit"]]
        verdict = head(self.text(f"round-{self.round}/checks.md")).get("GATE")
        if verdict:
            return [[f"{listed(red)} failed", "bad"]] if red else [["passed", "ok"]] if verdict == "PASS" else [["failed", "bad"]]
        return self._run_notes()

    def _run_notes(self):
        checks = (self.running_checks() or {}).get("checks") or []
        return [[f"{sum(c['state'] == 'done' for c in checks)} of {count(len(checks), 'check')}", ""]] if checks else []

    def _review_notes(self):
        tone = {"PASS": "ok", "CHANGES": "bad"}
        return [[REVIEWS.get(r, r), tone.get(v, "run")] for r, v in self.reviews(self.round).items()]

    def _full_notes(self):
        verdict = head(self.text(f"round-{self.round}/full-checks.md")).get("GATE")
        return [["passed", "ok"]] if verdict == "PASS" else [["failed", "bad"]] if verdict else self._run_notes()

    def _approve_notes(self):
        said = self.text("decision.md").split("\n", 1)[0].strip() if self.stage != "approve" else ""
        return {"APPROVE": [["approved", "ok"]], "ESCALATE": [["asks you", "you"]]}.get(said, [])

    def _merge_notes(self):
        return {"awaiting-merge": [["yours to merge", "you"]], "merged": [["merged", "ok"]]}.get(self.stage, self._run_notes())

    # -- the whole of it --

    def waited_for_you(self):
        return int(sum((v["to"] or self.now) - v["from"] for v in self.visits if v["step"] in WAITING))

    def row(self):
        """What the overview shows."""
        d, here = self.data, self.visits[-1] if self.visits else None
        spent = sum(self.worked(v) for v in self.visits if v["step"] not in WAITING | ENDED | {"queued"})
        done = self.stage in ENDED
        back = self.why_back(self.round)
        return {
            "id": self.id, "issue": self.issue, "title": d["title"], "issue_url": d.get("issue_url"), "pr": d.get("pr"),
            "pr_url": d.get("pr_url"), "stage": self.stage, "step": self.step(), "column": self.column(), "round": self.round,
            "round_limit": d.get("round_limit"), "risk": (d.get("intake") or {}).get("risk"), "cells": self.cells(),
            "back": {**back, "round": self.round} if back and not done else None, "text": self.sentence(),
            "paused": (self.paused() or {}).get("kind"), "since": here["from"] if here else None, "usual": self.usual if self.step() in ("full", "merging") else None,
            "queue": None if done else self.queue_wait(), "needs": self.needs(), "answered": self.answered(), "cost": d.get("cost_usd"),
            "unpriced": d.get("unpriced_models") or [], "started": common.epoch(d.get("started")), "ended": common.epoch(d.get("ended")),
            "worked": int(spent), "waited": self.waited_for_you(),
        }

    # -- the job's own page --

    def detail(self):
        return {**self.row(), "branch": self.data["branch"], "worktree": self.data["worktree"] if Path(self.data["worktree"]).exists() else None,
                "surfaces": (self.data.get("intake") or {}).get("surfaces") or [], "tickets": self.data.get("tickets") or [],
                "events": self.events(), "lanes": self.lanes(), "tasks": [task_row(t, self.tasks) for t in self.tasks],
                "agents": self.agents(), "files": self.files()}

    def files(self):
        out = []
        for p in sorted(self.dir.rglob("*")):
            rel = p.relative_to(self.dir).as_posix()
            if p.is_file() and p.name not in ("running.json", "turn.json") and not any(part.startswith(".") for part in p.relative_to(self.dir).parts) and p.suffix in (".md", ".log", ".json"):
                out.append(rel)
        return out

    def agents(self):
        """[{"name", "model", "cost", "tokens", "passes"}], the dearest first."""
        rows = {}
        for p in self.passes:
            r = rows.setdefault((p["agent"], p["model"]), {"name": AGENTS.get(p["agent"], p["agent"]), "model": p["model"], "cost": 0.0,
                                                           "tokens": 0, "passes": 0, "unpriced": False})
            r["cost"] += p["cost"]
            r["tokens"] += p["tokens"]
            r["passes"] += len(p["spans"])
            r["unpriced"] |= bool(p["unpriced"])
        return sorted(rows.values(), key=lambda r: -r["cost"])

    def lanes(self):
        """[{"name", "kind": agent, worker or test, "bars": [{"from", "to", "text", "tone"}]}]: who was at work when."""
        rows = {}

        def bar(name, kind, a, b, text, tone=""):
            rows.setdefault(name, {"name": name, "kind": kind, "bars": []})["bars"].append({"from": a, "to": max(a, b), "text": text, "tone": tone})

        for p in self.passes:
            for i, (a, b) in enumerate(p["spans"]):
                live = p["live"] and i == len(p["spans"]) - 1
                bar(AGENTS.get(p["agent"], p["agent"]), "agent", a, self.now if live else b, p["model"] or "", "now" if live else "")
        for t in self.tasks:
            for x in t["tries"]:
                tone = "" if x.get("outcome") == "done" else "now" if not x.get("ended") else "bad"
                bar(f"Worker {x['by']}", "worker", x["started"], x.get("ended") or self.now,
                    f"{t['title']} ({(x.get('model') or 'default model').split('/')[-1]})", tone)
        for v in self.visits:
            if v["step"] in ("gate", "full", "merging"):
                name = {"gate": "The change's tests", "full": "Every suite", "merging": "Merge"}[v["step"]]
                bar(name, "test", v["from"], v["to"] or self.now, f"round {v['round']}", "" if v["to"] else "now")
        return sorted(rows.values(), key=lambda r: r["bars"][0]["from"])

    def events(self):
        """What happened, step by step: [{"step", "round", "from", "to", "worked", "title", "tone", "points", "files", "by", "cost"}]. A
        point is {"text"} and, where there are, "tone", "more" (texts under it) and "file"."""
        out = []
        for v in self.visits:
            what = getattr(self, f"_told_{v['step'].replace('-', '_')}", lambda v: {"title": v["step"]})(v)
            kinds = WORK_OF.get(v["step"])
            lo, hi = v["from"] - 5, (v["to"] or self.now) + 5
            mine = [p for p in self.passes if kinds and p["agent"].startswith(kinds) and lo <= p["spans"][0][0] <= hi]
            out.append({"step": v["step"], "column": COLUMN.get(v["step"]), "round": v["round"], "from": v["from"], "to": v["to"],
                        "worked": int(self.worked(v)), "tone": "", "points": [], "files": [],
                        "by": sorted({p["model"] for p in mine if p["model"]}), "cost": sum(p["cost"] for p in mine) if mine else None, **what})
        return out

    def _told_intake(self, v):
        text = self.text("intake.md")
        h = head(text)
        title = {"ACCEPT": "Accepted", "REJECT": "Rejected", "NEEDS-INFO": "Asked the author"}.get(h.get("DECISION"), "Reading the issue")
        if h.get("RISK") and h.get("DECISION") == "ACCEPT":
            touches = [s for s in (self.data.get("intake") or {}).get("surfaces") or []]
            title += f": {h['RISK']} risk" + (f", touches {listed(REVIEWS.get(s, s) for s in touches)}" if touches else "")
        return {"title": title, "tone": "bad" if h.get("DECISION") == "REJECT" else "", "points": self._summary(text), "files": self._have("issue.md", "intake.md")}

    def _summary(self, text):
        return [{"text": t} for t in items(section(text, "Summary"))]

    def _have(self, *names):
        return [n for n in names if (self.dir / n).exists()]

    def _research(self):
        out = []
        for q in sorted(self.dir.glob("questions-*.md")):
            k = q.stem.split("-")[1]
            asked, answers = len(items(q.read_text(errors="replace"))), self.text(f"research-{k}.md")
            found = len(re.findall(r"^ANSWER: FOUND\s*$", answers, re.M))
            out.append({"text": f"Asked the researcher {count(asked, 'question')}: " + (f"{found} answered from official sources." if answers else "not back yet."),
                        "file": f"research-{k}.md" if answers else q.name})
        return out

    def _told_spec(self, v):
        text = self.text("spec.md")
        notes = [n for n, _ in self._spec_notes()]
        return {"title": f"Spec written: {listed(notes)}" if v["to"] and notes else "Writing the spec",
                "points": self._summary(text) + self._research(), "files": self._have("spec.md", "plan.md")}

    def _told_queued(self, v):
        return {"title": "Waited for another job's files" if v["to"] else self.sentence()}

    def _told_build(self, v):
        n, tasks, back = v["round"], self.tasks_of(v["round"]), self.why_back(v["round"])
        points = [{"text": f"Sent back: {back['text']}."}] if back else []
        if n == self.round and v["to"]:
            points += self._summary(self.text("build.md"))
        if tasks:
            again = sum(t["rework"] for t in tasks)
            points.append({"text": f"{count(len(tasks), 'worker task')}: {sum(t['state'] == 'merged' for t in tasks)} accepted"
                           + (f", {count(again, 'time')} sent back to a worker" if again else "") + "."})
        return {"title": f"{'Built' if v['to'] else 'Building'}{f', round {n}' if n > 1 else ''}", "points": points, "files": self._have("build.md") if n == self.round else []}

    def _ran(self, v, name, title):
        rd = f"round-{v['round']}"
        verdict = head(self.text(f"{rd}/{name}.md")).get("GATE")
        points = [{"text": f"{s['name']}: {'failed' if s['exit'] else 'passed'}", "tone": "bad" if s["exit"] else "ok",
                   "seconds": None if s["kept"] else s["seconds"], "waited": s["waited"], "kept": s["kept"]} for s in suites(self.text(f"{rd}/{name}.log"))]
        for v in reruns.read(self.dir / rd / f"{name}.json")["suites"]:
            points.append({"text": f"{v['suite']} {reruns.SAYS[v['verdict']]}", "tone": "", "more": v["tests"]})
        said = {"PASS": "passed", "BROKEN": f"red on {self.cfg['base_branch']} too", "TIMEOUT": "ran out of time", None: "running"}.get(verdict, "failed")
        return {"title": f"{title} {said}", "tone": {"PASS": "ok", "FAIL": "bad"}.get(verdict, ""),
                "points": points, "files": self._have(f"{rd}/{name}.md", f"{rd}/{name}.log")}

    def _told_gate(self, v):
        return self._ran(v, "checks", "The change's tests")

    def _told_full(self, v):
        return self._ran(v, "full-checks", "Every suite")

    def _told_merging(self, v):
        return {**self._ran(v, "merge-checks", "Tests on the newest " + self.cfg["base_branch"]), **({"title": "Merging"} if not v["to"] else {})}

    def _told_review(self, v):
        n, r = v["round"], self.reviews(v["round"])
        points = []
        for name, verdict in r.items():
            asked = self.findings(n, name) if verdict == "CHANGES" else []
            said = {"PASS": "passed", "CHANGES": f"asked for {count(len(asked), 'change')}"}.get(verdict, "still reading")
            label = REVIEWS.get(name, name)
            points.append({"text": f"{label[0].upper()}{label[1:]}: {said}", "tone": {"PASS": "ok", "CHANGES": "bad"}.get(verdict, "run"), "more": asked,
                           "file": f"round-{n}/review-{name}.md" if verdict != "pending" else None})
        bad = any(v == "CHANGES" for v in r.values())
        title = "Reviewers asked for changes" if bad else "Every review passed" if r and "pending" not in r.values() else "Being reviewed"
        return {"title": title, "tone": "bad" if bad else "ok" if title.startswith("Every") else "", "points": points}

    def _told_approve(self, v):
        text = self.text("decision.md") if v["to"] and v["round"] == self.round else ""
        said = text.split("\n", 1)[0].strip()
        return {"title": {"APPROVE": "Approved", "ESCALATE": "Asked for your decision"}.get(said, "Decided" if v["to"] else "Reading the whole change"),
                "tone": "ok" if said == "APPROVE" else "", "points": self._summary(text), "files": self._have("decision.md") if text else []}

    def _told_awaiting_merge(self, v):
        return {"title": "Waited for you to merge" if v["to"] else "Waits for you to merge"}

    def _told_needs_human(self, v):
        return {"title": "Waited for your decision" if v["to"] else "Waits for your decision", "files": self._have("decision.md", *sorted(p.name for p in self.dir.glob("answers-*.md")))}

    def _told_needs_info(self, v):
        if not v["to"] and self.answered():
            return {"title": "Answered, and waits to go on"}
        return {"title": "Waited for an answer on the issue" if v["to"] else "Waits for an answer on the issue"}

    def _told_merged(self, v):
        return {"title": f"Merged into {self.cfg['base_branch']}", "tone": "ok"}

    def _told_rejected(self, v):
        return {"title": "Rejected", "tone": "bad", "points": [{"text": self.reason()}], "files": self._have("rejection.md")}


def task_row(t, tasks):
    """One worker task for the page. The brief and the report stay files: only what the queue knows is here."""
    last = t["tries"][-1] if t["tries"] else {}
    titles = {x["id"]: x["title"] for x in tasks}
    after = [titles[i] for i in t.get("after") or [] if i in titles and next(x["state"] for x in tasks if x["id"] == i) != "merged"]
    return {"id": t["id"], "title": t["title"], "state": t["state"], "model": (t.get("model_used") or "").split("/")[-1] or None,
            "worker": last.get("by"), "tries": len(t["tries"]), "sent_back": t.get("rework") or 0, "created": t["created"],
            "started": last.get("started"), "ended": last.get("ended"),
            "seconds": int(sum((x.get("ended") or time.time()) - x["started"] for x in t["tries"])), "after": after,
            "failure": last.get("failure") or t.get("block_reason") or "", "files": len(t.get("allowed") or [])}
