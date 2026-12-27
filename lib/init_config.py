"""`/factory init`'s writing half: confirmed answers → .factory/config.json, .gitignore lines, the label, a dry check.

The answers have the shape `detect.detect` proposes (its "proposal"); every key is optional.
"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import checks
import common
import runners
import tracker

GITIGNORE_LINES = [".factory/jobs/", ".factory/worktrees/"]


def config_from_answers(a):
    """The config the answers describe. Only what differs from the defaults is written, so the file stays short."""
    d = common.DEFAULTS
    cfg = {}
    if a.get("base_branch") and a["base_branch"] != d["base_branch"]:
        cfg["base_branch"] = a["base_branch"]
    for key in ("concurrency", "max_rounds"):
        if key in a and a[key] != d[key]:
            cfg[key] = a[key]
    if isinstance(a.get("merge_auto"), bool):
        cfg["merge"] = {"auto": a["merge_auto"]}  # recorded either way: the question was asked
    if a.get("held_paths"):  # kept with auto-merge off too, for the day it is turned on
        cfg.setdefault("merge", {})["held_paths"] = list(a["held_paths"])
    if a.get("tracker") and a["tracker"] != "github":
        cfg["tracker"] = {"type": a["tracker"]}
    if a.get("code_host") in ("github", "none"):
        cfg["code_host"] = {"type": a["code_host"]}
    if a.get("label") and a["label"] != d["labels"]["queue"]:
        cfg["labels"] = {"queue": a["label"]}
    full = [{"name": k, "command": c} for k, c in (a.get("checks") or {}).items() if c]
    targets = [{k: t[k] for k in ("name", "match", "command") if k in t} for t in a.get("targets") or []]
    if full or targets:
        cfg["checks"] = {}
        if targets:
            cfg["checks"]["round"] = {"targets": targets}
        if full:
            cfg["checks"]["full"] = {"commands": full}
    if a.get("runner") == "remote":
        cfg.setdefault("checks", {})["runner"] = "remote"
    if a.get("runner") == "remote" and a.get("hosts"):
        cfg["hosts"] = list(a["hosts"])  # names from the machine-wide hosts file; none means every host in it
    sc = a.get("screens") or {}
    if sc.get("command") or sc.get("reference"):
        cfg["screens"] = {k: sc[k] for k in ("command", "reference") if sc.get(k)}
    if sc.get("sizes") and list(sc["sizes"]) != d["screens"]["sizes"]:
        cfg.setdefault("screens", {})["sizes"] = list(sc["sizes"])
    if not sc.get("has_screens") and not sc.get("command"):  # no screens at all: no UX or UI review either
        cfg["surface_reviewers"] = {"ui": None}
    if isinstance(a.get("companions"), bool):
        cfg["companions"] = {"enabled": a["companions"]}  # recorded either way: the question was asked
    if a.get("context_files") and a["context_files"] != d["context_files"]:
        cfg["context_files"] = list(a["context_files"])
    worktree = {}
    if a.get("worktree_link"):
        worktree["link"] = list(a["worktree_link"])
    if a.get("isolate"):
        worktree["isolate"] = a["isolate"] if isinstance(a["isolate"], dict) else list(a["isolate"])
    if worktree:
        cfg["worktree"] = worktree
    return cfg


def validate(cfg):
    """What is wrong with the config, against docs/config.md."""
    return common.problems(common.merge_config(cfg))


def write_config(repo, cfg, force=False):
    """Write .factory/config.json. Raises Refused when it's invalid, or exists and force is not set."""
    bad = validate(cfg)
    if bad:
        raise common.ConfigError("; ".join(bad))
    path = common.state_dir(repo) / "config.json"
    if path.exists() and not force:
        raise common.Refused(f"{path} already exists: pass --force to replace it")
    cfg = json.loads(json.dumps(cfg))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n")
    return path


def update_gitignore(repo):
    """Add the state folders to .gitignore; returns the lines it added."""
    path = Path(repo) / ".gitignore"
    have = path.read_text().splitlines() if path.exists() else []
    add = [l for l in GITIGNORE_LINES if l not in have]
    if add:
        text = path.read_text() if path.exists() else ""
        sep = "" if not text or text.endswith("\n") else "\n"
        path.write_text(text + sep + "\n".join(add) + "\n")
    return add


def held_without_files(repo, cfg):
    """The held paths that match no tracked file: a slip, or a folder that is still to come."""
    files = common.run(["git", "ls-files", "-z"], cwd=repo).stdout.split("\0")
    alone = lambda p: common.held_patterns({"merge": {"held_paths": [p]}})[1:]
    return [p for p in (cfg.get("merge") or {}).get("held_paths", []) if not any(f and common.path_matches(f, alone(p)) for f in files)]


def create_labels(repo, labels):
    """Create every issue label the factory sets or reads, with gh; one that exists already is left as it is and counts as
    done. Returns [{"label", "ok", "message"}]."""
    out = []
    for key, about in tracker.LABEL_ABOUT.items():
        if not labels.get(key):
            continue
        ok, message = tracker.create_label(repo, labels[key], about)
        out.append({"label": labels[key], "ok": ok, "message": message})
    return out


def dry_check(repo, cfg, timeout_minutes=15):
    """Run each configured check command once on the base branch through the configured runner.

    The base branch is checked out in a throwaway worktree (the project's own checkout when it is already on a clean base
    branch). Returns a list of {"name", "command", "ok", "seconds", "tail"}.
    """
    base = cfg["base_branch"]
    names = {}
    for c in cfg["checks"]["full"]["commands"]:
        names[c["command"]] = c["name"]
    for t in cfg["checks"]["round"]["targets"]:
        names.setdefault(t["command"].replace("{files}", ""), t["name"])
    here = common.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, check=False).stdout.strip()
    dirty = common.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo, check=False).stdout.strip()
    tmp = None
    if here == base and not dirty:
        cwd = repo
    else:
        ref = next((r for r in (f"origin/{base}", base) if common.run(["git", "rev-parse", "--verify", "-q", r], cwd=repo,
                                                                       check=False).returncode == 0), None)
        if not ref:
            raise common.Refused(f"base branch {base} not found; the dry check needs it")
        tmp = Path(tempfile.mkdtemp(prefix="factory-dry-check-"))
        cwd = tmp / "tree"
        common.run(["git", "worktree", "add", "--detach", str(cwd), ref], cwd=repo)
    results = []
    try:
        for command, name in names.items():
            r = checks.run_check(command, cwd, timeout_minutes, runner=cfg["checks"]["runner"], hosts=cfg["hosts"],
                                 wait_minutes=30)  # someone is waiting for the answer
            results.append({"name": name, "command": command, "ok": r.exit_code == 0, "seconds": r.seconds,
                            "tail": "\n".join(r.output.strip().splitlines()[-5:])})
    finally:
        if tmp:
            common.run(["git", "worktree", "remove", "--force", str(cwd)], cwd=repo, check=False)
            shutil.rmtree(tmp, ignore_errors=True)
    return results


def check_host(entry, timeout=30):
    """Is this host reachable, can it make a folder in its workdir, and does it have rsync and timeout? A dict to show the
    user: {"reachable", "detail", "rsync", "timeout", "workdir"}. Nothing is written."""
    host = runners.parse_host(entry)
    rundir = f"{host['workdir']}/runs/.check-{os.getpid()}"
    ok, why = runners.probe(host, rundir, timeout=timeout)
    out = {"name": host["name"], "ssh": host["ssh"], "workdir": host["workdir"], "slots": host["slots"],
           "reachable": ok, "detail": why or "connected and made a folder in the workdir"}
    if ok:
        res = subprocess.run(runners.ssh_argv(host, "command -v rsync >/dev/null && echo rsync; command -v timeout >/dev/null && "
                                              "echo timeout; rm -rf -- " + shlex.quote(rundir)),
                             capture_output=True, text=True, timeout=timeout)
        found = res.stdout.split()
        out["rsync"], out["timeout"] = "rsync" in found, "timeout" in found
    return out


def add_host(entry, force=False, path=None):
    """Write the host into the hosts file after its reachability check; returns (written, the check). An unreachable host
    is written only when force is set."""
    check = check_host(entry)
    if not check["reachable"] and not force:
        return None, check
    return runners.write_hosts(entry, path), check
