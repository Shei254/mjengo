"""Is a failure the same as last round's? Used by factory-job to send a job to a human instead of another round
that would fail the same way: a gate that fails on the same test twice, or a review finding that comes back after a
fix round.

Which lines name a failing test depends on the project's test tools. The defaults below know Gradle, Vitest/Jest,
Playwright, pytest and Go; `repeats.patterns` in .factory/config.json adds regular expressions with a named group
`id` (or `file` and `name`), and `repeats.transient` adds lines that mean the run never reached the tests.
"""

import re

ANSI = re.compile(r"\x1b\[[0-9;]*m")
WORD = re.compile(r"[a-z][a-z0-9_]{3,}")
PATH = re.compile(r"[\w.@-]+(?:/[\w.@-]+)+\.\w+|[\w-]+\.(?:java|kt|tsx?|jsx?|sql|md|json|ya?ml|sh|py|go|rb|rs)\b")
TEST_PATH = r"[\w./@-]+\.(?:test|spec)\.[cm]?[jt]sx?"
# Only lines that name a failing test count: summary lines ("BUILD FAILED", "Tests 1 failed | 9 passed") are the
# same for every failure and never do.
FAILING_TEST = [
    # Gradle: "StaffIT > addsAStaffMember() FAILED" (also nested classes)
    re.compile(r"^\s*(?P<id>[A-Za-z_$][\w.$]*(?:\s>\s[^>]+?)+)\s+FAILED\s*$"),
    # Vitest or Jest: " FAIL  src/routes/staff.test.tsx > the list > shows staff", with or without a project label
    re.compile(r"^\s*FAIL\s+(?:\|[^|\n]+\|\s+)?(?P<id>" + TEST_PATH + r"(?:\s>\s.+?)?)(?:\s+\d+(?:\.\d+)?\s*m?s)?\s*$"),
    # Playwright: "✘  3 [chromium] › e2e/staff.spec.ts:12:5 › adds a staff member (2.1s)"
    re.compile(r"^\s*(?:✘|×)\s+\d+\s+\[[^\]]+\]\s+›\s+(?P<file>" + TEST_PATH + r"):\d+:\d+\s+›\s+(?P<name>.+?)"
               r"(?:\s+\([\d.]+m?s\))?\s*$"),
    # pytest: "FAILED tests/test_x.py::test_y - AssertionError"
    re.compile(r"^FAILED\s+(?P<id>[\w./-]+\.py::[\w:\[\]./-]+)"),
    # go test: "--- FAIL: TestThing (0.01s)"
    re.compile(r"^\s*--- FAIL:\s+(?P<id>\S+)"),
]
# A run that never reached the tests: the test queue gave up (exit 75) or a host was unreachable.
TRANSIENT = [re.compile(r"\bexit(?: code)? 75\b|ssh: connect|Connection (?:refused|reset|timed out)", re.I)]


QUEUE_GAVE_UP = re.compile(r"\bexit(?:s|ed)?(?: with)?(?: code| status)? 75\b|\btest.queue\b[^.\n]*\bgave up\b", re.I)


def queue_gave_up(text):
    """True when an agent's words say that a command never got its turn in the machine's test queue."""
    return bool(QUEUE_GAVE_UP.search(text or ""))


def compile_extra(config):
    """The project's own patterns and transient lines, added to the defaults."""
    cfg = (config or {}).get("repeats") or {}
    return ([re.compile(p, re.M) for p in cfg.get("patterns", [])],
            [re.compile(p, re.I) for p in cfg.get("transient", [])])


def gate_signature(log, config=None):
    """The identifiers of the failing tests a gate log names; None when the run never reached the tests."""
    extra, transient = compile_extra(config)
    log = ANSI.sub("", log or "")
    if any(t.search(log) for t in TRANSIENT + transient):
        return None
    ids = set()
    for line in log.splitlines():
        for p in FAILING_TEST + extra:
            m = p.match(line)
            if m:
                gd = m.groupdict()
                ident = gd.get("id") or f"{gd.get('file')} > {gd.get('name')}"
                ids.add(re.sub(r"\s+", " ", ident).strip())
                break
    return {"tests": sorted(ids)}


def same_gate_failure(a, b):
    """Both rounds failed on at least one same test, named by its identifier. No identifiers on either side, or a
    transient run (None), is never the same failure."""
    if not a or not b or not a.get("tests") or not b.get("tests"):
        return False
    return bool(set(a["tests"]) & set(b["tests"]))


def findings(md):
    """The numbered items under ## Findings in a review file."""
    out, cur, inside = [], None, False
    for line in (md or "").splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## findings"
            continue
        if not inside:
            continue
        m = re.match(r"^\s*\d+\.\s+(.*)", line)
        if m:
            cur = m.group(1)
            out.append(cur)
        elif cur is not None and line.strip():
            out[-1] += " " + line.strip()
    return [f for f in out if f.strip().lower().rstrip(".") != "none"]


def _key(text):
    m = PATH.search(text)
    return (m.group(0) if m else None), set(WORD.findall(text.lower()))


def recurring(previous, current, threshold=0.5):
    """Findings of current ({reviewer: [finding]}) that repeat one of previous by the same reviewer: the same
    file and mostly the same words."""
    out = []
    for reviewer, items in current.items():
        for item in items:
            path, words = _key(item)
            for old in previous.get(reviewer, []):
                opath, owords = _key(old)
                if path != opath or not words or not owords:
                    continue
                if len(words & owords) / len(words | owords) >= threshold:
                    out.append((reviewer, item))
                    break
    return out
