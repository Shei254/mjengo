"""`/factory init`'s Tickets step: which open issues may go in the queue, the label on the ones the user picks, and the rule that
puts it on tickets written later. The judgement a script can't make (is the text clear, is it still true) is the skill's.
"""

import json
import re
from pathlib import Path

import tracker
from common import Refused

# Labels that say a person comes first, compared without case, spaces or punctuation: the usual triage names.
NOT_READY = {"needstriage", "needsinfo", "needshuman", "readyforhuman", "blocked", "onhold", "wontfix", "duplicate", "invalid", "question"}
BLOCKED_LINE = re.compile(r"(?i)\b(?:blocked (?:by|on)|depends on|waits for)\b")
START, END = "<!-- mjengo:tickets -->", "<!-- /mjengo:tickets -->"
TRIAGE_DOC = Path("docs") / "agents" / "triage-labels.md"


def _plain(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def names_as_blockers(body):
    """Issue numbers the text says it waits for: on a "blocked by" line, and in the list right under one."""
    found, listing = set(), False
    for line in (body or "").splitlines():
        if BLOCKED_LINE.search(line):
            found |= {int(n) for n in re.findall(r"#(\d+)", line[BLOCKED_LINE.search(line).start():])}
            listing = True
        elif listing and re.match(r"\s*[-*]\s", line):
            found |= {int(n) for n in re.findall(r"#(\d+)", line)}
        elif line.strip():
            listing = False
    return found


def survey(cfg, t, host):
    """{"label", "queued", "candidates", "left_out", "more"}: every open issue is in one of the three lists. Changes nothing.
    A candidate has only the fields that say something: no `waits_for` means it waits for nothing."""
    queue = cfg["labels"]["queue"]
    not_ready = NOT_READY | {_plain(cfg["labels"][k]) for k in ("needs_info", "needs_human") if cfg["labels"].get(k)}
    issues, more = t.open_issues()
    open_numbers = {i["number"] for i in issues}
    umbrellas = {i["number"] for i in issues if any(s["subIssues"]["totalCount"] for s in i["tickets"])}
    prs = host.in_flight_prs()
    queued, candidates, left_out = [], [], []
    for i in issues:
        labels = [l["name"] for l in i["labels"]]
        row = {"number": i["number"], "title": tracker.one_line(i["title"])}
        if queue in labels:
            queued.append(row)
            continue
        parent = i["parent"] if i["parent"] and i["parent"]["state"] == "OPEN" else None
        family = {i["number"], *(s["number"] for s in i["tickets"]), *([parent["number"]] if parent else [])}
        building = [n for n, named in prs if named & family]
        held = [l for l in labels if _plain(l) in not_ready]
        if parent and not i["is_spec"] and parent["number"] not in umbrellas:
            why = f"a ticket of #{parent['number']}: the label goes on the spec"
        elif held:
            why = f"labeled {', '.join(held)}"
        elif building:
            why = f"PR #{building[0]} is already building it"
        else:
            why = tracker.shape_problem(i, cfg["max_tickets"], cfg["labels"].get("ticket_ready"))
        if why:
            left_out.append({**row, "why": why})
            continue
        linked = tracker.open_blockers(i)
        own = {i["number"], *(s["number"] for s in i["tickets"])}
        writers = {(x["author"] or {}).get("login") or "a deleted account" for x in [i, *i["tickets"]]}
        more_about = {
            "labels": labels, "tickets": [s["number"] for s in i["tickets"]], "empty": not (i["body"] or "").strip(),
            "waits_for": linked, "says_blocked_by": sorted((names_as_blockers(i["body"]) & open_numbers) - own - set(linked)),
            "outsiders": sorted(w for w in writers if not t.may_label(w))}
        candidates.append({**row, **{k: v for k, v in more_about.items() if v}})
    return {"label": queue, "queued": queued, "candidates": candidates, "left_out": left_out, "more": more}


def as_text(s):
    """The survey as JSON with one issue a line: a long backlog is read by an agent, which pays for every line."""
    lists = [f'  "{k}": [' + ",".join("\n    " + json.dumps(r, ensure_ascii=False) for r in s[k]) + ("\n  ]" if s[k] else "]")
             for k in ("queued", "candidates", "left_out")]
    return "{\n" + ",\n".join([f'  "label": {json.dumps(s["label"])}', *lists, f'  "more": {json.dumps(s["more"])}']) + "\n}"


def queue(cfg, t, host, repo, numbers, outsiders_read=False):
    """Put the queue label on these issues; all of them, or none when one may not have it."""
    if not numbers:
        raise Refused("name the issues to queue: factory-init queue 12 15")
    s = survey(cfg, t, host)
    rows = {c["number"]: c for c in s["candidates"]}
    why = {r["number"]: r["why"] for r in s["left_out"]} | {r["number"]: "in the queue already" for r in s["queued"]}
    bad = [f"#{n}: {why.get(n, 'not an open issue')}" for n in numbers if n not in rows]
    if not outsiders_read:
        bad += [f"#{n}: written by {', '.join(rows[n]['outsiders'])}, who can't label issues here; the label approves that text, "
                "so read it with the user first, then pass --outsiders-read" for n in numbers if n in rows and "outsiders" in rows[n]]
    if bad:
        raise Refused("nothing was labeled. " + "; ".join(bad))
    if cfg["tracker"]["type"] == "github":
        ok, message = tracker.create_label(repo, s["label"], tracker.LABEL_ABOUT["queue"])
        if not ok:
            raise Refused(f"can't create the label {s['label']}: {message}")
    done = []
    for n in dict.fromkeys(numbers):
        try:
            t.label_issue(n, add=s["label"])
        except Refused as e:
            raise Refused(f"labeled {', '.join(f'#{d}' for d in done) or 'none'}, then #{n} failed: {e}")
        done.append(n)
    return {"label": s["label"], "labeled": done}


# ---- The rule for tickets written later --------------------------------------------------------------------------


ADD = """When an issue you write or
triage is ready to be built (fully specified, no open question), add it too, so that nobody has to label it later."""
ASK = """An approved
change merges here with nobody looking, so the label is the person's go-ahead. When an issue you write or triage is ready to be built
(fully specified, no open question), show it to them and ask. Add the label only after their yes to that issue in this session."""


def rule_text(cfg):
    label = cfg["labels"]["queue"]
    auto = cfg["merge"]["auto"]
    how = ("Put it in the `labels:` line of the issue's file." if cfg["tracker"]["type"] == "markdown" else
           "Set it with `gh`, as the person you work for: a label added by an app or a workflow doesn't count.")
    return f"""{START}
## The `{label}` label

`{label}` puts an issue in the software factory's queue: the next `/factory run` builds it into a change. {ASK if auto else ADD}
{how}

- **A spec** (a parent issue with tickets): on the spec only, never on its tickets. It is built as one change, with at most
  {cfg["max_tickets"]} open tickets; split a larger one.
- **A ticket under no spec**: on the ticket.
- **As the last step**, once the tickets are linked to their spec and every blocker is set in the tracker: the factory may start
  minutes later. An issue with open blockers can carry it; the factory waits for them, but doesn't read "blocked by #12" in the text.
- **Not** on an issue that waits for an answer, a decision or triage, or that only a person can finish.
{END}
"""


def rule_file(repo):
    """The file sessions here read for this: the triage-label page the ticket skills use, else the project's instructions."""
    repo = Path(repo)
    if (repo / TRIAGE_DOC).is_file():
        return TRIAGE_DOC
    for name in (Path("CLAUDE.md"), Path(".claude") / "CLAUDE.md"):
        if (repo / name).is_file():
            imports = re.search(r"(?m)(?:^|\s)@(?:\./)?AGENTS\.md\b", (repo / name).read_text(errors="replace"))
            return Path("AGENTS.md") if name.name == str(name) and imports and (repo / "AGENTS.md").is_file() else name
    return Path("AGENTS.md") if (repo / "AGENTS.md").is_file() else Path("CLAUDE.md")


def rule(cfg, repo, write=False):
    """{"file", "state", "text"}: state is "missing", "there" (our block, as it would be written now), "outdated" (our block, from
    other settings) or "by hand" (the file names the label itself, so nothing is written)."""
    name, text = rule_file(repo), rule_text(cfg)
    path = Path(repo) / name
    if Path(repo).resolve() not in path.resolve().parents:
        raise Refused(f"{name} is a link to a file outside the project; add the rule yourself")
    have = path.read_bytes().decode("utf-8") if path.exists() else ""
    block = re.search(re.escape(START) + r".*?" + re.escape(END) + r"\n?", have, re.S)
    if block:
        state = "there" if block.group(0).strip() == text.strip() else "outdated"
    else:
        state = "by hand" if f"`{cfg['labels']['queue']}`" in have else "missing"
    out = {"file": str(name), "state": state, "text": text}
    if write and state in ("missing", "outdated"):
        if block:
            new = have[:block.start()] + text + have[block.end():]
        else:
            new = have + ("" if not have else "\n" if have.endswith("\n") else "\n\n") + text
        path.write_bytes(new.encode())
        out["written"] = True
    return out
