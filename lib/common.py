"""Shared by the factory scripts: where the plugin and the project are, and the project's settings.

The project's settings are `.factory/config.json`, merged over DEFAULTS (docs/config.md lists every key).
Nothing in the plugin names a project, a tool or a port: whatever varies is read from there.
"""

import copy
import fnmatch
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

STATE_DIR = ".factory"


class Refused(Exception):
    """An operation the factory refuses. The message says why."""


class ConfigError(Refused):
    """.factory/config.json is missing something, or says something the plugin can't do."""


# Dollars per million tokens, from https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-25). `long` holds
# the prices of a request whose whole prompt, cache included, is over `above` tokens.
OPUS = {"input": 4.0, "output": 20.0, "cache_write_5m": 5.0, "cache_write_1h": 8.0, "cache_read": 0.20}
SONNET = {"input": 2.0, "output": 10.0, "cache_write_5m": 2.5, "cache_write_1h": 4.0, "cache_read": 0.10}
PRICES = {
    "claude-opus-5-6": OPUS,
    "claude-opus-5-5": OPUS,
    "claude-sonnet-5-6": SONNET,
    "claude-sonnet-5-5": SONNET,
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write_5m": 0.125, "cache_write_1h": 0.20, "cache_read": 0.01,
                         "long": {"above": 100000, "input": 0.50, "output": 2.50, "cache_write_5m": 0.625,
                                  "cache_write_1h": 1.0, "cache_read": 0.05}},
}

DEFAULTS = {
    "base_branch": "main",
    "merge_method": "merge",
    "merge": {"auto": False, "held_paths": [], "checks_minutes": 60},
    "concurrency": 2,
    "max_rounds": 3,
    "max_tickets": 5,
    "tracker": {"type": "github"},
    "code_host": {"type": "auto"},
    "labels": {"queue": "factory", "needs_info": "factory:needs-info", "needs_human": "factory:needs-human",
               "ticket_ready": None},
    "routing": {"low": {"code": "haiku"}, "medium": {"code": "sonnet"}, "high": {"code": "sonnet"}},
    "surface_reviewers": {
        "ui": {"ux": "sonnet", "ui": "sonnet"},
        "security": {"security": "opus"},
    },
    "protected_paths": [".factory/config.json"],
    "context_files": ["AGENTS.md", "CLAUDE.md"],
    "agent_notes": {},
    "worktree": {"link": [], "setup": None, "rules": [], "isolate": []},
    "queue": {"ignore_files": []},
    "checks": {
        "runner": "local",
        "wait_minutes": 720,
        "round": {"timeout_minutes": 90, "parallel": False, "targets": []},
        "full": {"timeout_minutes": 180, "parallel": False, "rerun": True, "commands": []},
    },
    "workers": {"sources": ["claude"], "lease_minutes": 20, "max_minutes": 60, "max_attempts": 3, "same_failure_limit": 2,
                "fallback_minutes": 30, "default_slots": 4, "pause_minutes": 5, "split_model": "opus"},
    "research": {"enabled": True},
    "retro": {"enabled": False, "window": 3},
    "companions": {"enabled": False},
    "hosts": [],
    "screens": {"command": None, "reference": None, "sizes": [1280, 360]},
    "sync": {"max_attempts": 3},
    "repeats": {"patterns": [], "transient": []},
    "ports": {"base": 6100, "step": 10},
    "dashboard": {"port": 8010, "remote_runs": None},
    "prices_usd_per_mtok": PRICES,
}


def plugin_root():
    """The plugin's own folder: ${CLAUDE_PLUGIN_ROOT} when Claude Code sets it, else where this file lives."""
    env = os.environ.get("CLAUDE_PLUGIN_ROOT")
    return Path(env).resolve() if env else Path(__file__).resolve().parents[1]


def plugin_bin():
    return plugin_root() / "bin"


def run(cmd, cwd=None, check=True, input=None):
    # surrogateescape: git can name a file whose name isn't UTF-8, and that must not stop a command
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="surrogateescape", input=input)
    if check and res.returncode != 0:
        raise Refused(f"`{' '.join(map(str, cmd))}` failed: {(res.stderr or res.stdout).strip()}")
    return res


def repo_root(start=None):
    """The project's main checkout, from anywhere inside it, a job's worktree included.

    FACTORY_REPO overrides it. Otherwise it is the parent of git's common dir, so a script run in
    .factory/worktrees/<job> still finds the project's .factory/ rather than the worktree's.
    """
    if os.environ.get("FACTORY_REPO"):
        return Path(os.environ["FACTORY_REPO"]).resolve()
    here = Path(start or os.getcwd())
    res = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=here, capture_output=True, text=True)
    if res.returncode != 0:
        raise Refused(f"{here} is not inside a git repository")
    common = Path(res.stdout.strip())
    common = common if common.is_absolute() else (here / common)
    common = common.resolve()
    if common.name == ".git":
        return common.parent
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=here, capture_output=True, text=True)
    return Path(top.stdout.strip()).resolve()


def require_platform():
    """Refuse where the checks can't run: the test queue and the remote slots are locks taken with util-linux's `flock`,
    which macOS doesn't have. Without this every check would fail as if the project were broken."""
    if not shutil.which("flock"):
        raise Refused("mjengo runs on Linux (WSL included): it needs the `flock` command, and there is none on the PATH here. "
                      "On Linux it comes with util-linux. macOS is not supported yet.")


def state_dir(repo):
    return Path(repo) / STATE_DIR


def jobs_dir(repo):
    return state_dir(repo) / "jobs"


def worktrees_dir(repo):
    return state_dir(repo) / "worktrees"


def deep_merge(base, extra):
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


TRACKERS = {"github", "markdown"}
CODE_HOSTS = {"auto", "github", "none"}
RUNNERS = {"local", "remote"}
CHECK_KINDS = {"unit", "typecheck", "lint", "e2e", "command"}
ISOLATE = {"maven", "npm", "pnpm", "yarn", "gradle"}
WORKER_SOURCES = {"claude", "opencode"}


def merge_config(user):
    """The defaults with the project's settings over them. A `null` surface reviewer removes that surface."""
    cfg = deep_merge(DEFAULTS, user)
    if isinstance(cfg.get("surface_reviewers"), dict):
        cfg["surface_reviewers"] = {k: v for k, v in cfg["surface_reviewers"].items() if v is not None}
    return cfg


def problems(cfg):
    """What is wrong with a merged config; an empty list when it is usable."""
    bad = []

    def want(cond, msg):
        if not cond:
            bad.append(msg)

    want(isinstance(cfg["base_branch"], str) and cfg["base_branch"], "base_branch must be a branch name")
    want(cfg["merge_method"] in {"merge", "squash", "rebase"}, "merge_method must be merge, squash or rebase")
    m = cfg["merge"]
    want(isinstance(m, dict) and isinstance(m.get("auto"), bool), "merge.auto must be true or false")
    want(isinstance(m, dict) and isinstance(m.get("checks_minutes"), (int, float)) and not isinstance(m["checks_minutes"], bool)
         and m["checks_minutes"] > 0, "merge.checks_minutes must be a number of minutes above 0")
    held = m.get("held_paths") if isinstance(m, dict) else None
    want(isinstance(held, list) and all(isinstance(p, str) and p.strip() for p in held),
         "merge.held_paths must be a list of globs, such as \"db/migrations/\"")
    for p in held if isinstance(held, list) else ():
        want(not isinstance(p, str) or not p.strip() or holdable(p),
             f"merge.held_paths: {p!r} would hold nothing. Write a path from the project's root, one per entry, without {{a,b}}, !, .. or //; "
             "\"*\" holds everything")
    # Unlike elsewhere, an unknown key stops the factory here: a misspelled held_paths would let every change merge by itself.
    for key in sorted(set(m) - set(DEFAULTS["merge"])) if isinstance(m, dict) else ():
        want(False, f"merge.{key} is not a setting; merge takes {', '.join(DEFAULTS['merge'])}")
    for key in ("concurrency", "max_rounds", "max_tickets"):
        want(isinstance(cfg[key], int) and cfg[key] >= 1, f"{key} must be a whole number of at least 1")
    want(cfg["tracker"].get("type") in TRACKERS,
         f"tracker.type {cfg['tracker'].get('type')!r} must be \"github\" or \"markdown\" (docs/adr/0008)")
    want(cfg["code_host"].get("type") in CODE_HOSTS,
         f"code_host.type {cfg['code_host'].get('type')!r} must be \"auto\", \"github\" or \"none\" (docs/adr/0016)")
    want(cfg["checks"].get("runner") in RUNNERS,
         f"checks.runner {cfg['checks'].get('runner')!r} must be \"local\" or \"remote\" (docs/adr/0003)")
    want(isinstance(cfg["checks"].get("wait_minutes"), (int, float)) and cfg["checks"]["wait_minutes"] > 0,
         "checks.wait_minutes must be a number of minutes above 0")
    asks = cfg["dashboard"].get("remote_runs")
    want(asks is None or isinstance(asks, str) and asks.strip(), "dashboard.remote_runs must be a command, or null")
    iso = cfg["worktree"].get("isolate")
    names = list(iso) if isinstance(iso, dict) else iso
    want(isinstance(names, list) and all(n in ISOLATE for n in names),
         f"worktree.isolate must list ecosystems from {', '.join(sorted(ISOLATE))}")
    want(not isinstance(iso, dict) or all(isinstance(v, dict) for v in iso.values()),
         "each worktree.isolate entry's options must be an object")
    for name, models in {**cfg["routing"], **cfg["surface_reviewers"]}.items():
        want(isinstance(models, dict) and all(isinstance(m, str) for m in models.values()),
             f"routing and surface_reviewers entries map a reviewer to a model name: {name}")
    for t in cfg["checks"]["round"]["targets"]:
        want(isinstance(t, dict) and t.get("name") and t.get("match") and t.get("command"),
             "each checks.round.targets entry needs name, match (a list of globs) and command")
        want(not isinstance(t, dict) or t.get("kind", "command") in CHECK_KINDS,
             f"a check's kind must be one of {', '.join(sorted(CHECK_KINDS))}")
    want(isinstance(cfg["checks"]["full"].get("rerun"), bool), "checks.full.rerun must be true or false")
    for c in cfg["checks"]["full"]["commands"]:
        want(isinstance(c, dict) and c.get("name") and c.get("command"),
             "each checks.full.commands entry needs name and command")
        want(not isinstance(c, dict) or c.get("kind", "command") in CHECK_KINDS,
             f"a check's kind must be one of {', '.join(sorted(CHECK_KINDS))}")
    w = cfg["workers"]
    want(isinstance(w.get("sources"), list) and w["sources"] and all(s in WORKER_SOURCES for s in w["sources"]),
         f"workers.sources must be a list of names from {', '.join(sorted(WORKER_SOURCES))} (docs/adr/0010)")
    for key in ("lease_minutes", "max_minutes", "max_attempts", "same_failure_limit", "fallback_minutes", "default_slots",
                "pause_minutes"):
        low = 0 if key == "default_slots" else 1
        want(isinstance(w.get(key), int) and not isinstance(w.get(key), bool) and w[key] >= low,
             f"workers.{key} must be a whole number of at least {low}")
    want(isinstance(w.get("split_model"), str) and w["split_model"].strip(), "workers.split_model must be a model name, such as \"opus\"")
    want(isinstance(cfg["research"], dict) and isinstance(cfg["research"].get("enabled"), bool),
         "research must be an object with enabled: true or false")
    r = cfg["retro"]
    want(isinstance(r, dict) and isinstance(r.get("enabled"), bool) and isinstance(r.get("window"), int)
         and not isinstance(r.get("window"), bool) and r["window"] >= 1,
         "retro must be an object with enabled: true or false and window: a whole number of at least 1")
    want(isinstance(cfg["companions"], dict) and isinstance(cfg["companions"].get("enabled"), bool),
         "companions must be an object with enabled: true or false")
    want(isinstance(cfg["hosts"], list) and all(isinstance(h, str) and h for h in cfg["hosts"]),
         "hosts must be a list of host names from the machine-wide hosts file")
    s = cfg["screens"]
    want(isinstance(s, dict) and (s.get("command") is None or isinstance(s["command"], str))
         and (s.get("reference") is None or isinstance(s["reference"], str) or (
             isinstance(s["reference"], dict) and len(s["reference"]) == 1
             and isinstance(next(iter(s["reference"].values())), str) and next(iter(s["reference"])) in ("folder", "command")))
         and isinstance(s.get("sizes"), list) and all(isinstance(n, int) and n > 0 for n in s["sizes"]),
         "screens needs command (text or null), reference (null, a folder as text, or {\"folder\": text} or {\"command\": text}) and sizes (a list of widths)")
    want(isinstance(s, dict) and isinstance(s.get("sizes"), list) and s["sizes"] and len(s["sizes"]) <= 6
         and all(isinstance(n, int) and not isinstance(n, bool) and 100 <= n <= 8000 for n in s["sizes"]),
         "screens.sizes must list one to six widths between 100 and 8000")
    for key in ("queue", "needs_info", "needs_human"):
        want(isinstance(cfg["labels"].get(key), str) and cfg["labels"][key], f"labels.{key} must be a label name")
    ticket = cfg["labels"].get("ticket_ready")
    want(ticket is None or (isinstance(ticket, str) and ticket), "labels.ticket_ready must be a label name or null")
    want(isinstance(cfg["protected_paths"], list), "protected_paths must be a list of globs")
    return bad


def load_config(repo=None, validate=True):
    repo = Path(repo) if repo else repo_root()
    path = state_dir(repo) / "config.json"
    user = {}
    if path.exists():
        try:
            user = json.loads(path.read_text())
        except ValueError as e:
            raise ConfigError(f"{path} is not valid JSON: {e}")
        if not isinstance(user, dict):
            raise ConfigError(f"{path} must hold a JSON object")
    cfg = merge_config(user)
    if validate:
        bad = problems(cfg)
        if bad:
            raise ConfigError(f"{path}: " + "; ".join(bad))
    return cfg


def glob(path, pattern):
    """fnmatch, where `*` also matches `/`. Brackets are read both ways: `[jt]s` is a j or a t, and `trips/[tripId].tsx` is a file of that name,
    as web frameworks have them."""
    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, pattern.replace("[", "[[]"))


def path_matches(path, patterns):
    """`glob`; a pattern ending in `/` matches everything under it, also when it holds a `*`."""
    for p in patterns:
        if p.endswith("/") and (path.startswith(p) or glob(path, p + "*")):
            return True
        if glob(path, p):
            return True
    return False


def from_root(pattern):
    """`./x` and `/x` are `x`."""
    return re.sub(r"^(\./|/)+", "", pattern.strip())


def holdable(pattern):
    """False for a held path that could never match a file, or says something these globs don't have."""
    p = from_root(pattern)
    return p not in ("", ".") and not p.startswith("!") and not re.search(r"[{}\\]|//|(^|/)\.\.(/|$)", p)


def held_patterns(cfg):
    """What `merge.held_paths` holds, for `path_matches`. It errs towards holding, for a pattern that silently holds nothing would let the very
    change it was written for merge unseen: a folder counts with or without its slash, also when git names it as one entry (a submodule, a
    link), and `**/` stands for no folder too. The settings file, where the list is, always counts."""
    out = [".factory/config.json"]
    for p in map(from_root, cfg["merge"]["held_paths"]):
        for q in {p, p.removeprefix("**/").replace("/**/", "/")}:
            out += [q.rstrip("/"), q.rstrip("/") + "/"]
    return out


def origin_url(repo):
    """The URL of the origin remote, or "" when the repository has none."""
    res = run(["git", "remote", "get-url", "origin"], cwd=repo, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def code_host_type(cfg, repo):
    """"github" or "none": where a job's branch becomes a pull request, or is merged locally when there is none.
    `auto` is GitHub when origin is a GitHub URL, else none."""
    kind = cfg["code_host"]["type"]
    if kind == "auto":
        return "github" if "github.com" in origin_url(repo) else "none"
    return kind


def base_ref(cfg, repo):
    """What a job starts from and catches up with: origin's base branch behind a code host, else the local base."""
    return f"origin/{cfg['base_branch']}" if code_host_type(cfg, repo) == "github" else cfg["base_branch"]


def epoch(stamp):
    """Seconds since the epoch of an ISO time such as job.json's `started`, or None when it isn't one."""
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def die(tool, msg, code=1):
    import sys
    print(f"{tool}: {msg}", file=sys.stderr)
    sys.exit(code)
