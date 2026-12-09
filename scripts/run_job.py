"""Standalone managed data-job runner: start, supervise, tick, status, and GitHub handoff.

Stdlib only (runs under system Python or `uv run python`). Built over `scripts/run_executor.py`,
`scripts/gateway_health.py`, `scripts/door_check.py`, and `scripts/run_allowlist.json` so long-running
IBKR data jobs survive Gateway drops, restarts, and eligibility changes without manual polling.
"""

import argparse
import fcntl
import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

try:
    from scripts import door_check, gateway_health, run_executor
except ImportError:  # invoked directly as `python3 scripts/run_job.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import door_check
    import gateway_health
    import run_executor

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = Path(__file__).resolve().parent / "run_allowlist.json"
DEFAULT_REPO = os.environ.get("IBKR_REPO", "algoSiliguri/ibkr-trading")
DEFAULT_INTERVAL_S = 30.0
HANDOFF_MARKER = "<!-- run-job-handoff issue={issue} -->"
STUCK_MARKER = "<!-- run-job-stuck issue={issue} -->"


def default_state_dir() -> Path:
    env = os.environ.get("IBKR_JOBS_DIR")
    return (Path(env) if env else Path.home() / "Library" / "Logs" / "ibkr-jobs").resolve()


def _resolve_state_dir(state_dir: Optional[Path]) -> Path:
    return (Path(state_dir) if state_dir is not None else default_state_dir()).resolve()


def load_allowlist(path: Optional[Path] = None) -> dict:
    return json.loads((path or ALLOWLIST_PATH).read_text())


def _jobs_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "jobs"


def _runs_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "runs"


def _supervisor_path(state_dir: Path) -> Path:
    return Path(state_dir) / "supervisor.json"


def _gateway_path(state_dir: Path) -> Path:
    return Path(state_dir) / "gateway_health.json"


def _is_terminal(state: dict) -> bool:
    status = state.get("status")
    if status == "done":
        return bool(state.get("handoff_done"))
    if status == "stuck":
        return bool(state.get("reported_stuck")) and not run_executor.is_alive(state)
    if status == "stopped":
        return not run_executor.is_alive(state)
    return False


def _needs_gateway(state: dict) -> bool:
    return state.get("status") in ("new", "running", "paused", "retry")


def _holds_gateway_slot(state: dict) -> bool:
    """True when a job is running or still has a live process group shutting down."""
    return state.get("status") == "running" or run_executor.is_alive(state)


def _has_active_jobs(state_dir: Path) -> bool:
    for path in sorted(_jobs_dir(state_dir).glob("*.json")):
        st = run_executor.load(path)
        if st is not None and (not _is_terminal(st) or run_executor.is_alive(st)):
            return True
    return False


def _last_closed_session_date(cwd: Path) -> Optional[str]:
    if not (Path(cwd) / "barstore" / "report.py").is_file():
        return None
    code = (
        "from datetime import datetime; from barstore.fetch import ET; "
        "from barstore.report import last_closed_session; "
        "print(last_closed_session(datetime.now(ET)))"
    )
    proc = subprocess.run(
        ["uv", "run", "python", "-c", code],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip().splitlines()[-1]


def _gh_retry(fn, attempts: int = 3, sleep_fn: Callable[[float], None] = time.sleep):
    last_exc = None
    for idx in range(attempts):
        try:
            return fn()
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            last_exc = exc
            if idx + 1 < attempts:
                sleep_fn(0.5 * (idx + 1))
    raise last_exc


def _gh_json_once(*args):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


def _gh_write_once(*args):
    subprocess.run(["gh", *args], check=True, capture_output=True, text=True)


def _gh_json(*args):
    return _gh_retry(lambda: _gh_json_once(*args))


def _gh_write(*args):
    _gh_retry(lambda: _gh_write_once(*args))


def default_eligibility(repo: str, issue: int, expected_target: Optional[str] = None) -> tuple[bool, str]:
    """Verify the GitHub issue is open, ready-for-agent, unblocked, and authorizes the pinned run target."""
    data = _gh_json("api", f"repos/{repo}/issues/{issue}")
    if data.get("state") != "open":
        return False, f"issue #{issue} is {data.get('state')}"
    labels = {lbl["name"] for lbl in data.get("labels", [])}
    if "needs-owner" in labels:
        return False, f"issue #{issue} labelled needs-owner"
    if "stuck" in labels:
        return False, f"issue #{issue} labelled stuck"
    if "ready-for-agent" not in labels:
        return False, f"issue #{issue} missing ready-for-agent"
    if "needs-gateway" not in labels:
        return False, f"issue #{issue} missing needs-gateway"
    blocked = (data.get("issue_dependencies_summary") or {}).get("blocked_by", 0)
    if blocked:
        return False, f"issue #{issue} has {blocked} open blocker(s)"
    title = data.get("title") or ""
    body = data.get("body") or ""
    if door_check.issue_type(title, body) != "run":
        return False, f"issue #{issue} is not a run ticket"
    target = door_check.run_target(body)
    if not target:
        return False, f"issue #{issue} has no Run target line"
    if expected_target is not None and target != expected_target:
        return False, f"issue #{issue} target {target!r} != pinned {expected_target!r}"
    return True, "eligible"


def _call_eligibility(elig_fn: Callable, repo: str, issue: int, target: str) -> tuple[bool, str]:
    try:
        sig = inspect.signature(elig_fn)
        params = list(sig.parameters.values())
        if "expected_target" in sig.parameters or len(params) >= 3 or any(
            p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) for p in params
        ):
            return elig_fn(repo, issue, target)
    except (ValueError, TypeError):
        pass
    return elig_fn(repo, issue)


def _send_notification(title: str, message: str, group: str = "gateway-login") -> None:
    """Deliver a local macOS notification via terminal-notifier or osascript; raise on failure."""
    tn = shutil.which("terminal-notifier") or (
        "/opt/homebrew/bin/terminal-notifier" if os.access("/opt/homebrew/bin/terminal-notifier", os.X_OK) else None
    )
    if tn:
        cmd = [tn, "-title", title, "-message", message, "-group", group]
    else:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        cmd = ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"']
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exited {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")


def default_notify(title: str, message: str) -> None:
    """Deliver a local Gateway notification and raise on failure so `notified` stays accurate."""
    _send_notification(title, message, group="gateway-login")


def _find_comment_with_marker(repo: str, issue: int, marker: str):
    comments = [
        c
        for page in _gh_json("api", "--paginate", "--slurp", f"repos/{repo}/issues/{issue}/comments?per_page=100") or []
        for c in page
    ]
    return next((c for c in comments if marker in (c.get("body") or "")), None)


def default_handoff(
    state: dict,
    log_text: str,
    attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Post one idempotent completion comment on GitHub, rechecking the marker before any retry."""
    repo = state.get("repo") or DEFAULT_REPO
    issue = state["issue"]
    marker = HANDOFF_MARKER.format(issue=issue)
    tail_lines = log_text.splitlines()[-40:]
    tail = "\n".join(tail_lines)[-3500:] if tail_lines else "(empty log)"
    body = (
        f"{marker}\n"
        f"Data job `{state['target']}` finished with exit `0`.\n\n"
        f"- Pinned command: `{' '.join(state['argv'])}`\n"
        f"- Log: `{state.get('log')}`\n\n"
        f"<details><summary>Saved job output (tail)</summary>\n\n"
        f"```\n{tail}\n```\n\n</details>\n"
    )
    last_exc = None
    for idx in range(attempts):
        existing = _find_comment_with_marker(repo, issue, marker)
        if existing:
            return existing.get("html_url") or str(existing.get("id") or "existing")
        try:
            created = _gh_json_once("api", f"repos/{repo}/issues/{issue}/comments", "-f", f"body={body}")
            return (created or {}).get("html_url") or str((created or {}).get("id") or "posted")
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            last_exc = exc
            if idx + 1 < attempts:
                sleep_fn(0.5 * (idx + 1))
    raise last_exc


def default_stuck(
    state: dict,
    attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Mark the ticket stuck on GitHub once when retries are exhausted, rechecking marker on retry."""
    repo = state.get("repo") or DEFAULT_REPO
    issue = state["issue"]
    marker = STUCK_MARKER.format(issue=issue)
    body = (
        f"{marker}\n"
        f"Managed data job `{state['target']}` spent {state['retries']}/{run_executor.MAX_RETRIES} retries "
        f"(crash or stall while Gateway healthy). Labelled `stuck`. Log: `{state.get('log')}`."
    )
    last_exc = None
    for idx in range(attempts):
        if _find_comment_with_marker(repo, issue, marker):
            return "stuck"
        _gh_write("issue", "edit", str(issue), "-R", repo, "--add-label", "stuck", "--remove-label", "ready-for-agent")
        try:
            _gh_write_once("issue", "comment", str(issue), "-R", repo, "--body", body)
            return "stuck"
        except (subprocess.CalledProcessError, OSError) as exc:
            last_exc = exc
            if idx + 1 < attempts:
                sleep_fn(0.5 * (idx + 1))
    raise last_exc


def _supervisor_lock_held(state_dir: Path) -> bool:
    lock_path = state_dir / ".supervisor.lock"
    if not lock_path.exists():
        return False
    with open(lock_path, "r+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def ensure_supervisor(
    state_dir: Path,
    interval: float = DEFAULT_INTERVAL_S,
    repo: Optional[str] = None,
    now: Optional[float] = None,
) -> dict:
    """Start a detached supervisor process if none is currently alive for state_dir."""
    state_dir = _resolve_state_dir(state_dir)
    sup_path = _supervisor_path(state_dir)
    existing = run_executor.load(sup_path)
    if existing and run_executor.is_alive(existing) and _supervisor_lock_held(state_dir):
        return existing
    runs = _runs_dir(state_dir)
    runs.mkdir(parents=True, exist_ok=True)
    log_path = runs / "supervisor.log"
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "supervise",
        "--state-dir",
        str(state_dir),
        "--interval",
        str(interval),
    ]
    if repo:
        cmd += ["--repo", repo]
    with open(log_path, "a") as out:
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    try:
        sup = {
            "pid": proc.pid,
            "lstart": run_executor.started_at(proc.pid),
            "interval": float(interval),
            "started": time.time() if now is None else now,
            "log": str(log_path),
        }
        run_executor.save(sup_path, sup)
        return sup
    except BaseException:
        os.killpg(proc.pid, signal.SIGKILL)
        raise


def start_job(
    issue: int,
    target: str,
    cwd: Optional[Path] = None,
    state_dir: Optional[Path] = None,
    repo: str = DEFAULT_REPO,
    allowlist: Optional[dict] = None,
    end_date: Optional[str] = None,
    now: Optional[float] = None,
    interval: float = DEFAULT_INTERVAL_S,
    spawn_supervisor: bool = True,
    eligibility_fn: Optional[Callable] = None,
) -> tuple[dict, bool]:
    """Pin an allowlisted job once (or re-identify an existing job with its original pinned parameters).

    Returns (state, created_new). When spawn_supervisor is True and the job is not already terminal,
    ensures a detached supervisor process is running under `.register.lock` so `tick` advances
    automatically with no manual polling and no race against supervisor exit.
    """
    state_dir = _resolve_state_dir(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    cwd_path = Path(cwd or REPO_ROOT).resolve()
    now = time.time() if now is None else now
    allow = allowlist if allowlist is not None else load_allowlist()
    if target not in allow:
        raise KeyError(f"target {target!r} is not in allowlist")
    if eligibility_fn is not None:
        ok_elig, reason = _call_eligibility(eligibility_fn, repo, issue, target)
        if not ok_elig:
            raise ValueError(f"ticket #{issue} is not eligible for target {target!r}: {reason}")

    with open(state_dir / ".register.lock", "a+") as reg_lock:
        fcntl.flock(reg_lock, fcntl.LOCK_EX)
        job_path = _jobs_dir(state_dir) / f"{issue}.json"
        existing = run_executor.load(job_path)
        if existing is not None:
            if existing.get("target") != target:
                raise ValueError(
                    f"job #{issue} already pinned to target {existing.get('target')!r}; cannot switch to {target!r}"
                )
            state = {
                "cwd": str(cwd_path),
                "repo": repo,
                "handoff_done": False,
                "handoff_ref": None,
                "reported_stuck": False,
                "ineligible_reason": None,
                **existing,
            }
            if state != existing:
                run_executor.save(job_path, state)
            if spawn_supervisor and not _is_terminal(state):
                ensure_supervisor(state_dir, interval=interval, repo=repo, now=now)
            return state, False

        resolved_end = end_date
        if resolved_end is None and allow[target].get("end_date_flag"):
            resolved_end = _last_closed_session_date(cwd_path)
        pinned = run_executor.pin(issue, target, allow, now, end_date=resolved_end)
        state = {
            **pinned,
            "cwd": str(cwd_path),
            "repo": repo,
            "handoff_done": False,
            "handoff_ref": None,
            "reported_stuck": False,
            "ineligible_reason": None,
        }
        run_executor.save(job_path, state)
        if spawn_supervisor:
            ensure_supervisor(state_dir, interval=interval, repo=repo, now=now)
        return state, True


def _read_log_text(state: dict) -> str:
    log_path = state.get("log")
    if not log_path:
        return ""
    try:
        return Path(log_path).read_text(errors="replace")
    except OSError:
        return ""


def _advance_ineligible(state_path: Path, state: dict, reason: str, now: float, stop_fn, kill_fn) -> tuple[dict, str]:
    alive = run_executor.is_alive(state)
    updated = dict(state)
    updated["status"] = "stopped"
    updated["ineligible_reason"] = reason or "ineligible"
    if alive and not state.get("stopped_at"):
        stop_fn(state)
        updated["stopped_at"] = now
    elif alive and updated.get("stopped_at") and now - updated["stopped_at"] > run_executor.KILL_GRACE_S:
        kill_fn(state)
    run_executor.save(state_path, updated)
    return updated, f"job #{updated['issue']} stopped ({updated['ineligible_reason']})"


def tick_all(
    state_dir: Optional[Path] = None,
    now: Optional[float] = None,
    probe_fn: Optional[Callable[[Path], Optional[bool]]] = None,
    eligibility_fn: Optional[Callable] = None,
    handoff_fn: Optional[Callable[[dict, str], str]] = None,
    stuck_fn: Optional[Callable[[dict], str]] = None,
    notify_fn: Optional[Callable[[str, str], None]] = None,
    spawn_fn=run_executor.spawn,
    stop_fn=run_executor.stop,
    kill_fn=None,
) -> dict:
    """Advance every managed job by one tick under an exclusive lock."""
    state_dir = _resolve_state_dir(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    probe = probe_fn or gateway_health.run_probe
    elig = eligibility_fn or default_eligibility
    handoff = handoff_fn or default_handoff
    on_stuck = stuck_fn or default_stuck
    notifier = notify_fn or default_notify
    killer = kill_fn or (lambda st: os.killpg(st["pid"], signal.SIGKILL))

    with open(state_dir / ".tick.lock", "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"busy": True, "active": 0, "gateway_ok": None, "notes": ["busy"]}

        job_files = sorted(_jobs_dir(state_dir).glob("*.json"))
        loaded = [(p, st) for p in job_files if (st := run_executor.load(p)) is not None]
        needs_gw = [st for _, st in loaded if _needs_gateway(st)]
        gw_path = _gateway_path(state_dir)

        if needs_gw:
            checkout = Path(needs_gw[0].get("cwd") or REPO_ROOT)
            gateway_ok, gw_note = gateway_health.check(
                gw_path, checkout, [], {}, now, lambda _l: None, notifier, probe=probe, jobs_active=True
            )
        else:
            gateway_ok = gateway_health.load(gw_path)["ok"]
            gw_note = "gateway not checked (no gateway jobs active)"

        notes = [gw_note]
        active = 0
        runs_dir = _runs_dir(state_dir)
        slot_holders = {int(st["issue"]) for _, st in loaded if _holds_gateway_slot(st)}

        # Advance running/stopping/done jobs before starting new/paused/retry jobs so freed slots take effect cleanly.
        ordered = sorted(loaded, key=lambda item: (not _holds_gateway_slot(item[1]), item[1].get("issue", 0)))

        for path, state in ordered:
            if _is_terminal(state):
                slot_holders.discard(int(state["issue"]))
                continue

            issue = int(state["issue"])
            if state.get("status") == "stopped":
                if run_executor.is_alive(state):
                    updated, note = _advance_ineligible(
                        path, state, state.get("ineligible_reason") or "ineligible", now, stop_fn, killer
                    )
                    notes.append(note)
                    active += 1
                    if not run_executor.is_alive(updated):
                        slot_holders.discard(issue)
                else:
                    slot_holders.discard(issue)
                continue

            if state.get("status") == "stuck":
                if run_executor.is_alive(state):
                    cwd = Path(state.get("cwd") or REPO_ROOT)
                    if not state.get("stopped_at"):
                        stop_fn(state)
                        state["stopped_at"] = now
                        run_executor.save(path, state)
                    state, note = run_executor.tick(
                        path, runs_dir, cwd, gateway_ok, now=now, spawn_fn=spawn_fn, stop_fn=stop_fn, kill_fn=killer
                    )
                    notes.append(note)
                if run_executor.is_alive(state):
                    slot_holders.add(issue)
                else:
                    slot_holders.discard(issue)
            elif _needs_gateway(state):
                repo = state.get("repo") or DEFAULT_REPO
                elig_err = None
                try:
                    ok_elig, reason = _call_eligibility(elig, repo, issue, state.get("target", ""))
                except Exception as exc:
                    ok_elig, reason = False, ""
                    elig_err = exc

                if elig_err is not None:
                    notes.append(
                        f"job #{issue} eligibility check failed ({type(elig_err).__name__}: {elig_err}); holding launches"
                    )
                    is_launching = state.get("status") in ("new", "paused", "retry") and not run_executor.is_alive(state)
                    if is_launching:
                        active += 1
                        continue
                elif not ok_elig:
                    updated, note = _advance_ineligible(path, state, reason, now, stop_fn, killer)
                    notes.append(note)
                    if run_executor.is_alive(updated):
                        active += 1
                    else:
                        slot_holders.discard(issue)
                    continue

                is_launching = state.get("status") in ("new", "paused", "retry") and not run_executor.is_alive(state)
                if is_launching and slot_holders:
                    notes.append(f"job #{issue} waiting for active Gateway slot")
                    active += 1
                    continue

                def _guarded_spawn(*a, **k):
                    if elig_err is not None:
                        raise RuntimeError("refusing to launch while eligibility check failed")
                    return spawn_fn(*a, **k)

                cwd = Path(state.get("cwd") or REPO_ROOT)
                state, note = run_executor.tick(
                    path, runs_dir, cwd, gateway_ok, now=now, spawn_fn=_guarded_spawn, stop_fn=stop_fn, kill_fn=killer
                )
                notes.append(note)
                if _holds_gateway_slot(state):
                    slot_holders.add(issue)
                else:
                    slot_holders.discard(issue)

            if state.get("status") == "stuck" and not state.get("reported_stuck"):
                try:
                    on_stuck(state)
                    state["reported_stuck"] = True
                    run_executor.save(path, state)
                    notes.append(f"job #{issue} stuck reported")
                except Exception as exc:
                    notes.append(f"job #{issue} stuck report failed ({type(exc).__name__}: {exc}); will retry")

            if state.get("status") == "done" and not state.get("handoff_done"):
                try:
                    ref = handoff(state, _read_log_text(state))
                    state["handoff_done"] = True
                    state["handoff_ref"] = ref
                    run_executor.save(path, state)
                    notes.append(f"job #{issue} handed off ({ref})")
                except Exception as exc:
                    notes.append(f"job #{issue} handoff failed ({type(exc).__name__}: {exc}); will retry")

            if not _is_terminal(state) or run_executor.is_alive(state):
                active += 1

        return {"busy": False, "active": active, "gateway_ok": gateway_ok, "notes": notes}


def supervise(
    state_dir: Optional[Path] = None,
    interval: float = DEFAULT_INTERVAL_S,
    max_ticks: Optional[int] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    **tick_kwargs,
) -> dict:
    """Drive `tick_all` periodically until no active jobs remain, then exit cleanly."""
    state_dir = _resolve_state_dir(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    ticks = 0
    last = {"busy": False, "active": 0, "gateway_ok": None, "notes": []}

    with open(state_dir / ".supervisor.lock", "a+") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"already_running": True, "ticks": 0, "active": 0}

        released = False

        def _release_under_reg_lock():
            nonlocal released
            if released:
                return
            sup_path = _supervisor_path(state_dir)
            sup = run_executor.load(sup_path)
            if sup and sup.get("pid") == os.getpid():
                sup_path.unlink(missing_ok=True)
            fcntl.flock(guard, fcntl.LOCK_UN)
            released = True

        try:
            while True:
                last = tick_all(state_dir=state_dir, **tick_kwargs)
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                if last["active"] == 0 and not last["busy"]:
                    with open(state_dir / ".register.lock", "a+") as reg_lock:
                        fcntl.flock(reg_lock, fcntl.LOCK_EX)
                        if not _has_active_jobs(state_dir):
                            _release_under_reg_lock()
                            break
                sleep_fn(interval)
        finally:
            if not released:
                with open(state_dir / ".register.lock", "a+") as reg_lock:
                    fcntl.flock(reg_lock, fcntl.LOCK_EX)
                    _release_under_reg_lock()

    return {"already_running": False, "ticks": ticks, **last}


def job_status(state_dir: Optional[Path] = None) -> dict:
    """Return a read-only status snapshot of supervisor, gateway health, and all managed jobs."""
    state_dir = _resolve_state_dir(state_dir)
    sup = run_executor.load(_supervisor_path(state_dir))
    sup_alive = bool(sup and run_executor.is_alive(sup))
    gw = gateway_health.load(_gateway_path(state_dir))

    jobs = []
    for path in sorted(_jobs_dir(state_dir).glob("*.json")):
        st = run_executor.load(path)
        if st is None:
            continue
        alive = run_executor.is_alive(st)
        jobs.append(
            {
                "issue": st["issue"],
                "target": st["target"],
                "status": st["status"],
                "alive": alive,
                "active": (not _is_terminal(st)) or alive,
                "retries": st.get("retries", 0),
                "max_retries": run_executor.MAX_RETRIES,
                "argv": st.get("argv", []),
                "pid": st.get("pid"),
                "log": st.get("log"),
                "handoff_done": bool(st.get("handoff_done")),
                "handoff_ref": st.get("handoff_ref"),
                "ineligible_reason": st.get("ineligible_reason"),
            }
        )

    return {
        "state_dir": str(state_dir),
        "supervisor": {
            "alive": sup_alive,
            "pid": sup.get("pid") if sup else None,
            "interval": sup.get("interval") if sup else None,
        },
        "gateway": gw,
        "active_jobs": [j["issue"] for j in jobs if j["active"]],
        "jobs": jobs,
    }


def format_status(snap: dict) -> str:
    sup = snap["supervisor"]
    gw = snap["gateway"]
    lines = [
        f"state_dir: {snap['state_dir']}",
        f"supervisor: {'alive' if sup['alive'] else 'stopped'} (pid={sup['pid']}, interval={sup['interval']}s)",
        f"gateway: {'up' if gw['ok'] else 'down'} (fails={gw['fails']})",
        f"active_jobs: {len(snap['active_jobs'])}",
    ]
    for j in snap["jobs"]:
        lines.append(
            f"  #{j['issue']} [{j['target']}] status={j['status']} alive={j['alive']} "
            f"retries={j['retries']}/{j['max_retries']} handoff={j['handoff_done']} cmd={' '.join(j['argv'])}"
        )
    return "\n".join(lines)


def launchd_plist(state_dir: Optional[Path] = None, interval: int = 300) -> str:
    """Render a standalone macOS LaunchAgent plist invoking `run_job.py tick` with Homebrew/user PATH."""
    sd = _resolve_state_dir(state_dir)
    script = Path(__file__).resolve()
    home = Path.home()
    env_path = f"/opt/homebrew/bin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>com.algosiliguri.ibkr-run-job</string>\n"
        "  <key>ProgramArguments</key><array>\n"
        f"    <string>{sys.executable}</string><string>{script}</string>"
        f"<string>tick</string><string>--state-dir</string><string>{sd}</string>\n"
        "  </array>\n"
        "  <key>EnvironmentVariables</key><dict>\n"
        f"    <key>PATH</key><string>{env_path}</string>\n"
        "  </dict>\n"
        f"  <key>StartInterval</key><integer>{int(interval)}</integer>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "</dict></plist>\n"
    )


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Standalone managed data-job runner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--issue", type=int, required=True)
    p_start.add_argument("--target", required=True)
    p_start.add_argument("--end-date", default=None)
    p_start.add_argument("--cwd", type=Path, default=REPO_ROOT)
    p_start.add_argument("--repo", default=DEFAULT_REPO)
    p_start.add_argument("--state-dir", type=Path, default=None)
    p_start.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    p_start.add_argument("--no-supervisor", action="store_true")

    p_tick = sub.add_parser("tick")
    p_tick.add_argument("--state-dir", type=Path, default=None)

    p_sup = sub.add_parser("supervise")
    p_sup.add_argument("--state-dir", type=Path, default=None)
    p_sup.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    p_sup.add_argument("--max-ticks", type=int, default=None)
    p_sup.add_argument("--repo", default=DEFAULT_REPO)

    p_status = sub.add_parser("status")
    p_status.add_argument("--state-dir", type=Path, default=None)
    p_status.add_argument("--json", action="store_true")

    p_plist = sub.add_parser("launchd-plist")
    p_plist.add_argument("--state-dir", type=Path, default=None)
    p_plist.add_argument("--interval", type=int, default=300)

    args = ap.parse_args(argv)
    if args.cmd == "start":
        state, created = start_job(
            issue=args.issue,
            target=args.target,
            cwd=args.cwd,
            state_dir=args.state_dir,
            repo=args.repo,
            end_date=args.end_date,
            interval=args.interval,
            spawn_supervisor=not args.no_supervisor,
            eligibility_fn=default_eligibility,
        )
        print(json.dumps({"created": created, "state": state}))
        return 0
    if args.cmd == "tick":
        res = tick_all(state_dir=args.state_dir)
        print(json.dumps(res))
        return 0
    if args.cmd == "supervise":
        res = supervise(state_dir=args.state_dir, interval=args.interval, max_ticks=args.max_ticks)
        print(json.dumps(res))
        return 0
    if args.cmd == "status":
        snap = job_status(state_dir=args.state_dir)
        print(json.dumps(snap, indent=2) if args.json else format_status(snap))
        return 0
    if args.cmd == "launchd-plist":
        print(launchd_plist(state_dir=args.state_dir, interval=args.interval), end="")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
