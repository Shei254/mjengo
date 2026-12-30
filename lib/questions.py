"""What a job asks a person, and the answers given on the dashboard.

An agent writes its questions as a numbered list (agents/intake.md, spec-writer.md, builder.md and approver.md say how):

  1. **Which towns count as served?** Eight of the twelve test places would read "not shown".
     - Keep the list as it is (recommended): the ticket prefers the shorter answer.
     - Count neighbourhoods too (needs a change): more rows show a place.
  2. [ ] **Look at both pages on a phone.** No words should be clipped.

`(drops the job)` ends the job without a merge. A question with choices has one that is recommended; `[ ]` marks something only a person can look at; anything else is answered in words. A text
without such questions, from an older job or written by a script, is shown whole with one box for the answer.

The dashboard's server writes the answers to answers.json in the job's folder and does nothing else with them. `factory-job answer` acts on
them (docs/adr/0024).
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

from common import Refused

FILE = "answers.json"
SEAT = ".listening"  # in the jobs folder
MAX_TEXT = 10_000
HEAD = re.compile(r"^Head:\s*[0-9a-f]{7,40}\s*$", re.M)  # the commit the approver read: with it a person may say "merge it"
MARKS = re.compile(r"\s*\((recommended|needs a change|drops the job)(?:[,;] (recommended|needs a change|drops the job))?\)", re.I)


def read(path):
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def section(text, heading):
    m = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


# ---- reading the questions -------------------------------------------------------------------------------------------


def _choice(text):
    m = MARKS.search(text)
    marks = {w.lower() for w in m.groups() if w} if m else set()
    said, why = (text[:m.start()], text[m.end():]) if m else (text.partition(": ")[0], text.partition(": ")[2])
    return {"text": said.strip().rstrip(".:"), "why": why.strip().lstrip(":.").strip(), "recommended": "recommended" in marks, "change": "needs a change" in marks,
            "drop": "drops the job" in marks}


def _title(text):
    """(the question itself, what is said about it)"""
    m = re.match(r"\*\*(.+?)\*\*[:.]?\s*(.*)", text, re.S) or re.match(r"(.+?\?)(?:\s+(.*))?$", text, re.S) or re.match(r"(.+?\.)(?:\s+(.*))?$", text, re.S)
    return (m.group(1).strip(), (m.group(2) or "").strip()) if m else (text.strip(), "")


def parse(text):
    """([{"n", "title", "detail", "check", "options": [{"text", "why", "recommended", "change", "drop"}]}], the text around them)"""
    found, around = [], []
    for line in text.splitlines():
        if m := re.match(r"\d+\.\s+(.*)", line):
            found.append([[m.group(1)], []])
        elif found and (m := re.match(r"\s+[-*]\s+(.*)", line)):
            found[-1][1].append(m.group(1).strip())
        elif found and re.match(r"\s+\S", line):
            part = found[-1][1] or found[-1][0]
            part[-1] += " " + line.strip()
        elif line.strip() or not found:
            around.append(line)
    questions = []
    for n, ((said,), bullets) in enumerate(found, 1):
        check = bool(re.match(r"\[ ?\]\s+", said))
        title, detail = _title(re.sub(r"^\[ ?\]\s+", "", said))
        options = [_choice(b) for b in bullets]
        if check or not (2 <= len(options) <= 5 and sum(o["recommended"] for o in options) == 1):
            detail, options = "\n".join([detail, *(f"- {b}" for b in bullets)]).strip(), []
        questions.append({"n": n, "title": title, "detail": detail, "check": check, "options": options})
    return questions, "\n".join(around).strip()


def _source(folder, stage):
    """(the text that asks, whether "merge it" is a possible answer)"""
    folder = Path(folder)
    if stage == "needs-info":
        intake = read(folder / "intake.md")
        return read(folder / "author-questions.md").strip() or section(intake, "Questions") or intake.partition("\n\n")[2].strip(), False
    if stage == "needs-human":
        decision = read(folder / "decision.md")
        body = HEAD.sub("", decision.partition("\n")[2], count=1).strip()
        return section(decision, "For the human") or body, bool(HEAD.search(decision))
    return "", False


def asked(folder, stage):
    """What a job at this stage asks: {"id", "stage", "questions", "text", "mergeable"}, or None when it asks nothing. Each question also has
    "own": what the choice "in your own words" is called, or None when words are the only answer. "text" is what the page shows besides."""
    text, mergeable = _source(folder, stage)
    if not text:
        return None
    questions, around = parse(text)
    if questions and (stage == "needs-info" or any(q["options"] or q["check"] for q in questions)):
        for q in questions:
            if q["check"]:
                q["options"] = [{"text": "I looked, and it is right", "why": "", "recommended": False, "change": False, "drop": False}]
            q["own"] = "Something is wrong" if q["check"] else "Something else" if q["options"] else None
    else:
        around = text
        fine = {"text": "Nothing to change: it is ready to merge", "why": "", "recommended": False, "change": False, "drop": False}
        questions = [{"n": 1, "title": "Your answer" if stage == "needs-info" else "What should happen?", "detail": "", "check": False,
                      "options": [fine] if mergeable else [], "own": "Change this" if mergeable else None}]
    return {"id": hashlib.sha256(f"{stage}\n{text}".encode()).hexdigest()[:16], "stage": stage, "questions": questions, "text": around, "mergeable": mergeable}


def nudge(folder, stage):
    """Why an agent should write its questions again, or None: a person answers faster when there is something to choose."""
    text, _ = _source(folder, stage)
    return trouble(text) if text else None  # nothing was asked yet, which is for `advance` to refuse


def trouble(text):
    """Why these questions are hard to answer, or None."""
    questions, _ = parse(text)
    form = ("Write them as your instructions say: a numbered list, and under each question 2 to 4 choices with one marked (recommended) and "
            "why, or [ ] in front of what a person has to look at.")
    if not questions:
        return f"there is no numbered question for the person. {form}"
    bare = [str(q["n"]) for q in questions if not q["options"] and not q["check"]]
    if bare:
        return (f"question {', '.join(bare)} has no choices with exactly one marked (recommended). {form} When only the person can know the answer (a "
                "name, a number), leave it as it is.")
    return None


def replace(folder, text):
    """Put `text`, what was found since and the questions it leaves, in the place of what decision.md asks. The old one is kept as decision-<k>.md, with the
    answers it had. Returns those answers as text, or None when it had none."""
    folder, text = Path(folder), text.strip()
    questions, found = parse(text)
    if re.search(r"^## ", text, re.M):
        raise Refused("leave headings out: this is one section of decision.md")
    if not found:
        raise Refused("say first what was found, in a sentence or two above the questions: that is why they change")
    if why := trouble(text):
        raise Refused(f"the questions are hard to answer: {why}")
    path = folder / "decision.md"
    old = read(path)
    ask, given = asked(folder, "needs-human"), pending(folder, {"stage": "needs-human"})
    said = render(ask, given["answers"]) if given else None
    k = len(list(folder.glob("decision-*.md"))) + 1
    (folder / f"decision-{k}.md").write_text(old + (f"\n## Answers that were set aside\n{said}\n" if said else ""))
    part = re.compile(r"^## For the human\s*\n.*?(?=^## |\Z)", re.M | re.S)
    new = f"## For the human\n{text}\n"
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(part.sub(lambda _: new + "\n", old, count=1).rstrip() + "\n" if part.search(old) else f"{old.rstrip()}\n\n{new}")
    os.replace(tmp, path)
    (folder / FILE).unlink(missing_ok=True)
    return said


# ---- who acts on them ----------------------------------------------------------------------------------------------------


def listening(jobs):
    """{"now": a Claude session waits for answers (`factory-job listen`), "told": when one was last told of some, or None}"""
    try:
        seat = json.loads((Path(jobs) / SEAT).read_text())
        pid, told = int(seat["pid"]), seat["told"]
    except (OSError, ValueError, KeyError, TypeError):
        return {"now": False, "told": None}
    try:
        words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        words = []  # it ended
    return {"now": b"listen" in words and not told, "told": told}


def sit(jobs, told=None):
    """Say on the page that this process listens, or that it told its session of answers just now."""
    path = Path(jobs) / SEAT
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps({"pid": os.getpid(), "told": told}))
    os.replace(tmp, path)


# ---- answers -----------------------------------------------------------------------------------------------------------


def check(ask, answers):
    """The answers in the order of the questions, each {"option": index} or {"text"}; Refused says what is missing."""
    if not isinstance(answers, list) or not all(isinstance(a, dict) for a in answers):
        raise Refused("the answers aren't a list")
    by_n = {a.get("n"): a for a in answers}
    out, missing = [], []
    for q in ask["questions"]:
        a = by_n.get(q["n"], {})
        option, text = a.get("option"), a.get("text")
        if type(option) is int and 0 <= option < len(q["options"]):
            out.append({"option": option})
        elif isinstance(text, str) and text.strip():
            if len(text) > MAX_TEXT:
                raise Refused(f"the answer to question {q['n']} is longer than {MAX_TEXT} characters")
            out.append({"text": text.strip()})
        else:
            missing.append(str(q["n"]))
    if missing:
        raise Refused("still to answer: " + ("your answer" if len(ask["questions"]) == 1 else f"question {', '.join(missing)}"))
    return out


def outcome(ask, answers):
    """What the answers ask for: "answer" (intake goes on with them), "drop", "merge" (nothing is built again) or "change"."""
    if ask["stage"] == "needs-info":
        return "answer"
    if any("option" in a and q["options"][a["option"]]["drop"] for q, a in zip(ask["questions"], answers)):
        return "drop"
    fine = ask["mergeable"] and all("option" in a and not q["options"][a["option"]]["change"] for q, a in zip(ask["questions"], answers))
    return "merge" if fine else "change"


def render(ask, answers):
    """The questions with their answers, for the issue or for the next agent. A person's own words are quoted, so nothing in them
    reads as part of the list."""
    out = []
    for q, a in zip(ask["questions"], answers):
        if "option" in a:
            o = q["options"][a["option"]]
            said = [o["text"] + (" (this drops the job)" if o["drop"] else " (this needs a change)" if o["change"] else "") + "."]
        else:
            said = ["> " + line for line in a["text"].splitlines()]
        alone = len(ask["questions"]) == 1 and q["title"] in ("Your answer", "What should happen?")
        out += said if alone else [f"{q['n']}. **{q['title']}**", "", *("   " + line for line in said), ""]
    return "\n".join(out).strip()


def save(folder, ask, answers):
    path = Path(folder) / FILE
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps({"asked": ask["id"], "at": time.time(), "answers": check(ask, answers)}, indent=1))
    os.replace(tmp, path)


def recorded(ask, job):
    """job.json's record that this very question was answered and the answers are on the issue: {"asked", "at", "answers", "why"}, or None. `why` is what
    the job waits for since, or None when that is a free place."""
    done = job.get("answered")
    return done if ask and isinstance(done, dict) and done.get("asked") == ask["id"] else None


def pending(folder, job):
    """The answers that wait for the factory: {"at", "answers"}, or None. Answers to a question the job no longer asks, or that was answered already, don't
    count."""
    try:
        data = json.loads((Path(folder) / FILE).read_text())
        ask = asked(folder, job["stage"])
        if not ask or data["asked"] != ask["id"] or recorded(ask, job):
            return None
        return {"at": float(data["at"]), "answers": check(ask, [{"n": q["n"], **a} for q, a in zip(ask["questions"], data["answers"])])}
    except (OSError, ValueError, KeyError, TypeError, Refused):
        return None
