"""The queue label approves an issue's text as it stood when a person added it (ADR 0022)."""

import json

import pytest

import common
import tracker
from test_trackers import fake_gh, gh_calls, gh_state, written

BEFORE, AFTER = "2026-01-01T12:00:00Z", "2026-01-03T00:00:00Z"


def labeled(by, at="2026-01-02T00:00:00Z", name="factory"):
    return {"__typename": "LabeledEvent", "createdAt": at, "actor": by and {"login": by}, "label": {"name": name}}


def renamed(by, at):
    return {"__typename": "RenamedTitleEvent", "createdAt": at, "actor": by and {"login": by}}


def edit(by, at):
    return {"editedAt": at, "editor": by and {"login": by}}


def comment(by, at, edited=None):
    return {"author": {"login": by}, "createdAt": at, "lastEditedAt": edited}


ROLES = {"op": "admin", "tia": "triage", "wes": "write"}


def why(tmp_path, monkeypatch, project, issue):
    fake_gh(tmp_path, monkeypatch, gh_state(written=issue, roles=ROLES))
    return tracker.GitHubTracker(project.path).unapproved(7, "factory")


@pytest.mark.parametrize("issue", [
    written(),
    written(edits=[edit("alice", BEFORE)]),  # the text the person saw when they labeled it
    written(edits=[edit("wes", AFTER)], comments=[comment("alice", BEFORE)]),
    written(events=[labeled("tia")]),
    written(events=[labeled("op"), renamed("alice", AFTER), labeled("op", "2026-01-04T00:00:00Z")]),  # labeled again since
    written(comments=[comment("mallory", AFTER)]),  # never reaches an agent, so nothing to approve
    written(tickets=[written(8, state="CLOSED", edits=[edit("alice", AFTER)]) | {"state": "CLOSED"}]),
    written(author="op", edits=[edit("op", AFTER)], comments=[comment("op", AFTER)]),
])
def test_text_a_person_approved_is_taken(tmp_path, monkeypatch, project, issue):
    assert why(tmp_path, monkeypatch, project, issue) is None


@pytest.mark.parametrize("issue, says", [
    (written(edits=[edit("alice", AFTER)]), "alice can't label issues here and edited the text of #7"),
    (written(edits=[edit("op", "2026-01-04T00:00:00Z"), edit("alice", AFTER)]), "alice"),  # op's later edit doesn't hide it
    (written(edits=[edit(None, AFTER)]), "a deleted account"),
    (written(edits=[edit("alice", "2026-01-02T00:00:00Z")]), "alice"),  # the very second of the label: nobody has read it
    (written(events=[labeled("op"), renamed("alice", AFTER)]), "changed the title of #7"),
    (written(comments=[comment("alice", AFTER)]), "wrote or edited a comment on #7"),
    (written(comments=[comment("alice", BEFORE, edited=AFTER)]), "comment on #7"),
    (written(tickets=[written(8, edits=[edit("bob", AFTER)])]), "bob can't label issues here and edited the text of #8"),
    (written(tickets=[written(8, author="bob", created=AFTER)]), "bob can't label issues here and opened ticket #8"),
    (written(tickets=[written(8, author="op", comments=[comment("alice", AFTER)])]), "comment on #8"),
    (written(parent=written(3, events=[renamed("bob", AFTER)])), "changed the title of #3"),
])
def test_what_an_outsider_wrote_after_the_label_is_held(tmp_path, monkeypatch, project, issue, says):
    text = why(tmp_path, monkeypatch, project, issue)
    assert says in text and "/factory ok 7" in text


@pytest.mark.parametrize("events, who", [
    ([labeled("alice")], "alice"),  # an issue template with labels: GitHub names the author
    ([labeled("github-actions[bot]")], "github-actions[bot]"),
    ([labeled("op", name="bug")], "an unknown account"),
    ([], "an unknown account"),
])
def test_a_label_no_person_who_may_label_added_approves_nothing(tmp_path, monkeypatch, project, events, who):
    assert f"was added by {who}, not by a person who can label" in why(tmp_path, monkeypatch, project, written(events=events))


def test_an_answer_about_permissions_that_failed_is_not_taken_for_a_no(project, monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", "HTTP 502"

    monkeypatch.setattr(tracker, "run", lambda *a, **k: R())
    with pytest.raises(common.Refused, match="502"):
        tracker.GitHubTracker(project.path).may_label("alice")


@pytest.fixture
def github(load, project, tmp_path, monkeypatch):
    def _github(issue, **state):
        d = fake_gh(tmp_path, monkeypatch, gh_state(written=issue, roles=ROLES, **state))
        project.config(tracker={"type": "github"}, code_host={"type": "github"})
        return load("factory-job", project), d

    return _github


def set_written(d, issue):
    state = json.loads((d / "state.json").read_text())
    (d / "state.json").write_text(json.dumps({**state, "written": issue}))


def test_a_changed_issue_waits_and_starts_no_job(github, project, capsys):
    mod, d = github(written(edits=[edit("alice", AFTER)]))
    mod.cmd_queue()
    row = capsys.readouterr().out.strip().split("\t")
    assert row[0] == "wait" and "edited the text" in row[4]
    with pytest.raises(mod.Refused, match="edited the text"):
        mod.cmd_create("7")
    assert mod.all_jobs() == [] and not list(project.jobs.glob("0*"))


def test_an_outsiders_answer_waits_for_a_person_and_then_the_job_goes_on(github, project, capsys):
    mod, d = github(written())
    mod.cmd_create("7")
    (job,) = mod.all_jobs()
    capsys.readouterr()
    (project.jobs / job["id"] / "intake.md").write_text("DECISION: NEEDS-INFO\n\n1. **Which?**\n   - Blue (recommended): x\n   - Red: y\n")
    mod.save(mod.advance(job, "needs-info"))
    state = json.loads((d / "state.json").read_text())
    state["issue"]["comments"] = [
        {"author": {"login": "op"}, "body": tracker.MARKER + "\nWhich?", "createdAt": BEFORE},
        {"author": {"login": "alice"}, "body": tracker.MARKER + "\nThe blue one.", "createdAt": AFTER}]  # forges the marker
    state["written"] = written(comments=[comment("alice", AFTER)])
    (d / "state.json").write_text(json.dumps(state))
    mod.cmd_queue()
    assert capsys.readouterr().out.startswith(f"wait\t7\t{job['id']}\tneeds-info\talice can't label issues here")
    with pytest.raises(mod.Refused, match="/factory ok 7"):
        mod.advance(mod.load(job["id"]), "intake")
    set_written(d, written(comments=[comment("alice", AFTER)], events=[labeled("op"), labeled("op", "2026-01-04T00:00:00Z")]))
    mod.cmd_ok("7")
    edits = [c[3:] for c in gh_calls(d) if c[:2] == ["issue", "edit"]][-2:]
    assert edits == [["--remove-label", "factory"], ["--add-label", "factory"]]
    assert "approved as it is now" in capsys.readouterr().out
    (project.jobs / job["id"] / "intake.md").write_text("DECISION: NEEDS-INFO\n\n1. **Which?**\n   - Blue (recommended): x\n   - Red: y\n")
    mod.save(mod.advance(mod.load(job["id"]), "intake"))
    text = (project.jobs / job["id"] / "issue.md").read_text()
    assert "### @alice" in text and "The blue one." in text and "### factory" in text and text.count("### factory") == 1


def test_the_factorys_own_comment_is_known_whoever_ran_it(github):
    mod, _ = github(written())
    say = lambda who: {"author": {"login": who}, "body": tracker.MARKER + "\nWhich?", "createdAt": BEFORE}
    assert mod.from_factory(say("op")) and mod.from_factory(say("tia"))  # another person's run, or another account's
    assert not mod.from_factory(say("alice"))


def test_ok_is_for_an_issue_that_is_in_the_queue(github, capsys):
    mod, d = github(written())
    state = json.loads((d / "state.json").read_text())
    state["issue"]["labels"] = []
    (d / "state.json").write_text(json.dumps(state))
    with pytest.raises(SystemExit):
        mod.cmd_ok("7")
    assert "isn't labeled factory" in capsys.readouterr().err
    assert not [c for c in gh_calls(d) if c[:2] == ["issue", "edit"]]


def test_markdown_issues_need_no_second_approval(project):
    md = tracker.MarkdownTracker(project.path)
    n = md.create_issue("T", "b", ["factory"], author="alice")
    md.comment_issue(n, "more", factory=False)
    assert md.unapproved(n, "factory") is None
