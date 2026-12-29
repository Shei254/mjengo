"""Runners: where a check command runs, and the content key that stops the same content being tested twice.

  content_key     hash of every tracked and untracked-not-ignored file of a worktree plus the command
  ResultCache     per-project results by content key (green and red; a fresh run is asked for to redo a red one)
  run_local       the command in the worktree, behind the machine-wide test queue for heavy and e2e kinds
  run_remote      the command on a host from the machine-wide hosts file, in a per-run folder, through the scheduler

Nothing here knows a project, a test tool or a host's name. ssh and rsync are always called with argument lists;
the only shell text is the command the project configured, and the remote line that carries it (shlex-quoted).
"""

import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import common
import scheduler

KINDS = {"unit": "heavy", "typecheck": "light", "lint": "light", "e2e": "e2e", "command": "heavy"}
SLOT_KINDS = ("light", "heavy", "e2e")


def slot_kind(kind):
    """light, heavy or e2e: the kind of slot a check of this name needs. A check this plugin has no name for is heavy."""
    return KINDS.get(kind, "heavy")


@dataclass
class Result:
    exit_code: int
    output: str
    seconds: int               # how long the command ran, without its wait
    timed_out: bool = False
    artifacts: str = None      # a folder with what the command saved in $MJENGO_ARTIFACTS, or None
    cached: bool = False       # the result of an earlier run of the same content
    infra: bool = False        # the run never reached the command's own verdict (queue gave up, host down): not kept
    host: str = None           # the remote host that ran it
    key: str = None            # the content key
    waited: int = 0            # seconds it waited for its turn in the test queue before it ran


# ---- content keys ---------------------------------------------------------------------------------------


def _git(cwd, *args):
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    if res.returncode != 0:
        raise common.Refused(f"git {' '.join(args)} failed in {cwd}: {res.stderr.decode(errors='replace').strip()}")
    return res.stdout.decode(errors="surrogateescape")


def worktree_files(cwd):
    """The files a run sees: tracked ones that still exist plus untracked ones git doesn't ignore, sorted."""
    both = set(filter(None, _git(cwd, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")))
    gone = set(filter(None, _git(cwd, "ls-files", "-z", "--deleted").split("\0")))
    out = []
    for rel in sorted(both - gone):
        p = Path(cwd) / rel
        if p.is_symlink() or p.is_file():  # a submodule's folder is neither: its commit is not part of the key
            out.append(rel)
    return out


def content_key(cwd, command):
    """sha256 over the command and each file's path, executable bit and bytes (a link: its target)."""
    h = hashlib.sha256()
    h.update(b"command\0" + command.encode() + b"\0")
    for rel in worktree_files(cwd):
        p = Path(cwd) / rel
        h.update(rel.encode(errors="surrogateescape") + b"\0")
        if p.is_symlink():
            h.update(b"l" + os.readlink(p).encode(errors="surrogateescape"))
        else:
            h.update(b"x" if os.access(p, os.X_OK) else b"f")
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()


VOLATILE = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".factory", ".git", ".DS_Store"}


def environment_signature(cwd, depth=3, limit=20000):
    """A hash of the state of the ignored files a check can depend on (installed dependencies, generated code, build
    output, a local env file): paths, sizes and modification times down to a few levels, without caches that every run
    rewrites. A red result is only reused while this is unchanged, so fixing the environment (an install, a generator)
    gives the check a fresh run without any change to the tracked files."""
    res = subprocess.run(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], cwd=cwd,
                         capture_output=True)
    h = hashlib.sha256()
    seen = 0

    def visit(path, rel, level):
        nonlocal seen
        if seen >= limit or VOLATILE.intersection(Path(rel).parts) or rel.endswith(".pyc"):
            return
        try:
            st = os.lstat(path)
        except OSError:
            return
        seen += 1
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\0".encode(errors="surrogateescape"))
        if os.path.isdir(path) and not os.path.islink(path) and level < depth:
            for name in sorted(os.listdir(path)):
                visit(os.path.join(path, name), f"{rel}/{name}", level + 1)

    for rel in sorted(filter(None, res.stdout.decode(errors="surrogateescape").split("\0"))):
        visit(os.path.join(cwd, rel.rstrip("/")), rel.rstrip("/"), 0)
    return h.hexdigest()


class ResultCache:
    """Results by content key in one project's folder: <key>.json (what ran) and <key>.log (its output).

    A green result is kept so the same content is never tested twice. A red one is kept too, until a fresh run
    is asked for (MJENGO_FRESH=1, or --fresh on the scripts), because the same content will fail the same way, and only
    while the ignored files it can depend on are as they were (environment_signature). A run that never reached the command's verdict
    (the queue gave up, a host was down, a timeout) is never kept.
    """

    def __init__(self, folder):
        self.folder = Path(folder)

    def get(self, key, cwd=None):
        meta = self.folder / f"{key}.json"
        if not meta.exists():
            return None
        try:
            data = json.loads(meta.read_text())
            out = (self.folder / f"{key}.log").read_text(errors="replace")
        except (OSError, ValueError):
            return None
        if data["exit_code"] != 0 and cwd is not None and data.get("env") != environment_signature(cwd):
            return None  # the environment changed since this red run: it may pass now
        art = data.get("artifacts")
        return Result(data["exit_code"], out, data.get("seconds", 0), artifacts=art if art and Path(art).is_dir() else None,
                      cached=True, host=data.get("host"), key=key, waited=data.get("waited", 0))

    def put(self, key, res, command, kind, cwd=None):
        if res.infra or res.timed_out:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{key}.log").write_text(res.output)
        tmp = self.folder / f"{key}.json.tmp{os.getpid()}"
        tmp.write_text(json.dumps({"exit_code": res.exit_code, "seconds": res.seconds, "waited": res.waited, "host": res.host,
                                   "artifacts": res.artifacts, "command": command, "kind": kind,
                                   "env": environment_signature(cwd) if cwd is not None and res.exit_code != 0 else None,
                                   "at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
        os.replace(tmp, self.folder / f"{key}.json")


# ---- running a command ------------------------------------------------------------------------------------


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _stream(proc, timeout_s, log_path, started=None, grace_s=0):
    """Read a process's merged output line by line (into log_path as it comes) until it ends or the time is up.
    The time counts from the process start, or when started is a file path, from the moment that file appears (the
    command itself began; waiting in a queue before it is not counted) with grace_s allowed for that wait.
    Returns (output, timed_out)."""
    timed_out = []
    done = threading.Event()
    begun = time.monotonic()

    def watch():
        while not done.wait(0.2):
            now = time.monotonic()
            if started is None:
                over = now - begun > timeout_s
            elif os.path.exists(started):
                over = time.time() - os.path.getmtime(started) > timeout_s
            else:
                over = now - begun > timeout_s + grace_s
            if over:
                timed_out.append(True)
                _kill_group(proc)
                return

    timer = threading.Thread(target=watch, daemon=True)
    timer.start()
    lines = []
    log = open(log_path, "a") if log_path else None
    try:
        for line in proc.stdout:
            lines.append(line)
            if log:
                log.write(line)
                log.flush()
        proc.wait()
    finally:
        done.set()
        if log:
            log.close()
    return "".join(lines), bool(timed_out)


def test_queue_path():
    """The machine-wide queue script: $MJENGO_TEST_QUEUE, else the one already in ~/.local/bin, else the plugin's."""
    for cand in (os.environ.get("MJENGO_TEST_QUEUE"), str(Path.home() / ".local" / "bin" / "test-queue")):
        if cand and os.access(cand, os.X_OK):
            return cand
    return str(common.plugin_bin() / "test-queue")


def run_local(command, cwd, timeout_s, env=None, kind="command", log_path=None, artifacts_dir=None, wait_s=1800, name=""):
    """The command with bash in cwd. Heavy and e2e checks take their turn in the machine-wide queue first (the wait is
    not counted in the time limit; after wait_s, or $TEST_QUEUE_WAIT where that is set, the queue gives up with exit 75);
    light ones run at once. A run started from inside another queued run (MJENGO_QUEUED is set) does not queue again.
    name is what the queue's own list and log call it: they cut a long command before the part that tells it from others."""
    start, waited = time.time(), 0
    full_env = {"TEST_QUEUE_WAIT": str(max(1, int(wait_s))), **os.environ, **(env or {})}
    if artifacts_dir:
        Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
        full_env["MJENGO_ARTIFACTS"] = str(artifacts_dir)
    queued = slot_kind(kind) != "light" and not os.environ.get("MJENGO_QUEUED")
    full_env["MJENGO_QUEUED"] = "1"
    marker = None
    if queued:  # the command touches this file when it starts, so the time limit doesn't count the wait for the queue
        marker = os.path.join(tempfile.mkdtemp(prefix="mjengo-run-"), "started")
        called = shlex.quote(" ".join(re.sub(r"[^\w.,:()/&+-]", " ", name).split())[:60]) + " " if name.strip() else ""
        argv = [test_queue_path(), f": {called}> {shlex.quote(marker)}; {command}"]
    else:
        argv = ["bash", "-c", command]
    proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=full_env,
                            start_new_session=True)
    try:
        output, timed_out = _stream(proc, timeout_s, log_path, started=marker,
                                    grace_s=float(full_env["TEST_QUEUE_WAIT"]) + 60)
    finally:
        if marker:
            waited = (os.path.getmtime(marker) if os.path.exists(marker) else time.time()) - start
            shutil.rmtree(os.path.dirname(marker), ignore_errors=True)
    code = proc.returncode
    infra = False
    if timed_out:
        code, output = 124, output + f"\n[timed out after {round(timeout_s / 60, 2):g} min]\n"
    elif queued and code == 75:
        infra = True  # the queue gave up waiting: the command never ran
    waited = max(0, waited)
    return Result(code, output, max(0, int(time.time() - start - waited)), timed_out, infra=infra, waited=int(waited))


# ---- remote hosts -----------------------------------------------------------------------------------------

SLOT_WAIT_S = 600  # how long a run waits on the host for an earlier run of its slot to be gone
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def hosts_file():
    if os.environ.get("MJENGO_HOSTS"):
        return Path(os.environ["MJENGO_HOSTS"])
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "mjengo" / "hosts.json"


def parse_host(entry):
    """One validated host: name, ssh target, identity (or None), workdir, slots per kind. Raises ConfigError."""
    if not isinstance(entry, dict):
        raise common.ConfigError("each host in hosts.json is an object")
    name, target, workdir = entry.get("name"), entry.get("ssh"), entry.get("workdir")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise common.ConfigError(f"a host needs a name of letters, digits, . _ - (got {name!r})")
    if not isinstance(target, str) or not target or target.startswith("-") or re.search(r"\s", target):
        raise common.ConfigError(f"host {name}: ssh must be a user@host or an ssh config name, without spaces or a leading -")
    if not isinstance(workdir, str) or not workdir.startswith("/") or ".." in Path(workdir).parts:
        raise common.ConfigError(f"host {name}: workdir must be an absolute path on the host")
    identity = entry.get("identity")
    if identity is not None and (not isinstance(identity, str) or not identity):
        raise common.ConfigError(f"host {name}: identity must be a file path")
    slots = {k: 1 for k in SLOT_KINDS}
    for k, v in (entry.get("slots") or {}).items():
        if k not in SLOT_KINDS or not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise common.ConfigError(f"host {name}: slots are whole numbers for light, heavy and e2e")
        slots[k] = v
    return {"name": name, "ssh": target, "identity": identity, "workdir": workdir.rstrip("/") or "/", "slots": slots}


def load_hosts(names=None, path=None):
    """The hosts of the machine-wide file, in file order; with names, only those (an unknown name is an error)."""
    path = Path(path) if path else hosts_file()
    if not path.exists():
        raise common.ConfigError(f"no hosts file at {path}: add a host with factory-init host-add (docs/config.md)")
    try:
        data = json.loads(path.read_text())
    except ValueError as e:
        raise common.ConfigError(f"{path} is not valid JSON: {e}")
    entries = data.get("hosts") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise common.ConfigError(f"{path} must hold a list of hosts, or an object with a \"hosts\" list")
    hosts = [parse_host(e) for e in entries]
    if len({h["name"] for h in hosts}) != len(hosts):
        raise common.ConfigError(f"{path}: two hosts share a name")
    if names:
        missing = [n for n in names if n not in {h["name"] for h in hosts}]
        if missing:
            raise common.ConfigError(f"hosts {', '.join(missing)} (from .factory/config.json) are not in {path}")
        hosts = [h for h in hosts if h["name"] in names]
    return hosts


def write_hosts(entry, path=None):
    """Add (or replace by name) one host in the hosts file, which is created if missing."""
    path = Path(path) if path else hosts_file()
    host = parse_host(entry)
    current = []
    if path.exists():
        data = json.loads(path.read_text())
        current = data.get("hosts") if isinstance(data, dict) else data
    current = [h for h in current if h.get("name") != host["name"]]
    current.append({k: v for k, v in {"name": host["name"], "ssh": host["ssh"], "identity": host["identity"],
                                      "workdir": host["workdir"], "slots": host["slots"]}.items() if v is not None})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps({"hosts": current}, indent=2) + "\n")
    os.replace(tmp, path)
    return path


def ssh_options(host):
    opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30"]
    if host["identity"]:
        opts += ["-i", host["identity"], "-o", "IdentitiesOnly=yes"]
    return opts


def ssh_argv(host, remote_command):
    """An argument list for ssh: the target comes after -- so nothing in it can be read as an option. No terminal is
    asked for (a test tool must not see a tty: Vitest would watch, output would be coloured)."""
    return ["ssh", *ssh_options(host), "--", host["ssh"], remote_command]


def rsync_rsh(host):
    return shlex.join(["ssh", *ssh_options(host)])


def probe(host, rundir, timeout=30):
    """Make the run's folder on the host: proof that it is reachable, writable and ours. Returns (ok, why not)."""
    try:
        runs = rundir.rsplit("/", 1)[0]
        run_id = rundir.rsplit("/", 1)[1]
        # make the run's folder and a stamp for it, and sweep folders whose stamp is older than 12 h (a run that was
        # killed before it could clean up; no run lasts that long)
        line = (f"mkdir -p -- {shlex.quote(rundir)} && : > {shlex.quote(runs + '/.stamp-' + run_id)} && "
                f"find {shlex.quote(runs)} -maxdepth 1 -name '.stamp-*' -mmin +720 -print | while read -r s; do "
                f"rm -rf -- {shlex.quote(runs)}/\"${{s##*/.stamp-}}\" \"$s\"; done; true")
        res = subprocess.run(ssh_argv(host, line), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"no answer in {timeout} s"
    except OSError as e:
        return False, str(e)
    if res.returncode != 0:
        lines = (res.stderr or res.stdout).strip().splitlines()
        return False, lines[-1] if lines else f"ssh exit {res.returncode}"
    return True, ""


def send_files(host, cwd, rundir):
    """rsync the worktree's files as they are (tracked and untracked-not-ignored, no .git) into the run's folder."""
    names = "\0".join(worktree_files(cwd)).encode(errors="surrogateescape")
    res = subprocess.run(["rsync", "-lpt", "--from0", "--files-from=-", "-e", rsync_rsh(host), "--", f"{cwd}/",
                          f"{host['ssh']}:{rundir}/"], input=names, capture_output=True)
    return res.returncode == 0, res.stderr.decode(errors="replace").strip()


def fetch_artifacts(host, rundir, dest):
    Path(dest).mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["rsync", "-rlpt", "-e", rsync_rsh(host), "--", f"{host['ssh']}:{rundir}/.artifacts/", f"{dest}/"],
                         capture_output=True, text=True)
    return res.returncode == 0


def remove_rundir(host, rundir):
    if "/runs/" not in rundir:  # never remove anything but a run's own folder
        return
    runs, run_id = rundir.rsplit("/", 1)
    subprocess.run(ssh_argv(host, f"rm -rf -- {shlex.quote(rundir)} {shlex.quote(runs + '/.stamp-' + run_id)}"),
                   capture_output=True, timeout=60)


# The remote side of a run, as a small script: the command starts in a session of its own with no stdin, and a watcher
# reads the ssh connection's stdin; when that ends (this process died, the network went) the whole session is killed
# (timeout puts its command in a group of its own, so a group kill alone would miss it; pkill -s needs procps).
# $@ is the command line to run. The watcher's output goes nowhere so that ssh can end when the command does.
REMOTE_WRAPPER = r"""
exec 3<&0
setsid "$@" </dev/null &
pid=$!
( cat <&3 >/dev/null
  pkill -TERM -s "$pid"; kill -TERM -- "-$pid"; sleep 5; pkill -KILL -s "$pid"; kill -KILL -- "-$pid" ) >/dev/null 2>&1 &
watcher=$!
wait "$pid"
code=$?
kill "$watcher" 2>/dev/null
exit "$code"
"""

CONN_LOST = re.compile(r"^(ssh: |Connection (closed|reset|timed out)|client_loop:|packet_write_wait|Timeout, server)", re.M)


def run_remote(command, cwd, timeout_s, env=None, kind="command", hosts=None, log_path=None, artifacts_dir=None,
               wait_s=3600, who="", poll=1.0, name=""):
    """Place the run on a host with a free slot of its kind and run it there. Hosts that can't be reached are
    skipped and listed at the top of the output. The slot is held by a lock that the kernel drops when this
    process ends, so a run that dies frees it."""
    start = time.monotonic()
    notes = []
    sk = slot_kind(kind)
    dead = scheduler.unreachable()
    skipped = {h["name"] for h in hosts if h["name"] in dead}
    notes += [f"[mjengo] host {n} skipped: {dead[n]} (recently unreachable)" for n in sorted(skipped)]
    project = re.sub(r"[^A-Za-z0-9._-]", "_", Path(common.repo_root(cwd)).name)[:40]
    about = {"project": Path(common.repo_root(cwd)).name, "what": name, "command": command[:200], "cwd": str(cwd)}
    run_id = f"{project}-{os.getpid()}-{secrets.token_hex(4)}"

    def finish(code, output, **kw):
        return Result(code, "\n".join(notes) + ("\n" if notes else "") + output, int(time.monotonic() - start), **kw)

    deadline = time.monotonic() + wait_s
    while True:
        candidates = [h for h in hosts if h["name"] not in skipped and h["slots"].get(sk, 0) > 0]
        if not candidates:
            return finish(69, f"[mjengo] no host can run a {sk} check: every host is unreachable, skipped or has no {sk} slot\n",
                          infra=True)
        lease = scheduler.acquire(sk, candidates, deadline - time.monotonic(), who=who, poll=poll, about=about)
        if lease is None:
            return finish(75, f"[mjengo] no {sk} slot became free within {round(wait_s / 60)} min\n", infra=True)
        host, began = lease.host, time.time()
        rundir = f"{host['workdir']}/runs/{run_id}"
        try:
            ok, why = probe(host, rundir)
            if not ok:
                scheduler.mark_unreachable(host["name"], why)
                skipped.add(host["name"])
                notes.append(f"[mjengo] host {host['name']} unreachable: {why}")
                continue  # the finally below frees the slot; try another host
            try:
                sent, why = send_files(host, cwd, rundir)
                if not sent:
                    return finish(70, f"[mjengo] sending the files to {host['name']} failed: {why}\n", infra=True, host=host["name"])
                res = _run_on(host, rundir, command, timeout_s, env, log_path, artifacts_dir, notes, start, lease)
                if not res.infra:
                    scheduler.ended(lease, about, began, res.exit_code)
                return res
            finally:
                try:
                    remove_rundir(host, rundir)
                except (OSError, subprocess.SubprocessError):
                    pass
        finally:
            lease.release()


def _run_on(host, rundir, command, timeout_s, env, log_path, artifacts_dir, notes, start, lease):
    """Run the command on the host so that it can't outlive this process or overlap the next run of its slot:
    a wrapper that kills the command's session when the ssh connection's stdin ends (this process killed, the
    network gone), with no terminal given to the command; and a lock on the host for the slot (flock around the
    command), so the slot is free there only when the command is gone."""
    pairs = {"CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0", **(env or {}), "MJENGO_ARTIFACTS": f"{rundir}/.artifacts"}
    bad = [k for k in pairs if not VAR_RE.match(k)]
    if bad:
        raise common.ConfigError(f"not an environment variable name: {bad[0]!r}")
    slots = f"{host['workdir']}/slots"
    slot_lock = f"{slots}/{lease.kind}.{lease.index}"
    inner = (f"flock -w {SLOT_WAIT_S} -E 97 {shlex.quote(slot_lock)} env "
             + " ".join(f"{k}={shlex.quote(str(v))}" for k, v in pairs.items())
             + f" timeout --kill-after=30 {int(timeout_s)} bash -c {shlex.quote(command)}")
    line = (f"mkdir -p {shlex.quote(slots)} && cd {shlex.quote(rundir)} && mkdir -p .artifacts && "
            f"bash -c {shlex.quote(REMOTE_WRAPPER)} wrapper {inner}")
    # stdin stays an open pipe nobody writes to: it closes when this process dies, and the wrapper on the host sees it
    proc = subprocess.Popen(ssh_argv(host, line), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)
    # the remote timeout ends the command first; the local one only catches a hung connection
    output, local_timeout = _stream(proc, timeout_s + 90, log_path)
    code = proc.returncode
    infra = False
    timed_out = code == 124 or local_timeout
    if timed_out:
        code, output = 124, output + f"\n[timed out after {round(timeout_s / 60, 2):g} min]\n"
    elif code == 97 and not output.strip():
        infra = True
        output = f"[mjengo] the slot on {host['name']} is still held there by an earlier run; not counted\n"
    elif code == 255 and CONN_LOST.search(output[-400:]):
        infra = True
        output += f"\n[mjengo] the connection to {host['name']} was lost; the run is not counted\n"
    artifacts = None
    if artifacts_dir and not infra and fetch_artifacts(host, rundir, artifacts_dir):
        artifacts = str(artifacts_dir)
    head = "\n".join(notes) + ("\n" if notes else "") + f"[mjengo] ran on {host['name']}\n"
    return Result(code, head + output, int(time.monotonic() - start), timed_out, artifacts=artifacts, infra=infra,
                  host=host["name"])
