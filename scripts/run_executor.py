"""Run executor: a run ticket's job is a resumable background process, not a Claude run (#113).

Stdlib only (the dispatcher runs on system python). One state file per run ticket in the jobs directory.

- Only a target named in scripts/run_allowlist.json starts, with that entry's committed command and args. The
  issue supplies only the target *name*; nothing else from issue text reaches a command line.
- The command, args and end date are pinned in the state when the job starts; every resume reuses them.
- Gateway unhealthy: the job is stopped and marked paused; it restarts when the check passes. No retry is spent.
- A crash, or a quiet log for STALL_SECONDS while Gateway is healthy, spends a retry. The 2nd spent retry makes
  the ticket stuck.
- The job runs detached, so it is outside the 90-minute Claude limit and holds no build slot. When it exits 0 the
  dispatcher starts a short Claude run to check the output and open the PR.
"""

from typing import Optional
import json
import os
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

MAX_RETRIES = 2  # spent retries before the ticket is stuck
STALL_SECONDS = 2 * 60 * 60  # no output for this long, counted from the launch, while Gateway is healthy = no progress
KILL_GRACE_S = 60  # after SIGTERM, SIGKILL the group
ET = ZoneInfo("America/New_York")


def pin(issue: int, target: str, allowlist: dict, now: float, end_date: Optional[str] = None) -> dict:
    """The state a new job starts with. Raises KeyError for a target not in the allowlist. A target with an
    end_date_flag gets `end_date` (the last closed session, resolved by the caller) appended once, here."""
    entry = allowlist[target]
    argv = list(entry["command"]) + list(entry.get("args", []))
    if entry.get("end_date_flag"):  # the end date is chosen once, here, and never recomputed on resume
        argv += [entry["end_date_flag"], end_date or datetime.fromtimestamp(now, ET).date().isoformat()]
    return {"issue": issue, "target": target, "argv": argv, "status": "new", "retries": 0, "started": now,
            "pid": None, "lstart": None, "log": None, "exit": None, "progress": now}


def load(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def save(path: Path, state: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


def step(state: dict, *, alive: bool, exit_code, log_age, gateway_ok: bool, now: float):
    """Pure decision. -> (new state, action) with action in: start, stop, none.
    exit_code: the finished job's exit status, or None when unknown (killed, lost). log_age: seconds since output."""
    s = dict(state)
    if s["status"] in ("done", "stuck"):
        return s, "none"
    if alive and s["status"] in ("paused", "retry", "stuck"):
        return s, "none"  # told to stop; the slot stays taken until the whole group has exited
    if alive:
        if not gateway_ok:
            s["status"] = "paused"  # the job is stopped; resuming reuses the pinned arguments
            return s, "stop"
        if log_age is not None and log_age > STALL_SECONDS:
            return _spend(s, "stop")
        s["status"] = "running"
        return s, "none"
    if s["status"] == "new":
        return (s, "start") if gateway_ok else (s, "none")
    if s["status"] == "running":  # it was running and is gone
        if exit_code == 0:
            s["status"] = "done"
            return s, "none"
        if not gateway_ok:  # died while Gateway was down: not the job's fault
            s["status"] = "paused"
            return s, "none"
        return _spend(s, "none")
    if s["status"] == "paused":
        return (s, "start") if gateway_ok else (s, "none")
    if s["status"] == "retry":
        return (s, "start") if gateway_ok else (s, "none")
    return s, "none"


def _spend(s: dict, action: str):
    s["retries"] += 1
    s["status"] = "stuck" if s["retries"] >= MAX_RETRIES else "retry"
    return s, action


def started_at(pid: int):
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return out or None


def is_alive(state: dict) -> bool:
    """The wrapper is running, or any process is left in its group (a child that outlived SIGTERM)."""
    pid = state.get("pid")
    if not pid:
        return False
    now = started_at(pid)
    if now == state.get("lstart"):
        return True
    if now is not None:  # pid reused: an id is never reused while its process group lives, so the job's group is gone
        return False
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def exit_file(state_path: Path) -> Path:
    return Path(state_path).with_suffix(".exit")


def read_exit(state_path: Path):
    try:
        return int(exit_file(state_path).read_text().strip())
    except (OSError, ValueError):
        return None


def spawn(state: dict, state_path: Path, logs: Path, cwd: Path) -> dict:
    """Start the pinned command detached; its exit status lands in the .exit file. Output appends to one log."""
    logs.mkdir(parents=True, exist_ok=True)
    log = Path(state["log"]) if state.get("log") else logs / f"job-{state['issue']}.log"
    ex = exit_file(state_path)
    ex.unlink(missing_ok=True)
    wrapper = 'EXIT="$1"; shift; "$@"; echo $? > "$EXIT"'
    out = open(log, "a")
    proc = subprocess.Popen(["/bin/sh", "-c", wrapper, "sh", str(ex), *state["argv"]], cwd=cwd, stdout=out,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        return {**state, "status": "running", "pid": proc.pid, "lstart": started_at(proc.pid), "log": str(log),
                "progress": time.time(), "stopped_at": None}
    except BaseException:
        os.killpg(proc.pid, signal.SIGKILL)  # never leave a job the next tick can't see
        raise


def stop(state: dict) -> None:
    if state.get("pid"):
        try:
            os.killpg(state["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass


def log_age(state: dict, now: float):
    """Seconds without progress in this attempt: since the last output or the launch, whichever is later."""
    try:
        return now - max(Path(state["log"]).stat().st_mtime, state.get("progress", 0))
    except (OSError, KeyError, TypeError):
        return None


def tick(state_path: Path, logs: Path, cwd: Path, gateway_ok: bool, now: Optional[float] = None, spawn_fn=spawn,
         stop_fn=stop, kill_fn=None):
    """Advance one job by one dispatcher tick. -> (state, note). The state is saved."""
    now = time.time() if now is None else now
    kill_fn = kill_fn or (lambda st: os.killpg(st["pid"], signal.SIGKILL))
    state = load(state_path)
    if state is None:
        return None, "no job"
    alive = is_alive(state)
    new, action = step(state, alive=alive, exit_code=None if alive else read_exit(state_path),
                       log_age=log_age(state, now) if alive else None, gateway_ok=gateway_ok, now=now)
    if action == "stop":
        stop_fn(state)
        new["stopped_at"] = now
    elif alive and new["status"] in ("paused", "retry", "stuck") and new.get("stopped_at") \
            and now - new["stopped_at"] > KILL_GRACE_S:
        kill_fn(state)
    if action == "start":
        new = spawn_fn(new, state_path, logs, cwd)
    save(state_path, new)
    note = f"job #{new['issue']} {new['status']} (retries {new['retries']}/{MAX_RETRIES})"
    return new, note
