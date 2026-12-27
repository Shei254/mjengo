"""`/factory init`'s Tickets step: which open issues may go in the queue, the label, and the rule for tickets written later."""

import json
import sys

import pytest
from conftest import PLUGIN

import common
import init_tickets as I
import tracker


class Host:
    def __init__(self, prs=()):
        self.prs = list(prs)

    def in_flight_prs(self):
        return self.prs


@pytest.fixture
def md(project):
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"})
    return tracker.MarkdownTracker(project.path)


def cfg_of(project):
    return common.load_config(project.path)


def sort(project, t, prs=()):
    s = I.survey(cfg_of(project), t, Host(prs))
    return ({r["number"]: r for r in s["candidates"]}, {r["number"]: r["why"] for r in s["left_out"]},
            [r["number"] for r in s["queued"]])


def header(project, number, **fields):
    path = next((project.path / ".factory" / "issues").glob(f"{number:04d}-*.md"))
    text = path.read_text()
    path.write_text(text.replace("---\n", "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()), 1))


def test_the_label_goes_on_the_spec_and_not_on_its_tickets(project, md):
    spec = md.create_issue("A spec", "b")
    a, b = md.create_issue("One", "b", parent=spec), md.create_issue("Two", "b", parent=spec)
    alone = md.create_issue("A fix", "b")
    may, left, _ = sort(project, md)
    assert set(may) == {spec, alone} and may[spec]["tickets"] == [a, b] and "tickets" not in may[alone]
    assert left == {a: f"a ticket of #{spec}: the label goes on the spec", b: f"a ticket of #{spec}: the label goes on the spec"}


def test_under_an_umbrella_the_specs_and_the_single_tickets_may_go_in(project, md):
    top = md.create_issue("Everything", "b")
    spec = md.create_issue("A spec", "b", parent=top)
    ticket = md.create_issue("One", "b", parent=spec)
    alone = md.create_issue("A fix", "b", parent=top)
    may, left, _ = sort(project, md)
    assert set(may) == {spec, alone}
    assert "umbrella" in left[top] and f"#{spec}" in left[ticket]


def test_a_ticket_whose_spec_is_closed_stands_on_its_own(project, md):
    spec = md.create_issue("A spec", "b")
    ticket = md.create_issue("One", "b", parent=spec)
    md.close_issue(spec)
    may, left, _ = sort(project, md)
    assert set(may) == {ticket} and not left


@pytest.mark.parametrize("label", ["needs-triage", "needs info", "Ready for human", "blocked", "wontfix", "question", "factory:needs-human"])
def test_a_label_that_says_a_person_comes_first_leaves_it_out(project, md, label):
    n = md.create_issue("A fix", "b", ["enhancement", label])
    may, left, _ = sort(project, md)
    assert not may and left == {n: f"labeled {label}"}


def test_too_many_tickets_a_finished_spec_and_a_pr_leave_it_out(project, md):
    big = md.create_issue("Big", "b")
    for k in range(6):
        md.create_issue(f"T{k}", "b", parent=big)
    done = md.create_issue("Done", "b")
    md.close_issue(md.create_issue("T", "b", parent=done))
    taken = md.create_issue("Taken", "b")
    _, left, _ = sort(project, md, prs=[(77, {taken})])
    assert "split it first" in left[big] and "closed" in left[done] and left[taken] == "PR #77 is already building it"


def test_what_it_waits_for_is_told_apart_from_what_only_the_text_says(project, md):
    first, second = md.create_issue("First", "b"), md.create_issue("Second", "b")
    closed = md.create_issue("Old", "b")
    md.close_issue(closed)
    n = md.create_issue("Later", f"Do it.\n\n## Blocked by\n\n- #{first}\n- #{second}, the menu\n- #{closed}\n\nSee #{first}.")
    header(project, n, blocked_by=first)
    may, _, _ = sort(project, md)
    assert may[n]["waits_for"] == [first] and may[n]["says_blocked_by"] == [second]
    assert "waits_for" not in may[first] and "says_blocked_by" not in may[first]


@pytest.mark.parametrize("body, found", [
    ("**Blocked on #27**, since no navigation exists.", {27}), ("Depends on #3 and #4", {3, 4}), ("See #5. Blocked by #6", {6}),
    ("Blocked by\n\n* #7\n\nNext, #8", {7}), ("Part of #9", set()), ("", set()), (None, set())])
def test_blockers_are_read_from_the_line_that_names_them(body, found):
    assert I.names_as_blockers(body) == found


def test_an_issue_in_the_queue_is_not_offered_again(project, md):
    n = md.create_issue("A fix", "b", ["factory"])
    assert sort(project, md) == ({}, {}, [n])


def test_queue_labels_all_or_nothing(project, md):
    a, held, b = md.create_issue("A", "b"), md.create_issue("H", "b", ["blocked"]), md.create_issue("B", "b")
    with pytest.raises(common.Refused, match=f"nothing was labeled. #{held}: labeled blocked; #99: not an open issue"):
        I.queue(cfg_of(project), md, Host(), project.path, [a, held, 99])
    assert md.list_queue("factory") == []
    assert I.queue(cfg_of(project), md, Host(), project.path, [a, b, a]) == {"label": "factory", "labeled": [a, b]}
    assert [i["number"] for i in md.list_queue("factory")] == [a, b]


def test_an_outsiders_text_is_named_and_needs_a_yes_of_its_own(project, md, monkeypatch):
    spec = md.create_issue("A spec", "b", author="alice")
    md.create_issue("One", "b", parent=spec, author="mallory")
    monkeypatch.setattr(md, "may_label", lambda login: login == "alice")
    trees, more = md.open_issues()
    for t in trees:  # GitHub gives the tickets' authors; files are written by people with access, so the tree has them too
        assert all(s["author"]["login"] == "mallory" for s in t["tickets"])
    may, _, _ = sort(project, md)
    assert may[spec]["outsiders"] == ["mallory"] and not more
    with pytest.raises(common.Refused, match="written by mallory"):
        I.queue(cfg_of(project), md, Host(), project.path, [spec])
    assert I.queue(cfg_of(project), md, Host(), project.path, [spec], outsiders_read=True)["labeled"] == [spec]


def test_the_cli_sorts_and_queues(project, md):
    a = md.create_issue('A "quoted" fix', "b")
    out = project.run("factory-init", "tickets")
    assert out.returncode == 0, out.stderr
    s = json.loads(out.stdout)
    assert s["candidates"] == [{"number": a, "title": 'A "quoted" fix'}] and s["more"] is False
    assert project.run("factory-init", "queue", "x").returncode == 1
    assert project.run("factory-init", "queue").returncode == 1
    done = project.run("factory-init", "queue", f"#{a}")
    assert json.loads(done.stdout) == {"label": "factory", "labeled": [a]}
    assert json.loads(project.run("factory-init", "tickets").stdout)["queued"] == [{"number": a, "title": 'A "quoted" fix'}]


# ---- GitHub ------------------------------------------------------------------------------------------------------


def node(number, **more):
    return {"number": number, "title": f"Issue {number}", "body": "b", "author": {"login": "op"}, "labels": {"nodes": []}, "parent": None,
            "blockedBy": {"nodes": []}, "subIssues": {"nodes": []}, **more}


@pytest.fixture
def gh(project, tmp_path, monkeypatch):
    """A gh that serves two pages of issues and records its calls."""
    project.config(tracker={"type": "github"}, code_host={"type": "none"})
    sub = {"number": 3, "state": "OPEN", "author": {"login": "op"}, "labels": {"nodes": []}, "blockedBy": {"nodes": []},
           "subIssues": {"totalCount": 0}}
    pages = {"": ([node(4, author=None), node(3, parent={"number": 2, "state": "OPEN"})], "c1"),
             "c1": ([node(2, subIssues={"nodes": [sub, {**sub, "number": 1, "state": "CLOSED"}]})], None)}
    script = tmp_path / "ghbin" / "gh"
    script.parent.mkdir()
    script.write_text(f"""#!{sys.executable}
import json, sys
a = sys.argv[1:]
open({str(tmp_path / 'calls')!r}, "a").write(json.dumps(a) + "\\n")
pages = json.loads({json.dumps(pages)!r})
if a[:2] == ["api", "graphql"]:
    after = next((x[6:] for x in a if x.startswith("after=")), "")
    nodes, cursor = pages[after]
    print(json.dumps({{"data": {{"repository": {{"issues": {{"nodes": nodes, "pageInfo": {{"hasNextPage": bool(cursor), "endCursor": cursor}}}}}}}}}}))
elif a[0] == "api" and a[1].endswith("/permission"):
    print(json.dumps({{"permission": "admin", "role_name": "admin"}}))
""")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")
    return lambda: [json.loads(l) for l in (tmp_path / "calls").read_text().splitlines()]


def test_github_issues_come_page_by_page_and_the_label_is_made_first(project, gh):
    t = tracker.GitHubTracker(project.path)
    may, left, _ = sort(project, t)
    assert may[2]["tickets"] == [3] and "the label goes on the spec" in left[3]
    assert may[4]["outsiders"] == ["a deleted account"]
    assert I.queue(cfg_of(project), t, Host(), project.path, [2])["labeled"] == [2]
    writes = [c for c in gh() if c[0] in ("label", "issue")]
    assert writes == [["label", "create", "factory", "--description", tracker.LABEL_ABOUT["queue"]],
                      ["issue", "edit", "2", "--add-label", "factory"]]


# ---- The rule ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("files, expected", [
    ({}, "CLAUDE.md"), ({"AGENTS.md": "x"}, "AGENTS.md"), ({"CLAUDE.md": "x", "AGENTS.md": "x"}, "CLAUDE.md"),
    ({"CLAUDE.md": "@AGENTS.md\n", "AGENTS.md": "x"}, "AGENTS.md"), ({"CLAUDE.md": "See @./AGENTS.md", "AGENTS.md": "x"}, "AGENTS.md"),
    ({"CLAUDE.md": "@AGENTS.md"}, "CLAUDE.md"), ({".claude/CLAUDE.md": "x", "AGENTS.md": "x"}, ".claude/CLAUDE.md"),
    ({"docs/agents/triage-labels.md": "x", "AGENTS.md": "x"}, "docs/agents/triage-labels.md")])
def test_the_rule_goes_where_sessions_read_it(project, files, expected):
    for name, text in files.items():
        (project.path / name).parent.mkdir(parents=True, exist_ok=True)
        (project.path / name).write_text(text)
    assert str(I.rule_file(project.path)) == expected


def test_the_rule_is_written_once_and_follows_the_settings(project):
    project.config(tracker={"type": "github"}, code_host={"type": "none"})
    path = project.path / "AGENTS.md"
    path.write_bytes("# Us\r\nno newline at the end: é".encode())
    assert I.rule(cfg_of(project), project.path)["state"] == "missing"
    assert path.read_bytes().endswith("é".encode())  # asking writes nothing
    assert I.rule(cfg_of(project), project.path, write=True)["written"]
    first = path.read_bytes()
    assert first.startswith("# Us\r\nno newline at the end: é\n\n<!-- mjengo:tickets -->".encode()) and b"at most\n  5 open" in first
    again = I.rule(cfg_of(project), project.path, write=True)
    assert again["state"] == "there" and "written" not in again and path.read_bytes() == first

    path.write_bytes(first + b"\n## After\n")
    project.config(tracker={"type": "github"}, code_host={"type": "none"}, max_tickets=8)
    assert I.rule(cfg_of(project), project.path, write=True)["state"] == "outdated"
    text = path.read_text()
    assert text.count(I.START) == 1 and "8 open tickets" in text and text.endswith("\n## After\n")


def test_a_rule_the_project_wrote_itself_is_left_alone(project):
    project.config(tracker={"type": "github"}, code_host={"type": "none"})
    path = project.path / "CLAUDE.md"
    path.write_text("Add `factory` with ready-for-agent.\n")
    assert I.rule(cfg_of(project), project.path, write=True)["state"] == "by hand"
    assert path.read_text() == "Add `factory` with ready-for-agent.\n"


def test_the_rule_names_the_projects_label_and_tracker(project):
    project.config(tracker={"type": "markdown"}, code_host={"type": "none"}, labels={"queue": "build-me"})
    text = I.rule_text(cfg_of(project))
    assert "`build-me`" in text and "`factory`" not in text and "labels:" in text and "gh" not in text.split("**A spec**")[0].split()


def test_with_auto_merge_the_rule_has_claude_ask_first(project):
    project.config(merge={"auto": False})
    assert "nobody has to label it later" in I.rule_text(cfg_of(project))
    I.rule(cfg_of(project), project.path, write=True)
    project.config(merge={"auto": True})
    text = I.rule_text(cfg_of(project))
    assert "only after their yes" in text and "nobody has to label it later" not in text
    assert I.rule(cfg_of(project), project.path)["state"] == "outdated"


def test_a_link_out_of_the_project_is_not_followed(project, tmp_path):
    outside = tmp_path / "mine.md"
    outside.write_text("mine\n")
    (project.path / "CLAUDE.md").symlink_to(outside)
    project.config(tracker={"type": "github"}, code_host={"type": "none"})
    out = project.run("factory-init", "ticket-rule", "--write")
    assert out.returncode == 1 and "outside the project" in out.stderr and outside.read_text() == "mine\n"


def test_the_skill_asks_before_it_labels_and_says_research_is_on():
    skill = (PLUGIN / "skills" / "factory" / "SKILL.md").read_text()
    init = skill[skill.index("## /factory init"):skill.index("## /factory <anything>")]
    step = init[init.index("6. **Tickets.**"):init.index("7. **Dry check.**")]
    for part in ("factory-init tickets", "exactly the numbers the user named", "factory-init ticket-rule", "--outsiders-read"):
        assert part in step
    assert "/factory init tickets" in skill and "research.enabled" in init[init.index("8. End"):]
