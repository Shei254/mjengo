import repeats

GRADLE = """
> Task :test
StaffIT > addsAStaffMember() FAILED
    java.lang.AssertionError at StaffIT.java:42
BUILD FAILED in 12s
"""
VITEST = """
 FAIL  |component (chromium)| src/routes/staff.test.tsx > the list > shows staff
 Tests  1 failed | 9 passed
"""
PLAYWRIGHT = "  ✘  3 [chromium] › e2e/staff.spec.ts:12:5 › adds a staff member (2.1s)\n"
PYTEST = "FAILED tests/test_x.py::test_y - AssertionError: nope\n1 failed, 3 passed\n"
GO = "--- FAIL: TestThing (0.01s)\nFAIL\n"


def test_each_known_test_tool_is_recognised():
    assert repeats.gate_signature(GRADLE) == {"tests": ["StaffIT > addsAStaffMember()"]}
    assert repeats.gate_signature(VITEST) == {"tests": ["src/routes/staff.test.tsx > the list > shows staff"]}
    assert repeats.gate_signature(PLAYWRIGHT) == {"tests": ["e2e/staff.spec.ts > adds a staff member"]}
    assert repeats.gate_signature(PYTEST) == {"tests": ["tests/test_x.py::test_y"]}
    assert repeats.gate_signature(GO) == {"tests": ["TestThing"]}


def test_summary_lines_alone_name_no_test():
    assert repeats.gate_signature("BUILD FAILED\nTests 1 failed | 9 passed\n") == {"tests": []}


def test_transient_runs_have_no_signature():
    assert repeats.gate_signature(GRADLE + "\nexit 75: the queue gave up") is None
    assert repeats.gate_signature("ssh: connect to host x port 22: Connection refused") is None


def test_the_project_adds_its_own_patterns_and_transient_lines():
    config = {"repeats": {"patterns": [r"^NOT OK (?P<id>\S+)"], "transient": [r"host is down"]}}
    assert repeats.gate_signature("NOT OK suite/a\n", config) == {"tests": ["suite/a"]}
    assert repeats.gate_signature("NOT OK suite/a\nhost is down\n", config) is None


def test_same_failure_needs_a_shared_named_test():
    a, b = {"tests": ["x", "y"]}, {"tests": ["y", "z"]}
    assert repeats.same_gate_failure(a, b)
    assert not repeats.same_gate_failure({"tests": ["x"]}, {"tests": ["z"]})
    assert not repeats.same_gate_failure(None, b)
    assert not repeats.same_gate_failure({"tests": []}, {"tests": []})


REVIEW = """VERDICT: CHANGES

## Findings
1. src/a.py:10 the loop skips the last item when the list is empty
2. src/b.py:3 name is misleading
   and unclear

## Notes
none
"""


def test_findings_are_the_numbered_items_under_findings():
    assert repeats.findings(REVIEW) == [
        "src/a.py:10 the loop skips the last item when the list is empty",
        "src/b.py:3 name is misleading and unclear",
    ]
    assert repeats.findings("## Findings\nNone.\n") == []


def test_a_finding_that_comes_back_is_recognised():
    before = {"code": ["src/a.py:10 the loop skips the last item when the list is empty"]}
    again = {"code": ["src/a.py:12 loop still skips the last item when the list is empty"], "ux": ["x/y.py unrelated"]}
    assert repeats.recurring(before, again) == [("code", again["code"][0])]
    assert repeats.recurring(before, {"code": ["src/other.py the loop skips the last item when empty"]}) == []
