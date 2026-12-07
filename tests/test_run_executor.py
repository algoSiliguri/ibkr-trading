"""Run executor (#113): allowlisted background jobs, pinned arguments, pause/resume, retries, hand-off."""

import json
import time

import pytest

import scripts.dispatch as dispatch
import scripts.gateway_health as gh
from scripts import run_executor as rx
from scripts.dispatch import Issue, decide

pytestmark = pytest.mark.allow_exec("sh", "ps")  # jobs are real detached sh processes; liveness asks ps (test guard, #118)

ALLOW = {"daily-bars": {"command": ["uv", "run", "python", "-m", "barstore.daily_run"], "args": ["--port", "4002"]},
         "dated": {"command": ["echo"], "args": ["x"], "end_date_flag": "--end"}}
NOW = 1_800_000_000.0


def running(**kw):
    return {**rx.pin(5, "daily-bars", ALLOW, NOW), "status": "running", "pid": 2**22 + 12345, **kw}


def step(state, alive=False, exit_code=None, log_age=None, gateway_ok=True):
    return rx.step(state, alive=alive, exit_code=exit_code, log_age=log_age, gateway_ok=gateway_ok, now=NOW)


def issue(**kw):
    base = dict(number=5, labels={"ready-for-agent", "needs-gateway"}, blocked_by=0, has_pr=False, locked=False,
                run_target="daily-bars")
    return Issue(**{**base, **kw})


# AC1
def test_pin_uses_only_the_committed_command_and_args():
    assert rx.pin(5, "daily-bars", ALLOW, NOW)["argv"] == ALLOW["daily-bars"]["command"] + ["--port", "4002"]


def test_a_target_not_in_the_allowlist_never_starts():
    with pytest.raises(KeyError):
        rx.pin(5, "rm -rf ~; daily-bars", ALLOW, NOW)


def test_the_committed_allowlist_has_the_daily_bars_target_with_fixed_args():
    from scripts import door_check
    assert door_check.load_allowlist()["daily-bars"]["args"] == ["--port", "4002"]


def test_issue_text_is_only_a_name_lookup():
    from scripts import door_check
    assert door_check.run_target("Run target: `daily-bars`\n--port 1 ; rm -rf /") == "daily-bars"


# AC2
def test_a_run_ticket_starts_a_job_not_a_build_and_holds_no_slot():
    acts = decide([], [issue()], True, 2, 0)  # both Claude slots busy
    assert [(a[0], a[1]) for a in acts] == [("start_job", 5)]


def test_a_run_ticket_is_never_built_by_claude_before_its_job_is_done():
    for job in ("running", "paused", "retry", "stuck"):
        assert decide([], [issue(job=job)], True, 0, 1)[0][0] == "idle"


def test_one_job_at_a_time_and_only_with_gateway_up():
    assert decide([], [issue()], True, 0, 1)[0][0] == "idle"
    assert decide([], [issue()], False, 0, 0)[0][0] == "idle"


def test_a_finished_job_hands_off_to_a_short_claude_build():
    assert [(a[0], a[1]) for a in decide([], [issue(job="done")], True, 0, 0)] == [("build", 5)]


def test_job_is_detached_and_records_exit(tmp_path):
    state = {**rx.pin(5, "daily-bars", ALLOW, NOW), "argv": ["python3", "-c", "print('hi')"]}
    sp = tmp_path / "5.json"
    new = rx.spawn(state, sp, tmp_path / "logs", tmp_path)
    for _ in range(50):
        if rx.read_exit(sp) is not None:
            break
        time.sleep(0.1)
    assert rx.read_exit(sp) == 0
    assert "hi" in open(new["log"]).read()
    assert new["pid"] != __import__("os").getpid()


# AC3
def test_end_date_is_pinned_once_and_resumes_reuse_it(tmp_path):
    state = rx.pin(5, "dated", ALLOW, NOW)
    date = state["argv"][-1]
    sp = tmp_path / "5.json"
    rx.save(sp, {**state, "status": "paused"})
    seen = []
    rx.tick(sp, tmp_path, tmp_path, True, now=NOW + 86400 * 3, spawn_fn=lambda s, *a: seen.append(s["argv"]) or {**s, "status": "running"})
    assert seen == [state["argv"]] and seen[0][-1] == date
    assert date == "2027-01-15"  # NOW in New York, not the later resume day


# AC4
def test_unhealthy_gateway_pauses_without_spending_a_retry():
    s, action = step(running(), alive=True, gateway_ok=False)
    assert (s["status"], action, s["retries"]) == ("paused", "stop", 0)


def test_a_crash_while_gateway_is_down_is_a_pause_not_a_retry():
    s, action = step(running(), exit_code=1, gateway_ok=False)
    assert (s["status"], s["retries"]) == ("paused", 0)


def test_paused_job_resumes_when_the_check_passes_and_waits_otherwise():
    p = running(status="paused")
    assert step(p, gateway_ok=False)[1] == "none"
    s, action = step(p, gateway_ok=True)
    assert action == "start" and s["retries"] == 0


# AC5
def test_a_crash_with_a_healthy_gateway_spends_a_retry_and_restarts():
    s, action = step(running(), exit_code=1)
    assert (s["status"], s["retries"]) == ("retry", 1)
    assert step(s)[1] == "start"


def test_no_exit_status_counts_as_a_crash():
    assert step(running(), exit_code=None)[0]["retries"] == 1


def test_no_progress_with_a_healthy_gateway_stops_the_job_and_spends_a_retry():
    s, action = step(running(), alive=True, log_age=rx.STALL_SECONDS + 1)
    assert (action, s["retries"], s["status"]) == ("stop", 1, "retry")


def test_quiet_log_while_gateway_is_down_spends_nothing():
    s, _ = step(running(), alive=True, log_age=rx.STALL_SECONDS + 1, gateway_ok=False)
    assert s["retries"] == 0


def test_second_spent_retry_makes_it_stuck():
    s, _ = step(running(retries=1), exit_code=2)
    assert s["status"] == "stuck" and step(s)[1] == "none"


def test_clean_exit_is_done():
    assert step(running(), exit_code=0)[0]["status"] == "done"


def test_stuck_job_labels_the_ticket_once(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "JOBS", tmp_path)
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(rx, "is_alive", lambda st: False)  # pid 1 is real: never let a test signal it
    rx.save(tmp_path / "5.json", running(status="stuck", retries=2, log="l"))
    calls = []
    monkeypatch.setattr(dispatch, "gh_write", lambda *a: calls.append(a))
    monkeypatch.setattr(dispatch, "worktree_for", lambda *a: tmp_path)
    dispatch.manage_jobs(True, [], False)
    dispatch.manage_jobs(True, [], False)
    edits = [c for c in calls if c[0] == "issue" and c[1] == "edit"]
    assert len(edits) == 1 and "stuck" in edits[0] and "ready-for-agent" in edits[0]


# gateway checked every tick while a job exists
def test_a_job_forces_the_gateway_check():
    assert gh.needs_check([], {}, 0, lambda l: None) is False
    assert gh.needs_check([], {}, 0, lambda l: None, jobs_active=True) is True


def test_state_file_round_trip(tmp_path):
    rx.save(tmp_path / "a.json", running())
    assert json.loads((tmp_path / "a.json").read_text())["argv"][-1] == "4002"


# Codex review fixes
def test_installed_dispatcher_imports_under_system_python_and_installer_copies_the_executor(tmp_path):
    import shutil, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for f in ("dispatch.py", "review_currency.py", "hub.py", "notify.py", "gateway_health.py", "run_executor.py",
              "door_check.py", "run_allowlist.json"):
        shutil.copy(root / "scripts" / f, tmp_path / f)
    r = subprocess.run(["/usr/bin/python3", "-c", "import sys; sys.path.insert(0, '.'); import dispatch"],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "run_executor.py" in (root / "scripts" / "install_dispatcher.sh").read_text()


def test_committed_daily_bars_target_pins_the_given_last_closed_session():
    from scripts import door_check
    s = rx.pin(5, "daily-bars", door_check.load_allowlist(), NOW, end_date="2026-12-04")
    assert s["argv"][-2:] == ["--end", "2026-12-04"] and s["argv"][-4:-2] == ["--port", "4002"]


def test_a_stopped_job_keeps_its_slot_until_the_group_exits():
    stopping = running(status="retry")
    s, action = step(stopping, alive=True)
    assert (s["status"], action) == ("retry", "none")  # not reset to running, not restarted over a live group


def test_stall_timer_counts_from_the_launch(tmp_path):
    log = tmp_path / "l"
    log.write_text("x")
    import os
    os.utime(log, (NOW - 10 * rx.STALL_SECONDS,) * 2)  # old log, appended by a fresh attempt
    assert rx.log_age({"log": str(log), "progress": NOW - 5}, NOW) == 5


def test_a_job_whose_ticket_is_no_longer_ready_is_stopped_and_not_resumed(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "JOBS", tmp_path)
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    rx.save(tmp_path / "5.json", running(status="paused"))
    ticks = []
    monkeypatch.setattr(rx, "tick", lambda *a, **k: ticks.append(a))
    dispatch.manage_jobs(True, [], False, eligible=set())
    assert ticks == []


def test_handoff_runs_while_gateway_is_down():
    assert decide([], [issue(job="done")], False, 0, 0)[0][:2] == ("build", 5)


def test_run_target_line_in_an_agent_ticket_is_not_a_run():
    from scripts import door_check
    assert door_check.issue_type("t", "Type: agent\nRun target: daily-bars") == "agent"


def test_stuck_job_with_a_surviving_group_keeps_its_slot_and_is_escalated(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "JOBS", tmp_path)
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch.run_executor, "is_alive", lambda st: True)
    rx.save(tmp_path / "5.json", running(status="stuck", retries=2, log="l", reported=True))
    ticks = []
    monkeypatch.setattr(dispatch.run_executor, "tick", lambda f, *a, **k: (ticks.append(f), (rx.load(f), "n"))[1])
    monkeypatch.setattr(dispatch, "worktree_for", lambda *a: tmp_path)
    assert dispatch.manage_jobs(True, [], False) == 1 and len(ticks) == 1


def test_a_recycled_pid_is_not_the_job(monkeypatch):
    """Codex P1 on #126: a pid reused by an unrelated process-group leader must not count as the job (or be killed).
    While a process group lives its id is never reused as a pid, so a different start time means the group is gone."""
    monkeypatch.setattr(rx, "started_at", lambda pid: "Mon Dec  7 20:00:00 2026")
    monkeypatch.setattr(rx.os, "killpg", lambda pid, sig: None)  # the unrelated group answers signal 0
    assert not rx.is_alive({"pid": 4242, "lstart": "Mon Dec  7 15:03:04 2026"})


def test_a_group_outliving_its_wrapper_is_still_alive(monkeypatch):
    monkeypatch.setattr(rx, "started_at", lambda pid: None)  # wrapper gone, pid unused
    monkeypatch.setattr(rx.os, "killpg", lambda pid, sig: None)  # a child is left in the group
    assert rx.is_alive({"pid": 4242, "lstart": "Mon Dec  7 15:03:04 2026"})
