"""The machine-wide scheduler for remote hosts: one place that hands out host slots to every project's factory.

State lives in ~/.local/state/mjengo/ ($MJENGO_STATE overrides):
  scheduler.lock          taken for a moment while a run is being placed, so two projects never pick the same slot
  slots/<host>.<kind>.<n> one file per slot; whoever holds an flock on it owns the slot. The kernel drops the
                          lock when the process ends, however it ends, so a dead run frees its slot by itself
  unreachable.json        hosts that failed their last check, skipped for a minute

Nothing is stored that a crash could leave stale: a free slot is one nobody holds the lock of.
"""

import fcntl
import json
import os
import time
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


def acquire(kind, hosts, wait_s, who="", poll=1.0):
    """A Lease on a free slot of this kind on the least busy of the hosts, waiting up to wait_s; None on timeout."""
    (state_dir() / "slots").mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(wait_s, 0)
    sched = os.open(state_dir() / "scheduler.lock", os.O_RDWR | os.O_CREAT, 0o600)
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
                        os.write(fd, f"{who or 'a run'}, pid {os.getpid()}, since {time.strftime('%H:%M')}".encode())
                        return Lease(host, kind, index, fd)
            finally:
                fcntl.flock(sched, fcntl.LOCK_UN)
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(poll, max(deadline - time.monotonic(), 0.01)))
    finally:
        os.close(sched)


def status(hosts):
    """[{host, kind, slot, holder}] for every slot of the hosts; holder is None when the slot is free."""
    out = []
    for h in hosts:
        for kind in ("light", "heavy", "e2e"):
            for i, path in enumerate(_slot_files(h, kind)):
                holder = None
                if path.exists() and _held(path):
                    holder = path.read_text().strip() or "a run"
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
