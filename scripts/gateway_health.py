"""Gateway health for the dispatcher: healthy means a history request answers, not that port 4002 is open.

Stdlib only (the dispatcher runs on system python). The probe itself runs in the project environment
(`uv run python -m barstore.gateway_probe`). State lives in one small JSON file between ticks.
"""

import json
import os
import signal
import subprocess
from pathlib import Path

NOTIFY_AFTER = 3  # consecutive failures before the owner hears about it
STALL_SECONDS = 15 * 60  # a gateway run whose log has been quiet this long looks stalled
PROBE_TIMEOUT_S = 60  # outer limit; the probe's own request limit is 30 s
FRESH = {"fails": 0, "notified": False, "ok": False}


def load(path: Path) -> dict:
    try:
        s = json.loads(Path(path).read_text())
        return {"fails": int(s["fails"]), "notified": bool(s["notified"]), "ok": bool(s["ok"])}
    except (OSError, ValueError, KeyError, TypeError):
        return dict(FRESH)


def save(path: Path, state: dict) -> None:
    tmp = Path(path).with_name(Path(path).name + ".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


def record(state: dict, ok: bool):
    """-> (new state, notify). A pass resets everything; the owner is told once, at the 3rd consecutive failure."""
    if ok:
        return {"fails": 0, "notified": False, "ok": True}, False
    fails = state["fails"] + 1
    notify = fails >= NOTIFY_AFTER and not state["notified"]
    return {"fails": fails, "notified": state["notified"] or notify, "ok": False}, notify


def needs_check(issues, live_locks, now, log_age, jobs_active=False) -> bool:
    """Check only when gateway work waits (ready, unblocked, no PR, not running) or a gateway run looks stalled.
    log_age(lock) -> seconds since the run's log changed, or None."""
    gw = {i.number for i in issues if "needs-gateway" in i.labels}
    waiting = any(i.number in gw and "ready-for-agent" in i.labels and "needs-owner" not in i.labels
                  and not i.blocked_by and not i.has_pr and not i.locked for i in issues)
    stalled = any(n in gw and (log_age(lock) or 0) > STALL_SECONDS for n, lock in live_locks.items())
    return waiting or stalled or jobs_active  # a background job needs a verdict every tick: pause or resume


def run_probe(cwd: Path):
    """True / False, or None when this checkout has no probe yet (not a Gateway outage; not counted)."""
    if not (Path(cwd) / "barstore" / "gateway_probe.py").is_file():
        return None
    proc = subprocess.Popen(["uv", "run", "python", "-m", "barstore.gateway_probe"], cwd=cwd, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)  # the whole group, so no probe keeps client ID 97
        proc.communicate()
        return False
    return proc.returncode == 0 and out.strip().endswith("ok")


def check(state_path, checkout, issues, live_locks, now, log_age, notify, probe=run_probe, jobs_active=False):
    """-> (gateway_ok, note). gateway_ok is True only when the last probe passed. No check, no change: the last result
    stands (a never-checked gateway counts as down, so gateway work waits for its first passing probe)."""
    state = load(state_path)
    if not needs_check(issues, live_locks, now, log_age, jobs_active):
        return state["ok"], "gateway not checked (no gateway work waiting)"
    ok = probe(checkout)
    if ok is None:
        return state["ok"], "gateway probe unavailable in the dispatcher checkout (not counted as a failure)"
    state, send = record(state, ok)
    note = "gateway probe " + ("passed" if ok else "failed (%d in a row)" % state["fails"])
    if send:
        try:
            notify("Gateway login needed", "IB Gateway has not answered a history request 3 times in a row.")
            note += "; owner notified"
        except Exception as e:  # stays pending: the next failed check tries again
            state["notified"] = False
            note += f"; notification failed ({type(e).__name__}: {e})"
    save(state_path, state)
    return ok, note
