"""Standalone managed data-job runner: start, supervise, tick, status, and GitHub handoff.

Stdlib only (runs under system Python or `uv run python`). Built over `scripts/run_executor.py`,
`scripts/gateway_health.py`, and `scripts/run_allowlist.json` so long-running IBKR data jobs survive
Gateway drops, restarts, and eligibility changes without manual polling.
"""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

try:
    from scripts import gateway_health, run_executor
except ImportError:  # invoked directly as `python3 scripts/run_job.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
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
    return Path(env) if env else Path.home() / "Library" / "Logs" / "ibkr-jobs"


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


def _gh_json(*args):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


def _gh_write(*args):
    subprocess.run(["gh", *args], check=True, capture_output=True, text=True)


def default_eligibility(repo: str, issue: int) -> tuple[bool, str]:
    """Verify the GitHub issue is still open, labelled ready-for-agent, unblocked, and not needs-owner/stuck."""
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
    blocked = (data.get("issue_dependencies_summary") or {}).get("blocked_by", 0)
    if blocked:
        return False, f"issue #{issue} has {blocked} open blocker(s)"
    return True, "eligible"


def default_handoff(state: dict, log_text: str) -> str:
    """Post one idempotent completion comment on GitHub with the saved log output (no Gateway needed)."""
    repo = state.get("repo") or DEFAULT_REPO
    issue = state["issue"]
    marker = HANDOFF_MARKER.format(issue=issue)
    comments = [
        c
        for page in _gh_json("api", "--paginate", "--slurp", f"repos/{repo}/issues/{issue}/comments?per_page=100") or []
        for c in page
    ]
    existing = next((c for c in comments if marker in (c.get("body") or "")), None)
    if existing:
        return existing.get("html_url") or str(existing.get("id") or "existing")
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
    created = _gh_json("api", f"repos/{repo}/issues/{issue}/comments", "-f", f"body={body}")
    return (created or {}).get("html_url") or str((created or {}).get("id") or "posted")


def default_stuck(state: dict) -> str:
    """Mark the ticket stuck on GitHub once when retries are exhausted."""
    repo = state.get("repo") or DEFAULT_REPO
    issue = state["issue"]
    marker = STUCK_MARKER.format(issue=issue)
    comments = [
        c
        for page in _gh_json("api", "--paginate", "--slurp", f"repos/{repo}/issues/{issue}/comments?per_page=100") or []
        for c in page
    ]
    if not any(marker in (c.get("body") or "") for c in comments):
        _gh_write("issue", "edit", str(issue), "-R", repo, "--add-label", "stuck", "--remove-label", "ready-for-agent")
        body = (
            f"{marker}\n"
            f"Managed data job `{state['target']}` spent {state['retries']}/{run_executor.MAX_RETRIES} retries "
            f"(crash or stall while Gateway healthy). Labelled `stuck`. Log: `{state.get('log')}`."
        )
        _gh_write("issue", "comment", str(issue), "-R", repo, "--body", body)
    return "stuck"


def ensure_supervisor(
    state_dir: Path,
    interval: float = DEFAULT_INTERVAL_S,
    repo: Optional[str] = None,
    now: Optional[float] = None,
) -> dict:
    """Start a detached supervisor process if none is currently alive for state_dir."""
    state_dir = Path(state_dir)
    sup_path = _supervisor_path(state_dir)
    existing = run_executor.load(sup_path)
    if existing and run_executor.is_alive(existing):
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
) -> tuple[dict, bool]:
    """Pin an allowlisted job once (or re-identify an existing job with its original pinned parameters).

    Returns (state, created_new). When spawn_supervisor is True and the job is not already terminal,
    ensures a detached supervisor process is running so `tick` advances automatically with no manual polling.
    """
    state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
    cwd_path = Path(cwd or REPO_ROOT).resolve()
    now = time.time() if now is None else now
    allow = allowlist if allowlist is not None else load_allowlist()
    if target not in allow:
        raise KeyError(f"target {target!r} is not in allowlist")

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
    eligibility_fn: Optional[Callable[[str, int], tuple[bool, str]]] = None,
    handoff_fn: Optional[Callable[[dict, str], str]] = None,
    stuck_fn: Optional[Callable[[dict], str]] = None,
    notify_fn: Optional[Callable[[str, str], None]] = None,
    spawn_fn=run_executor.spawn,
    stop_fn=run_executor.stop,
    kill_fn=None,
) -> dict:
    """Advance every managed job by one tick under an exclusive lock."""
    state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    probe = probe_fn or gateway_health.run_probe
    elig = eligibility_fn or default_eligibility
    handoff = handoff_fn or default_handoff
    on_stuck = stuck_fn or default_stuck
    notifier = notify_fn or (lambda _t, _m: None)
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

        for path, state in loaded:
            if _is_terminal(state):
                continue

            if state.get("status") == "stopped":
                if run_executor.is_alive(state):
                    _, note = _advance_ineligible(path, state, state.get("ineligible_reason") or "ineligible", now, stop_fn, killer)
                    notes.append(note)
                    active += 1
                continue

            if _needs_gateway(state):
                repo = state.get("repo") or DEFAULT_REPO
                ok_elig, reason = elig(repo, int(state["issue"]))
                if not ok_elig:
                    updated, note = _advance_ineligible(path, state, reason, now, stop_fn, killer)
                    notes.append(note)
                    if run_executor.is_alive(updated):
                        active += 1
                    continue

                cwd = Path(state.get("cwd") or REPO_ROOT)
                state, note = run_executor.tick(
                    path, runs_dir, cwd, gateway_ok, now=now, spawn_fn=spawn_fn, stop_fn=stop_fn, kill_fn=killer
                )
                notes.append(note)

            if state.get("status") == "stuck" and not state.get("reported_stuck"):
                on_stuck(state)
                state["reported_stuck"] = True
                run_executor.save(path, state)
                notes.append(f"job #{state['issue']} stuck reported")

            if state.get("status") == "done" and not state.get("handoff_done"):
                ref = handoff(state, _read_log_text(state))
                state["handoff_done"] = True
                state["handoff_ref"] = ref
                run_executor.save(path, state)
                notes.append(f"job #{state['issue']} handed off ({ref})")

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
    state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    ticks = 0
    last = {"busy": False, "active": 0, "gateway_ok": None, "notes": []}

    with open(state_dir / ".supervisor.lock", "w") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"already_running": True, "ticks": 0, "active": 0}

        try:
            while True:
                last = tick_all(state_dir=state_dir, **tick_kwargs)
                ticks += 1
                if last["active"] == 0 and not last["busy"]:
                    break
                if max_ticks is not None and ticks >= max_ticks:
                    break
                sleep_fn(interval)
        finally:
            sup_path = _supervisor_path(state_dir)
            sup = run_executor.load(sup_path)
            if sup and sup.get("pid") == os.getpid():
                sup_path.unlink(missing_ok=True)

    return {"already_running": False, "ticks": ticks, **last}


def job_status(state_dir: Optional[Path] = None) -> dict:
    """Return a read-only status snapshot of supervisor, gateway health, and all managed jobs."""
    state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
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
    """Render a standalone macOS LaunchAgent plist invoking `run_job.py tick` for reboot persistence."""
    sd = Path(state_dir) if state_dir is not None else default_state_dir()
    script = Path(__file__).resolve()
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>com.algosiliguri.ibkr-run-job</string>\n"
        "  <key>ProgramArguments</key><array>\n"
        f"    <string>{sys.executable}</string><string>{script}</string>"
        f"<string>tick</string><string>--state-dir</string><string>{sd}</string>\n"
        "  </array>\n"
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
