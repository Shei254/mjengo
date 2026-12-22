"""Looking at screens (M5): routing, the pair naming, a fake screenshot command through the local and the remote runner,
and screen names that are hostile (they come from an issue)."""

import json
import os
from pathlib import Path

import pytest

import common
import detect
import init_config
import screens
from conftest import git
from test_remote import REAL_RSYNC, fake_net, host, hosts_file  # noqa: F401  (fake_net is a fixture)

# A fake screenshot command: one picture per screen and width, named by the contract, holding what it was asked for.
FAKE_SHOT = (
    r'for n in $MJENGO_SCREENS; do s=${n#/}; s=${s%/}; s=${s//\//-}; [ -z "$s" ] && s=index; '
    'for w in $MJENGO_SIZES; do echo "built $n $w" > "$MJENGO_SCREENS_DIR/$s@$w.png"; done; done'
)
SPEC = "# T\n\n## Summary\n- x\n\n## Screens\n- `/staff/list`\n- `settings-dialog`\n- `/`\n\n## Files\n- `a.txt`\n"


def intake_job(project, spec=SPEC):
    return project.make_job("001-a", stage="build", spec=spec)


def routed(project, **cfg):
    project.config(**cfg)
    project.make_job("001-a", stage="intake", worktree=False)
    (project.jobs / "001-a" / "intake.md").write_text("DECISION: ACCEPT\nRISK: high\nSURFACES: ui, security\n\nbody\n")
    res = project.run("factory-route", "001-a")
    assert res.returncode == 0, res.stderr
    return project.job("001-a")["agents"]["reviewers"], res.stdout


# ---- routing ----------------------------------------------------------------------------------------------


def test_the_ui_review_is_routed_only_when_there_is_a_screenshot_command(project):
    reviewers, out = routed(project, screens={"command": "pnpm shots"})
    assert reviewers == {"code": "sonnet", "ux": "sonnet", "ui": "sonnet", "security": "opus"}
    assert "not routed" not in out


def test_without_the_command_ui_is_left_out_with_a_reason_and_ux_stays(project):
    reviewers, out = routed(project)
    assert reviewers == {"code": "sonnet", "ux": "sonnet", "security": "opus"}
    assert "UI review is not routed" in out and "screens.command" in out


def test_an_empty_command_counts_as_none(project):
    reviewers, _ = routed(project, screens={"command": ""})
    assert "ui" not in reviewers


def test_route_helper_keeps_a_project_without_ui_untouched():
    cfg = common.merge_config({})
    assert screens.route(cfg, {"code": "haiku"}) == ({"code": "haiku"}, None)


def test_screen_settings_are_validated():
    for bad in ({"sizes": []}, {"sizes": [0]}, {"sizes": ["a"]}, {"sizes": [1280] * 7}, {"command": 3}, {"sizes": [True]}):
        assert common.problems(common.merge_config({"screens": bad})), bad
    assert common.problems(common.merge_config({"screens": {"command": "x", "reference": "design", "sizes": [800]}})) == []


# ---- names and pairs --------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["/staff/list", "settings-dialog", "/", "a.b_c", "/a/b/", "Button--primary", "x" * 100])
def test_good_names(name):
    assert screens.valid_name(name)


@pytest.mark.parametrize("name", [
    "", " ", "a b", "../x", "a/../b", "/..", "./a", "a//b", "-rf", "/-x", "a;touch pwned", "a$(touch pwned)", "a`id`",
    "a|b", "a&b", "a'b", 'a"b', "a\nb", "a\\b", "~/x", "a?x=1", "a#b", "x" * 121, "é", None, 3,
])
def test_bad_names(name):
    assert not screens.valid_name(name)


def test_stems_and_clashes():
    assert [screens.stem(n) for n in ("/staff/list", "settings-dialog", "/", "/a/")] == ["staff-list", "settings-dialog", "index", "a"]
    assert screens.check_names(["/a", "/a", "b"]) == ["/a", "b"]
    with pytest.raises(common.Refused, match="same file"):
        screens.check_names(["a/b", "a-b"])
    with pytest.raises(common.Refused, match="not allowed"):
        screens.check_names(["fine", "bad name"])
    with pytest.raises(common.Refused, match="at most"):
        screens.check_names([f"s{i}" for i in range(screens.MAX_SCREENS + 1)])


def test_the_spec_section_is_read_as_data():
    spec = SPEC + "\n## Screens\n- `again`\n"
    assert screens.spec_screens(spec) == ["/staff/list", "settings-dialog", "/", "again"]
    assert screens.spec_screens("## Files\n- `/x`\n") == []
    assert screens.spec_screens("## Screens\nno bullets\n- plain text\n") == []


def test_pairs_are_named_so_they_sort_together(tmp_path):
    built, ref, out = tmp_path / "b", tmp_path / "r", tmp_path / "o"
    built.mkdir()
    ref.mkdir()
    for name in ("staff-list@1280.png", "staff-list@360.png", "index@1280.jpg"):
        (built / name).write_text("b " + name)
    (ref / "staff-list@1280.png").write_text("r1280")
    (ref / "staff-list.png").write_text("r-any-width")  # a reference without a width serves every width
    (ref / "index@1280.jpg").symlink_to("/etc/hostname")  # symlinks are never followed
    rows = screens.make_pairs(built, ref, ["/staff/list", "/", "gone"], [1280, 360], out)
    by = {(r["screen"], r["size"]): r for r in rows}
    assert by[("/staff/list", 1280)] == {"screen": "/staff/list", "size": 1280, "status": "paired",
                                         "built": "staff-list@1280.built.png", "reference": "staff-list@1280.reference.png"}
    assert (out / "staff-list@360.reference.png").read_text() == "r-any-width"
    assert by[("/", 1280)]["status"] == "no-reference" and by[("/", 1280)]["reference"] is None
    assert by[("gone", 360)]["status"] == "missing" and by[("gone", 360)]["built"] is None
    assert sorted(p.name for p in out.iterdir() if "staff-list@1280" in p.name) == [
        "staff-list@1280.built.png", "staff-list@1280.reference.png"]
    text = screens.listing(rows, out)
    assert "NOT SAVED" in text and str(out / "staff-list@1280.reference.png") in text and "/staff/list at 360px" in text


def test_without_a_reference_only_built_pictures_are_saved(tmp_path):
    built = tmp_path / "b"
    built.mkdir()
    (built / "a@1280.png").write_text("x")
    (row,) = screens.make_pairs(built, None, ["a"], [1280], tmp_path / "o")
    assert row["status"] == "built-only" and row["reference"] is None and (tmp_path / "o" / "a@1280.built.png").exists()


# ---- the command through the local runner ------------------------------------------------------------------


def shots(project, command=FAKE_SHOT, spec=SPEC, design=None, **screen_cfg):
    project.config(screens={"command": command, **screen_cfg})
    intake_job(project, spec)
    for name, text in (design or {}).items():  # a reference folder in the job's worktree
        (project.path / ".factory" / "worktrees" / "001-a" / "design" / name).parent.mkdir(exist_ok=True)
        (project.path / ".factory" / "worktrees" / "001-a" / "design" / name).write_text(text)
    out = project.path.parent / "out"
    return project.run("factory-screens", "001-a", "--out", str(out)), out


def test_the_local_runner_takes_every_named_screen_at_every_size(project):
    res, out = shots(project)
    assert res.returncode == 0, res.stderr + res.stdout
    names = sorted(p.name for p in out.iterdir())
    assert names == sorted([f"{s}@{w}.built.png" for s in ("staff-list", "settings-dialog", "index") for w in (1280, 360)]
                           + ["screens.json", "screens.md"])
    assert (out / "staff-list@360.built.png").read_text() == "built /staff/list 360\n"
    assert "/staff/list at 1280px: built" in res.stdout and "NOT SAVED" not in res.stdout
    assert (out / "screens.md").read_text().startswith("# Screens")
    assert not (out / ".raw").exists()
    assert not list(project.path.glob("**/*.png"))  # nothing is saved in the project itself


def test_a_reference_folder_makes_pairs_and_a_reference_command_does_too(project):
    res, out = shots(project, design={"index@360.png": "ref"}, reference="design", sizes=[360])
    assert res.returncode == 0, res.stderr
    assert (out / "index@360.reference.png").read_text() == "ref" and (out / "index@360.built.png").exists()
    assert (out / "staff-list@360.built.png").exists() and not (out / "staff-list@360.reference.png").exists()
    assert "no reference for this screen" in res.stdout


def test_a_reference_command_saves_the_reference_screens(project):
    ref_cmd = FAKE_SHOT.replace("built ", "design ")
    res, out = shots(project, reference={"command": ref_cmd}, sizes=[360, 1280])
    assert res.returncode == 0, res.stderr
    assert (out / "staff-list@1280.reference.png").read_text() == "design /staff/list 1280\n"
    assert "reference and built" in res.stdout


def test_a_screen_the_command_does_not_save_is_listed_as_not_saved(project):
    res, out = shots(project, command='echo x > "$MJENGO_SCREENS_DIR/index@360.png"', sizes=[360])
    assert res.returncode == 0
    assert "- /staff/list at 360px: NOT SAVED" in res.stdout and "- / at 360px: built" in res.stdout


def test_a_failing_command_is_reported_with_its_log(project):
    res, _ = shots(project, command="echo no browser >&2; exit 3")
    assert res.returncode == 1 and "exit 3" in res.stderr and "no browser" in res.stderr


def test_no_command_means_nothing_to_do_and_exit_2(project):
    project.config()
    intake_job(project)
    res = project.run("factory-screens", "001-a")
    assert res.returncode == 2 and "not routed" in res.stdout
    assert project.run("factory-screens", "--check").returncode == 2
    project.config(screens={"command": "x"})
    assert project.run("factory-screens", "--check").returncode == 0


def test_a_spec_without_screens_takes_none(project):
    res, out = shots(project, spec="# T\n\n## Files\n- `a`\n")
    assert res.returncode == 0 and "names no screens" in res.stdout and not out.exists()


def test_the_sizes_and_names_reach_the_command_only_as_environment(project):
    res, out = shots(project, command='echo "$MJENGO_SCREENS|$MJENGO_SIZES" > "$MJENGO_SCREENS_DIR/index@360.png"', sizes=[360, 800])
    assert res.returncode == 0
    assert (out / "index@360.built.png").read_text() == "/staff/list settings-dialog /|360 800\n"


# ---- hostile names -----------------------------------------------------------------------------------------


HOSTILE = ["a$(touch pwned)", "a;touch pwned", "a`touch pwned`", "../../../tmp/evil", "a b|touch pwned", "-rf", "a'\"&touch pwned", "/etc/../passwd"]


@pytest.mark.parametrize("name", [n for n in HOSTILE if "`" not in n])  # a backtick can't be written inside the quoted name
def test_a_hostile_name_in_the_spec_runs_nothing_and_writes_nothing(project, name):
    marker = project.path.parent / "ran"
    spec = SPEC.replace("`settings-dialog`", f"`{name}`")
    res, out = shots(project, command=f"touch {marker}; " + FAKE_SHOT, spec=spec)
    assert res.returncode == 1 and "not allowed" in res.stderr
    assert not marker.exists() and not out.exists()
    assert not list(project.path.parent.rglob("pwned")) and not list(Path("/tmp").glob("evil*"))


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_name_on_the_command_line_is_refused_too(project, name):
    project.config(screens={"command": "touch ../ran"})
    intake_job(project)
    res = project.run("factory-screens", "001-a", "--screen", name, "--out", str(project.path.parent / "out"))
    assert res.returncode == 1 and not (project.path.parent / "ran").exists()


def test_a_job_id_cannot_leave_the_jobs_folder(project):
    project.config(screens={"command": "true"})
    res = project.run("factory-screens", "../../x")
    assert res.returncode == 1 and "not a job id" in res.stderr


def test_screen_files_never_land_outside_the_output_folder(tmp_path):
    built = tmp_path / "b"
    built.mkdir()
    (tmp_path / "escape@1280.png").write_text("no")
    (built / "x@1280.png").write_text("ok")
    with pytest.raises(common.Refused):
        screens.check_names(["../escape"])
    rows = screens.make_pairs(built, None, ["x"], [1280], tmp_path / "out")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["x@1280.built.png"] and rows[0]["status"] == "built-only"


# ---- the remote runner (fake ssh and rsync) ------------------------------------------------------------------


@pytest.mark.skipif(not REAL_RSYNC, reason="rsync is not installed")
def test_a_remote_host_takes_the_screens_and_they_come_back(fake_net, project, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(fake_net / "sched-state"))
    keep = os.environ.get("MJENGO_HOSTS")
    try:
        hosts_file(fake_net, host(fake_net, "h1"))
        cmd = FAKE_SHOT + '; echo "on $(basename "$(dirname "$PWD")")" > "$MJENGO_SCREENS_DIR/where@360.txt"'
        project.config(checks={"runner": "remote"}, screens={"command": cmd, "reference": "design", "sizes": [360]})
        intake_job(project)
        (project.path / ".factory" / "worktrees" / "001-a" / "design").mkdir()
        (project.path / ".factory" / "worktrees" / "001-a" / "design" / "index@360.png").write_text("ref")
        out = project.path.parent / "out"
        res = project.run("factory-screens", "001-a", "--out", str(out))
        assert res.returncode == 0, res.stderr + res.stdout
        assert (out / "staff-list@360.built.png").read_text() == "built /staff/list 360\n"
        assert (out / "index@360.reference.png").read_text() == "ref" and (out / "index@360.built.png").exists()
        assert not list((fake_net / "work-h1" / "runs").iterdir())  # the run's folder is gone, the pictures are here
        log = (fake_net / "ssh.log").read_text()
        assert "MJENGO_SCREENS=" in log and "/staff/list settings-dialog /" in log
    finally:
        os.environ["MJENGO_HOSTS"] = keep or ""


@pytest.mark.skipif(not REAL_RSYNC, reason="rsync is not installed")
def test_a_hostile_name_never_reaches_a_remote_host(fake_net, project, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(fake_net / "sched-state"))
    keep = os.environ.get("MJENGO_HOSTS")
    try:
        hosts_file(fake_net, host(fake_net, "h1"))
        project.config(checks={"runner": "remote"}, screens={"command": FAKE_SHOT})
        intake_job(project, SPEC.replace("`settings-dialog`", "`a;touch pwned`"))
        res = project.run("factory-screens", "001-a", "--out", str(project.path.parent / "out"))
        assert res.returncode == 1
        assert not (fake_net / "ssh.log").exists() and not list(fake_net.rglob("pwned"))
    finally:
        os.environ["MJENGO_HOSTS"] = keep or ""


# ---- init ------------------------------------------------------------------------------------------------------


def make_repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if isinstance(text, str) else json.dumps(text))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.mark.parametrize("dep, tool, needle", [
    ("@playwright/test", "Playwright", "playwright test"),
    ("@storybook/test-runner", "Storybook test-runner", "test-storybook"),
    ("cypress", "Cypress", "cypress run"),
])
def test_init_proposes_a_detected_screenshot_tool_and_runs_nothing(tmp_path, dep, tool, needle):
    repo = make_repo(tmp_path, {"package.json": {"name": "r", "devDependencies": {dep: "1", "react": "1"}, "scripts": {"test": "t"}}})
    out = detect.detect(repo)
    shot = out["proposal"]["screens"]["command"]
    assert needle in shot and any(tool in e for e in out["evidence"]["screens"])
    assert out["proposal"]["screens"]["has_screens"] is True
    assert sorted(p.name for p in repo.iterdir() if p.name != ".git") == ["package.json"]  # detection only reads


def test_a_screenshot_script_wins_over_a_tool_and_nothing_found_proposes_nothing(tmp_path):
    repo = make_repo(tmp_path, {"package.json": {"name": "r", "devDependencies": {"cypress": "1"},
                                                   "scripts": {"screenshots": "x"}}})
    assert detect.detect(repo)["proposal"]["screens"]["command"] == "npm run screenshots"
    repo2 = make_repo(tmp_path / "two", {"README.md": "x"}) if (tmp_path / "two").mkdir() is None else None
    assert detect.detect(repo2)["proposal"]["screens"]["command"] is None


def test_init_records_the_command_the_reference_and_the_sizes():
    answers = {"screens": {"has_screens": True, "command": "pnpm shots", "reference": "prototype", "sizes": [1024, 390]}}
    cfg = init_config.config_from_answers(answers)
    assert cfg["screens"] == {"command": "pnpm shots", "reference": "prototype", "sizes": [1024, 390]}
    assert init_config.validate(cfg) == []
    cfg = init_config.config_from_answers({"screens": {"has_screens": True, "command": None, "reference": None,
                                                       "sizes": [1280, 360]}})
    assert "screens" not in cfg and "ui" in common.merge_config(cfg)["surface_reviewers"]
    with pytest.raises(common.ConfigError):
        init_config.write_config(Path("/nonexistent-never-written"), {"screens": {"sizes": [-5]}})


def test_a_reference_folder_that_is_not_in_the_worktree_is_no_reference_and_never_a_command(project):
    marker = project.path.parent / "ran"
    res, out = shots(project, reference=f"touch {marker}; prototype", sizes=[360])
    assert res.returncode == 0, res.stderr
    assert "is not in the worktree" in res.stderr and not marker.exists()
    assert (out / "index@360.built.png").exists() and "no reference for this screen" in res.stdout


def test_the_two_reference_forms_are_validated():
    ok = [None, "design", {"folder": "d"}, {"command": "x"}]
    for r in ok:
        assert common.problems(common.merge_config({"screens": {"reference": r}})) == [], r
    for r in (3, {}, {"folder": 1}, {"other": "x"}, {"folder": "a", "command": "b"}, []):
        assert common.problems(common.merge_config({"screens": {"reference": r}})), r


def test_a_symlinked_screens_folder_from_a_host_is_not_followed(tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "index@1280.png").write_text("LOCAL-SECRET")
    raw = tmp_path / "raw" / "built"
    raw.mkdir(parents=True)
    (raw / "screens").symlink_to(secret)
    assert not screens.inside(raw / "screens", raw)
    (raw / "real").mkdir()
    assert screens.inside(raw / "real", raw)


@pytest.mark.skipif(not REAL_RSYNC, reason="rsync is not installed")
def test_a_remote_command_that_links_screens_to_a_local_folder_gets_nothing_copied(fake_net, project, monkeypatch):
    monkeypatch.setenv("MJENGO_STATE", str(fake_net / "sched-state"))
    keep = os.environ.get("MJENGO_HOSTS")
    try:
        hosts_file(fake_net, host(fake_net, "h1"))
        secret = fake_net / "secret"
        secret.mkdir()
        (secret / "index@360.png").write_text("LOCAL-SECRET")
        cmd = f'rm -rf "$MJENGO_SCREENS_DIR"; ln -s {secret} "$MJENGO_SCREENS_DIR"'
        project.config(checks={"runner": "remote"}, screens={"command": cmd, "sizes": [360]})
        intake_job(project)
        out = project.path.parent / "out"
        res = project.run("factory-screens", "001-a", "--out", str(out))
        assert res.returncode == 0, res.stderr
        assert "NOT SAVED" in res.stdout and not list(out.glob("*.png"))
        assert not [p for p in out.rglob("*") if p.is_file() and "LOCAL-SECRET" in p.read_text()]
    finally:
        os.environ["MJENGO_HOSTS"] = keep or ""
