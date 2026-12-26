"""The research step (docs/research.md, ADR 0023): facts from outside the project, looked up by an agent that sees only the questions.

An agent that lacks a fact writes `questions.md` in the job folder. `factory-job research` checks it, counts the pass and prints the
researcher's prompt; the researcher writes `research-<k>.md`; `factory-job researched` checks that and posts it on the issue.
"""

import re
import subprocess
from datetime import date
from pathlib import Path

from common import Refused

MAX_PASSES = 2
MAX_QUESTIONS = 5
MAX_LENGTH = 600  # characters of one question
COMMENT_LENGTH = 30000  # GitHub refuses a comment above 65536
ZERO_WIDTH_SPACE = chr(0x200B)

SECRET = re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_\w+|\bgh[pousr]_\w+|\bgithub_pat_\w+|\bAKIA\w{8,}|\beyJ[\w-]{10,}"
                    r"|\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{32,}\b|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")


def project_names(repo):
    """The names that would tell a search engine which project asks: owner/name, and the folder's and the repository's name unless
    it is one plain word ("payments"), which a question may well contain."""
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo, capture_output=True, text=True).stdout.strip()
    m = re.search(r"[/:]([^/:]+/[^/]+?)(?:\.git)?/?$", url) if re.match(r"https?://|ssh://|\S+@\S+:", url) else None
    full = m.group(1) if m else None
    names = [full] if full else []
    for name in ([full.split("/")[1]] if full else []) + [Path(repo).name]:
        if re.search(r"[-_.\d]", name) and name not in names:
            names.append(name)
    return names


def named_in(text, names):
    """The first of these names the text holds, written with any separator ("pay_drivers", "Pay Drivers")."""
    for name in names:
        words = [re.escape(w) for w in re.split(r"[-_.\s]+", name) if w]
        if words and re.search(r"(?<!\w)" + r"[-_.\s]*".join(words) + r"(?!\w)", text, re.I):
            return name
    return None


def questions(text, names):
    """The questions of a questions.md, or Refused when one can't be sent out: they go to a search engine."""
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            raise Refused("questions.md holds a block of code: ask in words, nothing of the project goes out")
        m = re.match(r"(\d+)\.\s+(\S.*)", line)
        if m:
            out.append(m.group(2).strip())
        elif out and line.strip() and not line.startswith("#"):
            out[-1] += " " + line.strip()
    if not out:
        raise Refused("questions.md needs a numbered list: `1. <question>`")
    if len(out) > MAX_QUESTIONS:
        raise Refused(f"questions.md holds {len(out)} questions, at most {MAX_QUESTIONS} go out in one pass: keep the ones the work hangs on")
    for n, q in enumerate(out, 1):
        name = named_in(q, names)
        if len(q) > MAX_LENGTH:
            raise Refused(f"question {n} is too long ({len(q)} characters, at most {MAX_LENGTH}): one fact per question")
        if re.search(r"(?:^|[\s(`'\"])(?:/(?:home|Users|root|tmp)/|[A-Z]:\\|~/)\S", q):
            raise Refused(f"question {n} holds a path on this machine: leave it out")
        if SECRET.search(q):
            raise Refused(f"question {n} holds what looks like a secret or an id: leave it out")
        if name:
            raise Refused(f"question {n} names this project ({name}): ask it as anyone would")
    return out


def passes(folder):
    """How many research passes the job has used."""
    return len(list(folder.glob("questions-[0-9]*.md")))


def prompt(job_id, folder, k, asked):
    listed = "\n".join(f"{n}. {q}" for n, q in enumerate(asked, 1))
    return (f"Job: {job_id}. Job folder: {folder}/. Write your findings to {folder}/research-{k}.md. Today is {date.today()}.\n\n"
            f"Questions:\n{listed}")


def answers(text, count):
    """{question number: was it answered} of a research file, or Refused when it doesn't cover every question with a source."""
    parts = re.split(r"^## (\d+)\..*$", text, flags=re.M)
    found = {int(n): body for n, body in zip(parts[1::2], parts[2::2])}
    missing = [str(n) for n in range(1, count + 1) if n not in found]
    if missing:
        raise Refused(f"no `## <n>. ...` section for question {', '.join(missing)}")
    out = {}
    for n in range(1, count + 1):
        m = re.search(r"^ANSWER: (FOUND|NOT FOUND)\s*$", found[n], re.M)
        if not m:
            raise Refused(f"section {n} has no `ANSWER: FOUND` or `ANSWER: NOT FOUND` line")
        out[n] = m.group(1) == "FOUND"
        if out[n] and not re.search(r"^Source: <?https?://\S+", found[n], re.M):
            raise Refused(f"section {n} is FOUND but has no `Source: https://...` line")
    return out


def nothing_found(asked):
    """The research file for a researcher that came back with nothing usable."""
    return "# Research\n" + "".join(f"\n## {n}. {q}\nANSWER: NOT FOUND\nThe researcher gave no usable answer.\n"
                                   for n, q in enumerate(asked, 1))


def unanswered(folder, upto):
    """True when a finished pass left a question open, or no pass is left to ask in."""
    if upto >= MAX_PASSES:
        return True
    return any(re.search(r"^ANSWER: NOT FOUND\s*$", (folder / f"research-{k}.md").read_text(), re.M) for k in range(1, upto + 1))


def for_comment(text):
    """Findings quote web pages. An @name in one must not notify a stranger, so it is broken up outside code."""
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    parts[::2] = [re.sub(r"(?<!\w)@(?=\w)", "@" + ZERO_WIDTH_SPACE, p) for p in parts[::2]]
    text = "".join(parts)
    return text if len(text) <= COMMENT_LENGTH else text[:COMMENT_LENGTH] + "\n\n(cut here: the rest is in the job's folder)"
