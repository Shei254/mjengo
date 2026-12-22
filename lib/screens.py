"""Looking at screens (docs/adr/0017): the screens a spec names, saved by the project's own screenshot command through
the runner, paired with a reference design, and listed for the builder's notes and the UI reviewer.

Screen names come from a spec, which comes from an issue: they are data. A name is checked against a small alphabet
before it reaches the command's environment or a file name, so no shell syntax and no path traversal can ride on it.
"""

import json
import os
import re
import shutil
from pathlib import Path

import checks
import common

EXTENSIONS = ("png", "jpg", "jpeg", "webp")
NAME_RE = re.compile(r"^/$|^/?[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*/?$")
MAX_NAME = 120
MAX_SCREENS = 40


def command(cfg):
    """The project's screenshot command, or None."""
    return (cfg.get("screens") or {}).get("command") or None


def ui_review_enabled(cfg):
    """The UI review runs only when the project can take screens."""
    return command(cfg) is not None


def route(cfg, reviewers):
    """The reviewers with `ui` taken out when there is no screenshot command; returns (reviewers, note or None)."""
    if ui_review_enabled(cfg) or "ui" not in reviewers:
        return dict(reviewers), None
    kept = {k: v for k, v in reviewers.items() if k != "ui"}
    return kept, "no screenshot command (screens.command in .factory/config.json): the UI review is not routed"


def valid_name(name):
    return isinstance(name, str) and len(name) <= MAX_NAME and bool(NAME_RE.match(name))


def stem(name):
    """The file stem a screen is saved under: the name without its slashes at the ends, the others as dashes."""
    return name.strip("/").replace("/", "-") or "index"


def check_names(names):
    """The names, deduplicated in order. Refuses a name outside the alphabet, and two names that save to one file."""
    seen, stems = [], {}
    for n in names:
        if not valid_name(n):
            raise common.Refused(f"screen name {n[:60]!r} is not allowed: use a route or a name of letters, digits, . _ - "
                                 "and / between parts, starting each part with a letter or digit")
        if n in seen:
            continue
        s = stem(n)
        if s in stems:
            raise common.Refused(f"screens {stems[s]!r} and {n!r} would be saved under the same file name {s!r}")
        stems[s] = n
        seen.append(n)
    if len(seen) > MAX_SCREENS:
        raise common.Refused(f"the spec names {len(seen)} screens; at most {MAX_SCREENS} are taken at once")
    return seen


def spec_screens(spec_text):
    """The names in the spec's `## Screens` section: one backtick-quoted name or route per bullet."""
    out, inside = [], False
    for line in spec_text.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## screens"
            continue
        if inside:
            m = re.match(r"^\s*[-*]\s*`([^`]*)`", line)
            if m:
                out.append(m.group(1).strip())
    return out


def find_image(folder, name_stem, size, sized_only=True):
    """The regular file <stem>@<size>.<ext> in the folder (a reference may also be <stem>.<ext>); symlinks are ignored."""
    folder = Path(folder)
    wanted = [f"{name_stem}@{size}"] + ([] if sized_only else [name_stem])
    for base in wanted:
        for ext in EXTENSIONS:
            p = folder / f"{base}.{ext}"
            if p.is_file() and not p.is_symlink():
                return p
    return None


def make_pairs(built_dir, reference_dir, names, sizes, out_dir, reference_given=None):
    """Copy the saved screens into out_dir as <stem>@<size>.built.<ext> and, beside it, <stem>@<size>.reference.<ext>.

    Returns one entry per screen and size: {screen, size, built, reference, status}, the paths relative to out_dir.
    status: paired, built-only (no reference design given), no-reference (given, but nothing for this screen), missing
    (the command saved nothing for it).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    given = bool(reference_dir) if reference_given is None else reference_given
    rows = []
    for name in names:
        s = stem(name)
        for size in sizes:
            built = find_image(built_dir, s, size)
            ref = find_image(reference_dir, s, size, sized_only=False) if reference_dir else None
            row = {"screen": name, "size": size, "built": None, "reference": None}
            if built:
                row["built"] = f"{s}@{size}.built{built.suffix.lower()}"
                shutil.copyfile(built, out_dir / row["built"])
            if ref and built:
                row["reference"] = f"{s}@{size}.reference{ref.suffix.lower()}"
                shutil.copyfile(ref, out_dir / row["reference"])
            row["status"] = ("missing" if not built else "paired" if ref else "no-reference" if given else "built-only")
            rows.append(row)
    return rows


def listing(rows, out_dir):
    """The text for the builder's notes: one line per screen and size, with the absolute paths."""
    lines = []
    for r in rows:
        paths = [str(Path(out_dir) / p) for p in (r["reference"], r["built"]) if p]
        what = {"paired": "reference and built", "built-only": "built", "no-reference": "built (no reference for this screen)",
                "missing": "NOT SAVED by the screenshot command"}[r["status"]]
        lines.append(f"- {r['screen']} at {r['size']}px: {what}" + (": " + " ".join(paths) if paths else ""))
    return "\n".join(lines)


def write_manifest(out_dir, rows):
    out_dir = Path(out_dir)
    (out_dir / "screens.json").write_text(json.dumps(rows, indent=2) + "\n")
    (out_dir / "screens.md").write_text("# Screens\n\n" + listing(rows, out_dir) + "\n")


def reference_form(cfg):
    """How the reference design is given: ("folder", path text), ("command", text) or None. A plain string is a folder;
    a command is always written out as {"command": "..."}, so a mistyped folder is never run as a command."""
    ref = (cfg.get("screens") or {}).get("reference")
    if not ref:
        return None
    if isinstance(ref, str):
        return "folder", ref
    if ref.get("command"):
        return "command", ref["command"]
    return "folder", ref["folder"]


def reference_folder(cfg, cwd):
    """The reference folder (relative to the worktree, or absolute) when it exists, else None."""
    form = reference_form(cfg)
    if not form or form[0] != "folder":
        return None
    p = Path(form[1])
    p = p if p.is_absolute() else Path(cwd) / p
    return p.resolve() if p.is_dir() else None


def reference_problem(cfg, cwd):
    """A sentence when the reference is a folder that is not there (the screens are then taken without a reference)."""
    form = reference_form(cfg)
    if form and form[0] == "folder" and reference_folder(cfg, cwd) is None:
        return (f"the reference folder {form[1]!r} is not in the worktree (a folder that is untracked or ignored is not "
                "there): the screens are taken without a reference")
    return None


def inside(folder, root):
    """A folder a run saved, only when it is a real folder under root: a symlink (fetched from a host) is never followed."""
    folder, root = Path(folder), Path(root)
    return folder.is_dir() and not folder.is_symlink() and folder.resolve().parent == root.resolve()


def _wrap(cmd):
    """The user's command, run with $MJENGO_SCREENS_DIR set to a folder inside the runner's artifacts folder."""
    return f'export MJENGO_SCREENS_DIR="$MJENGO_ARTIFACTS/screens"; mkdir -p "$MJENGO_SCREENS_DIR"\n{cmd}'


def take(cfg, cwd, names, out_dir, runner=None, hosts=None, timeout_minutes=30, log_path=None, who=""):
    """Run the screenshot command (and the reference command, when that is what the reference is) through the runner
    and pair the pictures. The names are checked first and reach the command only as $MJENGO_SCREENS, space separated.

    Returns (rows, results) where results are the runner Results; a command that fails raises Refused with its log tail.
    """
    cmd = command(cfg)
    if not cmd:
        raise common.Refused("no screenshot command: set screens.command in .factory/config.json (docs/config.md)")
    names = check_names(names)
    sizes = list(cfg["screens"]["sizes"])
    out_dir = Path(out_dir)
    raw = out_dir / ".raw"
    shutil.rmtree(raw, ignore_errors=True)
    env = {"MJENGO_SCREENS": " ".join(names), "MJENGO_SIZES": " ".join(str(s) for s in sizes)}
    runner = runner or cfg["checks"]["runner"]
    kw = dict(runner=runner, env=env, kind="e2e", hosts=hosts or cfg.get("hosts") or None,
              wait_minutes=cfg["checks"]["wait_minutes"], who=who)
    results = {}

    def run(label, text):
        res = checks.run_check(_wrap(text), cwd, timeout_minutes, artifacts_dir=raw / label, log_path=log_path, **kw)
        results[label] = res
        if res.exit_code != 0 or res.infra:
            tail = "\n".join(res.output.strip().splitlines()[-15:])
            raise common.Refused(f"the {'screenshot' if label == 'built' else 'reference'} command failed "
                                 f"(exit {res.exit_code}{', not counted' if res.infra else ''}):\n{tail}")
        folder = (Path(res.artifacts) if res.artifacts else raw / label) / "screens"
        return folder if inside(folder, folder.parent) and not folder.parent.is_symlink() else raw / "none"

    built = run("built", cmd)
    form = reference_form(cfg)
    ref_dir = reference_folder(cfg, cwd)
    if form and form[0] == "command":
        ref_dir = run("reference", form[1])
    rows = make_pairs(built, ref_dir, names, sizes, out_dir, reference_given=form is not None)
    write_manifest(out_dir, rows)
    shutil.rmtree(raw, ignore_errors=True)
    return rows, results


def default_out(repo, job_id):
    """Where a job's screens go unless told otherwise: the machine's cache folder, never the worktree or the job folder."""
    base = Path(os.environ.get("MJENGO_CACHE") or Path.home() / ".cache" / "mjengo")
    return base / "screens" / common.repo_root(repo).name / job_id
