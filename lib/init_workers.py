"""`/factory init`'s Workers round: which opencode models there are, what happens to the code they are sent, and the four files a
yes writes (docs/workers.md). Nothing here starts a worker or spends a token.
"""

import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess

import common
from common import Refused

# What opencode's own pages say happens to a request, read on DATA_CHECKED. Terms change, so the skill shows the pages too, and a
# model that isn't here is "unknown", never safe.
DATA_CHECKED = "2026-12-26"
DATA_PAGES = ["https://opencode.ai/docs/zen/", "https://opencode.ai/docs/go/"]
NOT_KEPT, KEPT, UNKNOWN, MAY_TRAIN = "not kept", "kept", "unknown", "may train"
_FREE_ZERO = (NOT_KEPT, "not kept and not used for training; free for a limited time")
_NVIDIA = (MAY_TRAIN, "trial use: logged to improve the provider's products; opencode says to send nothing personal or confidential")
_GO_ZERO = (NOT_KEPT, "kept 0 days")
_DEEPSEEK = (NOT_KEPT, "kept 0 days, under an agreement opencode renews every month; needs the Global region in opencode's privacy "
                       "settings, so it may run outside the EU and the US")
_MUSE = (KEPT, "kept 30 days, not used for training")
_30_DAYS = (KEPT, "kept 30 days")
DATA = {
    "opencode/deepseek-v4.1-flash-free": _FREE_ZERO,
    "opencode/hy4-flash-free": _FREE_ZERO,
    "opencode/muse-ember-1.1": _MUSE,
    "opencode/muse-ember-1.1-free": _MUSE,
    "opencode/big-pickle": (MAY_TRAIN, "may be used to improve the model"),
    "opencode/iceman-free": (MAY_TRAIN, "kept and used to improve the model"),
    "opencode/tidepool-alpha-free": (MAY_TRAIN, "kept and used to improve the model"),
    "opencode/flint-v1.1-free": (MAY_TRAIN, "kept 30 days; may be used to improve the model"),
    "opencode/nemotron-3.5-lightning-free": _NVIDIA,
    "opencode/nemotron-3.5-super-vl-free": _NVIDIA,
    "opencode-go/deepseek-v4.1-flash": _DEEPSEEK,
    "opencode-go/deepseek-v4-pro": _DEEPSEEK,
    **{f"opencode-go/{m}": _GO_ZERO for m in (
        "glm-5.3", "glm-5.3-flash", "glm-5.4", "hy4", "hy4-flash", "kimi-k3", "kimi-k3.1-pro", "kimi-k3.2-flash", "mimo-v2.6-flash",
        "mimo-v2.6-pro", "minimax-m3", "minimax-m3.1-flash", "minimax-m4", "qwen3.7-plus", "qwen3.8-flash", "qwen3.8-max",
        "qwen4-max", "step-5")},
    "opencode-go/longcat-2.5": (NOT_KEPT, "kept 0 days; hosted in China"),
    "opencode-go/muse-ember-1.1": _MUSE,
    "opencode-go/subq-savant-1.4": _MUSE,
    "opencode-go/subq-savant-1.5": _MUSE,
    "opencode-go/claude-haiku-5-5": _30_DAYS,
    "opencode-go/gpt-5.6-luna": _30_DAYS,
    "opencode-go/gpt-6-luna": _30_DAYS,
    "opencode-go/grok-4.7": _30_DAYS,
    "opencode-go/gemini-4-argon": (KEPT, "kept up to 55 days"),
    "opencode-go/beam-contributor": (MAY_TRAIN, "free in exchange for training on what you send; kept 30 days"),
    "opencode-go/iceman-contributor-free": (MAY_TRAIN, "free in exchange for improving the model with what you send"),
}
ORDER = [NOT_KEPT, KEPT, UNKNOWN, MAY_TRAIN]

SECRET_NAMES = ["*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*secret*", "*credential*", "*service-account*",
                "*service_account*", "*serviceaccount*", "*firebase-adminsdk*", "*fcm*", "id_rsa*", "id_ed25519*", ".npmrc", ".netrc"]
FILES = ("ranking.json", "opencode.json", "start.sh")
FOLDER = ".factory/workers/"


def data_note(model):
    """(kind, note) for a model: what happens to the code it is sent, as far as opencode's pages said on DATA_CHECKED."""
    return DATA.get(model) or (UNKNOWN, "not in mjengo's notes: read the provider's terms first")


def list_models(timeout=60):
    """([model], None), or ([], why not). `--standalone`, or opencode leaves a server running in the background."""
    if not shutil.which("opencode"):
        return [], "opencode is not installed (https://opencode.ai)"
    proc = subprocess.Popen(["opencode", "models", "--standalone"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return [], f"`opencode models` gave no answer in {timeout} seconds"
    if proc.returncode != 0:
        return [], f"`opencode models --standalone` failed (opencode 2 is needed): {(err or out).strip()[-300:]}"
    models = [l.strip() for l in out.splitlines() if re.fullmatch(r"[\w.@:+-]+(/[\w.@:+-]+)+", l.strip())]
    return models, None if models else "opencode lists no models: sign in to a provider with `opencode auth login`"


def secret_candidates(repo):
    """Names of git-ignored files and folders that look like secrets. Only names are read. `.env` files are blocked anyway."""
    out = common.run(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], cwd=repo,
                     check=False).stdout
    names = [n for n in out.split("\0") if n and not n.startswith(".factory/")]
    return sorted(n for n in names if any(fnmatch.fnmatch(n.rstrip("/").rsplit("/", 1)[-1].lower(), p) for p in SECRET_NAMES))[:20]


def unfinished_jobs(repo):
    """Jobs that would switch from builder to foreman halfway if the queue were turned on now."""
    out = []
    for path in sorted(common.jobs_dir(repo).glob("*/job.json")):
        try:
            stage = json.loads(path.read_text()).get("stage")
        except (OSError, ValueError):
            continue
        if stage not in ("merged", "rejected"):
            out.append(f"{path.parent.name} ({stage})")
    return out


def survey(repo):
    """Everything the question needs, as a dict; it changes nothing."""
    models, error = list_models()
    version = None
    if shutil.which("opencode"):
        version = common.run(["opencode", "--version"], check=False).stdout.strip() or None
    rows = [dict(zip(("model", "data", "note"), (m, *data_note(m)))) for m in models]
    return {"opencode": shutil.which("opencode"), "version": version, "error": error,
            "models": sorted(rows, key=lambda r: (ORDER.index(r["data"]), not r["model"].endswith("-free"))),
            "data_checked": DATA_CHECKED, "data_pages": DATA_PAGES,
            "secrets": secret_candidates(repo), "unfinished_jobs": unfinished_jobs(repo),
            "written": [n for n in FILES if (common.state_dir(repo) / "workers" / n).exists()]}


def chosen_models(answer, listed):
    """[{"model", "slots"}] checked against what opencode lists."""
    if not isinstance(answer, list) or not answer or not all(isinstance(m, dict) for m in answer):
        raise Refused("workers need at least one model: {\"models\": [{\"model\": \"provider/name\", \"slots\": 1}]}")
    out = []
    for m in answer:
        name = m.get("model")
        if name not in listed:
            raise Refused(f"opencode does not list the model {name!r}")
        if name in [o["model"] for o in out]:
            raise Refused(f"{name} is there twice")
        slots = m.get("slots", 1 if name.endswith("-free") else 3)
        if not isinstance(slots, int) or isinstance(slots, bool) or not 1 <= slots <= 64:
            raise Refused(f"slots of {name} must be a whole number from 1 to 64")
        out.append({"model": name, "slots": slots})
    return out


def secret_rules(secrets):
    """(rules for reading, rules for the shell) that keep a worker from these files and folders, by name, wherever they are."""
    if not isinstance(secrets, list):
        raise Refused("secrets must be a list of file names")
    read, shell = {}, {}
    for s in secrets:
        base = (s.rstrip("/").rsplit("/", 1)[-1] if isinstance(s, str) else "") + ("/*" if str(s).endswith("/") else "")
        if not re.fullmatch(r"[\w.@+ *-]+(/\*)?", base) or "\n" in base or len(re.sub(r"[*/]", "", base)) < 3:
            raise Refused(f"{s!r} can't be used as the name of a secret file: give a file name such as service-key.json")
        read[f"*{base}"] = "deny"
        shell[f"*{base}" if base.endswith("*") else f"*{base}*"] = "deny"
    return read, shell


def opencode_config(models, secrets):
    """The example config with this project's models and secrets in it."""
    cfg = json.loads((common.plugin_root() / "examples" / "opencode-agents.json").read_text())
    cfg.pop("_doc", None)
    example = next(iter(cfg["agent"].values()))
    read, shell = secret_rules(secrets)
    cfg["permission"]["read"].update(read)
    cfg["permission"]["bash"].update(shell)
    cfg["agent"] = {agent_name(m["model"]): {**example, "model": m["model"],
                                             "description": f"Factory worker on {m['model']}: one task from the queue"} for m in models}
    # the session that hands out the work (it never writes code), and opencode's own helper that names sessions
    cfg["model"] = cfg["small_model"] = max(models, key=lambda m: m["slots"])["model"]
    return cfg


def agent_name(model):
    return "w-" + re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


def add(repo, answers, force=False):
    """Turn the queue on in the project's config and write FILES. Everything is checked before the first write."""
    config = common.state_dir(repo) / "config.json"
    if not config.exists():
        raise Refused(f"{config} does not exist yet: write the project's settings first (factory-init write)")
    raw = json.loads(config.read_text())
    listed, error = list_models()
    if error:
        raise Refused(error)
    models = chosen_models(answers.get("models"), listed)
    oc = opencode_config(models, answers.get("secrets") or [])
    if len(oc["agent"]) != len(models):
        raise Refused("two of these models would get the same worker name: choose one of them")
    folder = common.state_dir(repo) / "workers"
    there = [n for n in FILES if (folder / n).exists()]
    if there and not force:
        raise Refused(f"{FOLDER} already has {', '.join(there)}: pass --force to replace them")

    workers = raw.setdefault("workers", {})
    sources = workers.get("sources") or list(common.DEFAULTS["workers"]["sources"])
    workers["sources"] = sources + [s for s in ["opencode"] if s not in sources]
    protected = raw.get("protected_paths", list(common.DEFAULTS["protected_paths"]))
    raw["protected_paths"] = protected + [p for p in [FOLDER] if p not in protected]
    bad = common.problems(common.merge_config(raw))
    if bad:
        raise common.ConfigError("; ".join(bad))

    ranking = {"models": [{"model": m["model"], "harness": "opencode", "agent": agent_name(m["model"]), "max_slots": m["slots"]}
                          for m in models]}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ranking.json").write_text(json.dumps(ranking, indent=2) + "\n")
    (folder / "opencode.json").write_text(json.dumps(oc, indent=2) + "\n")
    script = folder / "start.sh"
    script.write_text((common.plugin_root() / "examples" / "start-workers.sh").read_text())
    script.chmod(0o755)
    config.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")  # last: the queue is on only once its files are there
    start = shlex.join([str(script), str(common.plugin_root())])
    session = re.sub(r"[^A-Za-z0-9_-]+", "-", repo.name).strip("-") + "-workers"
    return {"written": [".factory/config.json"] + [FOLDER + n for n in FILES], "start": start,
            "start_in_tmux": shlex.join(["tmux", "new", "-s", session, start]), "unfinished_jobs": unfinished_jobs(repo)}
