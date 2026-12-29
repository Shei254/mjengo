"""The machine-wide scheduler for remote hosts: one place that hands out host slots to every project's factory.

State lives in ~/.local/state/mjengo/ ($MJENGO_STATE overrides):
  scheduler.lock          taken for a moment while a run is being placed, so two projects never pick the same slot
  slots/<host>.<kind>.<n> one file per slot; whoever holds an flock on it owns the slot. The kernel drops the
                          lock when the process ends, however it ends, so a dead run frees its slot by itself
  waiting/<id>            one file per run that waits for a slot, held by an flock in the same way
  runs.jsonl              one line per run that ended, for what is usual (lib/remoteruns.py)
  unreachable.json        hosts that failed their last check, skipped for a minute

Nothing is stored that a crash could leave stale: a free slot is one nobody holds the lock of.
"""

import fcntl
import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

UNREACHABLE_SECONDS = 60


def state_dir():
    base = os.environ.get("MJENGO_STATE")
    if base:
        return Path(base)
    root = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(root) / "mjengo"


class Lease:
    def __init__(self, host, kind, index, fd):
        self.host, self.kind, self.index, self._fd = host, kind, index, fd

    def release(self):
        if self._fd is not None:
            try:
                os.ftruncate(self._fd, 0)
            except OSError:
                pass
            os.close(self._fd)  # closing drops the flock
            self._fd = None


def _slot_files(host, kind):
    return [state_dir() / "slots" / f"{host['name']}.{kind}.{i}" for i in range(host["slots"].get(kind, 0))]


def _held(path):
    """True when someone holds the slot's lock. Takes and drops it at once when nobody does."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def _note(who, about):
    """What a slot's or a waiting run's file says: a line for people, then the facts for the dashboard."""
    return f"{who or 'a run'}, pid {os.getpid()}, since {time.strftime('%H:%M')}\n{json.dumps({**(about or {}), 'since': time.time()})}\n".encode()


class _Waiting:
    """This run's file in waiting/, from when it first finds no free slot. Made while scheduler.lock is held, so nobody sees it without its lock."""

    def __init__(self, kind, hosts, who, about):
        self.note, self.path, self._fd = _note(who, {**(about or {}), "kind": kind, "hosts": [h["name"] for h in hosts]}), None, None

    def show(self):
        if self._fd is None:
            folder = state_dir() / "waiting"
            folder.mkdir(parents=True, exist_ok=True)
            self.path = folder / f"{os.getpid()}-{secrets.token_hex(4)}"
            self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
            os.write(self._fd, self.note)

    def end(self):
        if self._fd is not None:
            self.path.unlink(missing_ok=True)
            os.close(self._fd)
            self._fd = None


def acquire(kind, hosts, wait_s, who="", poll=1.0, about=None):
    """A Lease on a free slot of this kind on the least busy of the hosts, waiting up to wait_s; None on timeout. `about` is what runs() tells of it:
    {"project", "what", "command", "cwd"}."""
    (state_dir() / "slots").mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(wait_s, 0)
    sched = os.open(state_dir() / "scheduler.lock", os.O_RDWR | os.O_CREAT, 0o600)
    waiting = _Waiting(kind, hosts, who, about)
    try:
        while True:
            fcntl.flock(sched, fcntl.LOCK_EX)
            try:
                order = sorted(hosts, key=lambda h: sum(_held(p) for p in _slot_files(h, kind)))
                for host in order:
                    for index, path in enumerate(_slot_files(host, kind)):
                        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            os.close(fd)
                            continue
                        os.ftruncate(fd, 0)
                        os.write(fd, _note(who, about))
                        return Lease(host, kind, index, fd)
                waiting.show()
            finally:
                fcntl.flock(sched, fcntl.LOCK_UN)
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(poll, max(deadline - time.monotonic(), 0.01)))
    finally:
        waiting.end()
        os.close(sched)


@contextmanager
def _placing():
    """While nobody is being placed: to try a slot's lock takes it for a moment, and a run placed then would pass a free slot by."""
    sched = os.open(state_dir() / "scheduler.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(sched, fcntl.LOCK_EX)
        yield
    finally:
        os.close(sched)


def runs():
    """What runs on the hosts and what waits for them, of every project on this machine: [{"hosts": [names], "kind", "running", "who", "since", and
    acquire's `about`}], the longest first. A run of an older mjengo says only who."""
    root, out = state_dir(), []
    if not (root / "slots").is_dir():
        return []
    with _placing():
        for path in [*(root / "slots").iterdir(), *((root / "waiting").iterdir() if (root / "waiting").is_dir() else ())]:
            running = path.parent.name == "slots"
            if not _held(path):
                if not running:
                    path.unlink(missing_ok=True)  # its run was killed
                continue
            try:
                (line, _, facts), at = path.read_text(errors="replace").partition("\n"), path.stat().st_mtime
            except OSError:
                continue  # its wait ended just now
            try:
                about = json.loads(facts)
            except ValueError:
                about = {}
            row = {"who": line.rsplit(", pid ", 1)[0], "since": at, **about, "running": running}
            if running:
                host, row["kind"], _ = path.name.rsplit(".", 2)
                row["hosts"] = [host]
            out.append(row)
    return sorted(out, key=lambda r: r["since"])


def ended(lease, about, started, exit_code):
    """Remember how long a run took. It is only for the dashboard: a run doesn't fail because it can't be written."""
    line = {"host": lease.host["name"], "kind": lease.kind, **about, "started": started, "seconds": int(time.time() - started), "exit": exit_code}
    try:
        fd = os.open(state_dir() / "runs.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps(line) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


def status(hosts):
    """[{host, kind, slot, holder}] for every slot of the hosts; holder is None when the slot is free."""
    out = []
    for h in hosts:
        for kind in ("light", "heavy", "e2e"):
            for i, path in enumerate(_slot_files(h, kind)):
                holder = None
                if path.exists() and _held(path):
                    holder = path.read_text().partition("\n")[0].strip() or "a run"
                out.append({"host": h["name"], "kind": kind, "slot": i, "holder": holder})
    return out


def unreachable():
    """{host name: reason} for hosts that failed a check in the last minute."""
    path = state_dir() / "unreachable.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {n: v["reason"] for n, v in data.items() if v.get("until", 0) > now}


def mark_unreachable(name, reason):
    state_dir().mkdir(parents=True, exist_ok=True)
    path = state_dir() / "unreachable.json"
    lock = os.open(state_dir() / "scheduler.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        now = time.time()
        data = {n: v for n, v in data.items() if v.get("until", 0) > now}
        data[name] = {"until": now + UNREACHABLE_SECONDS, "reason": reason}
        tmp = path.with_name(f"unreachable.json.tmp{os.getpid()}")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)
    finally:
        os.close(lock)
