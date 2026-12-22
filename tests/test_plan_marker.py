"""A queued job's plan is requested once: the marker keeps the queue from listing it again while the writer runs."""

import os
import time

import pytest

from conftest import spec_with
from test_state_machine import FakeTracker


@pytest.fixture
def jm(load, project):
    project.config()
    mod = load("factory-job", project)
    mod.T = FakeTracker()
    return mod


def test_plan_marker_stops_a_second_writer_until_it_goes_stale(jm, project, capsys):
    project.make_job("001-a", stage="build", worktree=False, spec=spec_with("src/a.py"))
    queued = project.make_job("002-b", stage="queued", worktree=False, spec=spec_with("src/a.py"))
    jm.T.in_flight_prs = lambda: []
    jm.T.list_queue = lambda label: [{"number": 2, "title": "b"}]

    def row():
        jm.cmd_queue()
        rows = [l.split("\t") for l in capsys.readouterr().out.splitlines()]
        return [r for r in rows if r[2] == "002-b"][-1][0]

    assert row() == "plan"
    jm.cmd_plan(queued)
    capsys.readouterr()
    assert row() == "wait"
    with pytest.raises(jm.Refused, match="no plan is wanted"):
        jm.cmd_plan(queued)
    marker = project.jobs / "002-b" / "plan.started"
    old = time.time() - jm.PLAN_STALE_SECONDS - 60
    os.utime(marker, (old, old))
    assert row() == "plan"
    (project.jobs / "002-b" / "plan.md").write_text("plan\n")
    assert row() == "wait"


def test_only_a_queued_job_can_be_planned(jm, project):
    job = project.make_job("003-c", stage="build", worktree=False)
    with pytest.raises(jm.Refused, match="not queued"):
        jm.cmd_plan(job)
