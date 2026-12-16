"""Tests for the standalone managed data-job runner (scripts/run_job.py)."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.allow_exec("sh", "ps")

ALLOW = {
    "daily-bars": {
        "command": [sys.executable, "-c", "print('ok')"],
        "args": [],
        "end_date_flag": "--end",
    },
    "sleep-job": {
        "command": [
            sys.executable,
            "-c",
            "import time; print('started', flush=True); time.sleep(0.15); print('finished', flush=True)",
        ],
        "args": [],
    },
    "slow-job": {
        "command": [
            sys.executable,
            "-c",
            "import time; print('tick1', flush=True); time.sleep(30)",
        ],
        "args": [],
    },
    "crash-job": {
        "command": [sys.executable, "-c", "import sys; print('boom', flush=True); sys.exit(2)"],
        "args": [],
    },
}
NOW = 1_800_000_000.0


def _wait_until(predicate, timeout=10.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(step)
    raise AssertionError("condition not met before timeout")


def test_start_pins_allowlisted_command_and_restart_reuses_original_parameters(tmp_path):
    from scripts import run_job

    state_dir = tmp_path / "state"
    s1, started = run_job.start_job(
        issue=106,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        repo="algoSiliguri/ibkr-trading",
        allowlist=ALLOW,
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    assert started is True
    assert s1["issue"] == 106
    assert s1["target"] == "daily-bars"
    assert s1["argv"][-2:] == ["--end", "2026-12-04"]
    assert s1["status"] == "new"

    # Restarting/re-identifying the same job days later preserves original pinned argv.
    s2, started_again = run_job.start_job(
        issue=106,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        repo="algoSiliguri/ibkr-trading",
        allowlist=ALLOW,
        end_date="2026-12-10",
        now=NOW + 6 * 86400,
        spawn_supervisor=False,
    )
    assert started_again is False
    assert s2["argv"] == s1["argv"]
    assert s2["started"] == s1["started"]

    with pytest.raises(KeyError):
        run_job.start_job(
            issue=107,
            target="not-allowlisted",
            cwd=tmp_path,
            state_dir=state_dir,
            allowlist=ALLOW,
            spawn_supervisor=False,
        )

    with pytest.raises(ValueError):
        run_job.start_job(
            issue=106,
            target="sleep-job",
            cwd=tmp_path,
            state_dir=state_dir,
            allowlist=ALLOW,
            spawn_supervisor=False,
        )


def test_relative_state_dir_resolves_to_absolute_path(tmp_path, monkeypatch):
    from scripts import run_job

    monkeypatch.chdir(tmp_path)
    state, _ = run_job.start_job(
        issue=108,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=Path("rel-state"),
        allowlist=ALLOW,
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    assert Path(state["cwd"]).is_absolute()
    assert run_job.job_status(Path("rel-state"))["state_dir"] == str((tmp_path / "rel-state").resolve())


def test_default_eligibility_requires_run_ticket_and_matching_target(monkeypatch):
    from scripts import run_job

    payload = {}
    monkeypatch.setattr(run_job, "_gh_json", lambda *a: payload["val"])

    payload["val"] = {
        "state": "open",
        "title": "Build ticket",
        "body": "## Acceptance criteria\n- [ ] AC1: something\n",
        "labels": [{"name": "ready-for-agent"}],
        "issue_dependencies_summary": {"blocked_by": 0},
    }
    ok, reason = run_job.default_eligibility("o/r", 10, expected_target="daily-bars")
    assert ok is False and "needs-gateway" in reason

    payload["val"] = {
        "state": "open",
        "title": "Run daily bars",
        "body": "Run target: other-target\n",
        "labels": [{"name": "ready-for-agent"}, {"name": "needs-gateway"}],
        "issue_dependencies_summary": {"blocked_by": 0},
    }
    ok, reason = run_job.default_eligibility("o/r", 10, expected_target="daily-bars")
    assert ok is False and "other-target" in reason

    payload["val"]["body"] = "Run target: daily-bars\n"
    ok, _ = run_job.default_eligibility("o/r", 10, expected_target="daily-bars")
    assert ok is True


def test_supervisor_drives_ticks_after_start_without_manual_polling(tmp_path, monkeypatch):
    from scripts import run_job

    repo_dir = tmp_path / "repo"
    (repo_dir / "barstore").mkdir(parents=True)
    (repo_dir / "barstore" / "gateway_probe.py").write_text("# stub probe\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh_log = tmp_path / "gh_calls.jsonl"
    (bin_dir / "uv").write_text("#!/bin/sh\necho ok\n")
    (bin_dir / "uv").chmod(0o755)
    (bin_dir / "gh").write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" - "$@" <<\'PY\'\n'
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(gh_log)!r})\n"
        "args = sys.argv[1:]\n"
        "with log.open('a') as f:\n"
        "    f.write(json.dumps(args) + '\\n')\n"
        "if args[:2] == ['api', 'repos/algoSiliguri/ibkr-trading/issues/106']:\n"
        "    print(json.dumps({'state': 'open', 'title': 'Run daily bars', 'body': 'Run target: daily-bars\\n', 'labels': [{'name': 'ready-for-agent'}, {'name': 'needs-gateway'}], 'issue_dependencies_summary': {'blocked_by': 0}}))\n"
        "elif any('comments' in a for a in args) and '-f' not in args:\n"
        "    print('[[]]')\n"
        "elif any('comments' in a for a in args) and '-f' in args:\n"
        "    print(json.dumps({'id': 9001, 'html_url': 'https://example.test/comment/9001'}))\n"
        "PY\n"
    )
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

    state_dir = tmp_path / "state"
    allow_file = tmp_path / "allow.json"
    allow_file.write_text(
        json.dumps(
            {
                "daily-bars": {
                    "command": [sys.executable, "-c", "print('saved-output-line')"],
                    "args": [],
                    "end_date_flag": "--end",
                }
            }
        )
    )
    monkeypatch.setattr(run_job, "ALLOWLIST_PATH", allow_file)

    # Start spawns a real detached `supervise` process; zero manual tick calls follow.
    _, created = run_job.start_job(
        issue=106,
        target="daily-bars",
        cwd=repo_dir,
        state_dir=state_dir,
        repo="algoSiliguri/ibkr-trading",
        end_date="2026-12-04",
        interval=0.05,
        spawn_supervisor=True,
    )
    assert created is True

    def done_and_supervisor_exited():
        snap = run_job.job_status(state_dir)
        jobs = snap["jobs"]
        if len(jobs) == 1 and jobs[0]["status"] == "done" and jobs[0]["handoff_done"] and not snap["supervisor"]["alive"]:
            return snap
        return None

    snap = _wait_until(done_and_supervisor_exited, timeout=10.0)
    assert snap["jobs"][0]["handoff_ref"] == "https://example.test/comment/9001"
    calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
    posts = [c for c in calls if any(a.startswith("body=") for a in c)]
    assert len(posts) == 1
    assert "saved-output-line" in " ".join(posts[0])
    assert "--end 2026-12-04" in " ".join(posts[0])


def test_pause_and_resume_on_gateway_down_and_up_reuses_pinned_args(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    s, _ = run_job.start_job(
        issue=201,
        target="sleep-job",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        now=NOW,
        spawn_supervisor=False,
    )
    pinned_argv = list(s["argv"])
    gw_up = True
    handoffs = []

    res1 = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: gw_up,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st["argv"], txt)) or "ref-1",
    )
    assert res1["gateway_ok"] is True
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "running"

    # Gateway drops: job pauses cleanly with 0 retries spent.
    gw_up = False
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: gw_up,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st["argv"], txt)) or "ref-1",
    )
    snap_down = run_job.job_status(state_dir)["jobs"][0]
    assert snap_down["status"] == "paused"
    assert snap_down["retries"] == 0

    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "201.json")))

    # While Gateway stays down, job stays paused.
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: gw_up,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st["argv"], txt)) or "ref-1",
    )
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "paused"

    # Gateway recovers: job resumes with identical pinned argv and completes.
    gw_up = True
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 4,
        probe_fn=lambda _cwd: gw_up,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st["argv"], txt)) or "ref-1",
    )
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "running"
    assert run_job.job_status(state_dir)["jobs"][0]["argv"] == pinned_argv

    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "201.json")))
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 5,
        probe_fn=lambda _cwd: gw_up,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st["argv"], txt)) or "ref-1",
    )
    final_job = run_job.job_status(state_dir)["jobs"][0]
    assert final_job["status"] == "done"
    assert final_job["retries"] == 0
    assert final_job["handoff_done"] is True
    assert len(handoffs) == 1
    assert handoffs[0][0] == pinned_argv


def test_loss_of_eligibility_stops_job_and_never_resumes(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=202,
        target="slow-job",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        now=NOW,
        spawn_supervisor=False,
    )
    eligible = True

    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (eligible, "ok" if eligible else "issue closed"),
    )
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "running"

    # Eligibility lost while job is alive: stop it and never resume even if eligible becomes True again.
    eligible = False
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (eligible, "ok" if eligible else "issue closed"),
    )
    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "202.json")))
    stopped = run_job.job_status(state_dir)["jobs"][0]
    assert stopped["status"] == "stopped"
    assert stopped["ineligible_reason"] == "issue closed"

    eligible = True
    res = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (eligible, "ok"),
    )
    assert res["active"] == 0
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "stopped"


def test_serializes_concurrent_gateway_jobs_one_at_a_time(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(issue=301, target="sleep-job", cwd=tmp_path, state_dir=state_dir, allowlist=ALLOW, now=NOW, spawn_supervisor=False)
    run_job.start_job(issue=302, target="sleep-job", cwd=tmp_path, state_dir=state_dir, allowlist=ALLOW, now=NOW, spawn_supervisor=False)

    res = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    assert res["active"] == 2
    snap = {j["issue"]: j for j in run_job.job_status(state_dir)["jobs"]}
    assert snap[301]["status"] == "running"
    assert snap[302]["status"] == "new"

    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "301.json")))
    handoffs = []
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, _txt: handoffs.append(st["issue"]) or f"ref-{st['issue']}",
    )
    snap2 = {j["issue"]: j for j in run_job.job_status(state_dir)["jobs"]}
    assert snap2[301]["status"] == "done" and handoffs == [301]
    assert snap2[302]["status"] == "running"

    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "302.json")))
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, _txt: handoffs.append(st["issue"]) or f"ref-{st['issue']}",
    )
    assert handoffs == [301, 302]


def test_transient_github_error_holds_job_and_keeps_supervisor_alive(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=303,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )

    # First tick: transient GitHub failure on eligibility fails closed (does NOT start) and keeps active=1.
    res1 = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "gh")),
    )
    assert res1["active"] == 1
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "new"

    # Second tick: eligibility recovers and job runs; handoff fails transiently on tick 3, succeeds on tick 4.
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    _wait_until(lambda: run_executor.read_exit(state_dir / "jobs" / "303.json") == 0)

    calls = {"n": 0}

    def flaky_handoff(_st, _txt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise subprocess.CalledProcessError(1, "gh")
        return "comment-ok"

    res3 = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=flaky_handoff,
    )
    assert res3["active"] == 1
    assert run_job.job_status(state_dir)["jobs"][0]["handoff_done"] is False

    res4 = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 4,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=flaky_handoff,
    )
    assert res4["active"] == 0
    assert run_job.job_status(state_dir)["jobs"][0]["handoff_ref"] == "comment-ok"


def test_stalled_stuck_job_completes_sigkill_after_grace_period(tmp_path, monkeypatch):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_executor.save(
        state_dir / "jobs" / "304.json",
        {
            "issue": 304,
            "target": "slow-job",
            "argv": ["echo"],
            "status": "stuck",
            "retries": 2,
            "started": NOW,
            "pid": 424242,
            "lstart": "fake",
            "log": str(tmp_path / "304.log"),
            "exit": None,
            "progress": NOW,
            "stopped_at": NOW,
            "cwd": str(tmp_path),
            "repo": "o/r",
            "handoff_done": False,
            "handoff_ref": None,
            "reported_stuck": True,
            "ineligible_reason": None,
        },
    )
    alive_flag = {"alive": True}
    killed = []
    monkeypatch.setattr(run_executor, "is_alive", lambda _st: alive_flag["alive"])

    res = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + run_executor.KILL_GRACE_S + 5,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        kill_fn=lambda st: (killed.append(st["pid"]), alive_flag.update(alive=False)),
    )
    assert killed == [424242]
    assert res["active"] == 0


def test_gateway_notification_failure_leaves_notified_false(tmp_path):
    from scripts import gateway_health, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=305,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )

    def fail_notify(_t, _m):
        raise RuntimeError("notification unavailable")

    for i in range(gateway_health.NOTIFY_AFTER):
        run_job.tick_all(
            state_dir=state_dir,
            now=NOW + i + 1,
            probe_fn=lambda _cwd: False,
            eligibility_fn=lambda _r, _i: (True, "ok"),
            notify_fn=fail_notify,
        )
    assert run_job.job_status(state_dir)["gateway"]["notified"] is False

    sent = []
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 10,
        probe_fn=lambda _cwd: False,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        notify_fn=lambda t, m: sent.append((t, m)),
    )
    assert len(sent) == 1
    assert run_job.job_status(state_dir)["gateway"]["notified"] is True


def test_active_job_status_reports_supervisor_gateway_and_jobs(tmp_path, capsys):
    from scripts import run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=203,
        target="slow-job",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        now=NOW,
        spawn_supervisor=False,
    )
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    try:
        rc = run_job.main(["status", "--state-dir", str(state_dir), "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["active_jobs"] == [203]
        assert payload["gateway"]["ok"] is True
        assert payload["jobs"][0]["issue"] == 203
        assert payload["jobs"][0]["status"] == "running"
        assert payload["jobs"][0]["alive"] is True

        rc_txt = run_job.main(["status", "--state-dir", str(state_dir)])
        assert rc_txt == 0
        txt = capsys.readouterr().out
        assert "#203 [slow-job] status=running alive=True" in txt
    finally:
        st = json.loads((state_dir / "jobs" / "203.json").read_text())
        if st.get("pid"):
            try:
                os.killpg(st["pid"], 9)
            except ProcessLookupError:
                pass


def test_completion_produces_exactly_one_github_handoff_even_with_gateway_offline(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=204,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist={
            "daily-bars": {
                "command": [sys.executable, "-c", "print('bar-summary-complete')"],
                "args": [],
                "end_date_flag": "--end",
            }
        },
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    handoffs = []

    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st, txt)) or "comment-1",
    )
    _wait_until(lambda: run_executor.read_exit(state_dir / "jobs" / "204.json") == 0)

    res = run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: False,  # Gateway is now offline!
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st, txt)) or "comment-1",
    )
    assert res["gateway_ok"] is False
    assert res["active"] == 0
    assert len(handoffs) == 1
    assert "bar-summary-complete" in handoffs[0][1]

    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: False,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, txt: handoffs.append((st, txt)) or "comment-2",
    )
    assert len(handoffs) == 1
    assert run_job.job_status(state_dir)["jobs"][0]["handoff_ref"] == "comment-1"


def test_stuck_job_reported_once(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=205,
        target="crash-job",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        now=NOW,
        spawn_supervisor=False,
    )
    stuck_calls = []

    for step_idx in range(6):
        run_job.tick_all(
            state_dir=state_dir,
            now=NOW + step_idx + 1,
            probe_fn=lambda _cwd: True,
            eligibility_fn=lambda _r, _i: (True, "ok"),
            stuck_fn=lambda st: stuck_calls.append(st["issue"]) or "stuck",
        )
        st = run_executor.load(state_dir / "jobs" / "205.json")
        if st["status"] == "stuck" and st["reported_stuck"]:
            break
        _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "205.json")))

    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 10,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        stuck_fn=lambda st: stuck_calls.append(st["issue"]) or "stuck",
    )
    assert stuck_calls == [205]
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "stuck"


def test_launchd_plist_renders_valid_tick_command_and_path(tmp_path):
    from scripts import run_job

    plist = run_job.launchd_plist(state_dir=tmp_path / "state", interval=120)
    assert "<string>com.algosiliguri.ibkr-run-job</string>" in plist
    assert "<string>tick</string>" in plist
    assert "<integer>120</integer>" in plist
    assert "/opt/homebrew/bin:" in plist


def test_gateway_outage_pauses_running_job_even_when_eligibility_check_fails(tmp_path):
    from scripts import run_executor, run_job

    state_dir = tmp_path / "state"
    run_job.start_job(
        issue=306,
        target="slow-job",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        now=NOW,
        spawn_supervisor=False,
    )
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "running"

    # Gateway drops AND GitHub eligibility check fails: running job must still pause with 0 retries spent.
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 2,
        probe_fn=lambda _cwd: False,
        eligibility_fn=lambda _r, _i: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "gh")),
    )
    _wait_until(lambda: not run_executor.is_alive(run_executor.load(state_dir / "jobs" / "306.json")))
    paused = run_job.job_status(state_dir)["jobs"][0]
    assert paused["status"] == "paused"
    assert paused["retries"] == 0

    # When Gateway recovers while GitHub eligibility still fails, relaunch stays blocked (fail-closed).
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 3,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "gh")),
    )
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "paused"


def test_default_handoff_rechecks_marker_after_ambiguous_post_failure(tmp_path, monkeypatch):
    from scripts import run_job

    stored_comments = []
    post_attempts = {"n": 0}
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[0] != "gh":
            return real_run(cmd, *args, **kwargs)
        if "-f" in cmd:
            post_attempts["n"] += 1
            body = next(a[5:] for a in cmd if a.startswith("body="))
            stored_comments.append({"id": 77, "html_url": "https://example.test/comment/77", "body": body})
            raise subprocess.CalledProcessError(1, cmd, stderr="connection reset after accept")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([stored_comments]), stderr="")

    monkeypatch.setattr(run_job.subprocess, "run", fake_run)
    log_file = tmp_path / "job.log"
    log_file.write_text("line1\nline2\n")
    state = {"issue": 307, "repo": "o/r", "target": "daily-bars", "argv": ["cmd"], "log": str(log_file)}

    ref = run_job.default_handoff(state, log_file.read_text(), attempts=3, sleep_fn=lambda _s: None)
    assert ref == "https://example.test/comment/77"
    assert post_attempts["n"] == 1


def test_supervisor_releases_lock_atomically_under_register_lock(tmp_path, monkeypatch):
    import fcntl
    from scripts import run_job

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sup_path = run_job._supervisor_path(state_dir)
    run_job.run_executor.save(sup_path, {"pid": os.getpid(), "lstart": "fake", "interval": 0.1})

    real_flock = fcntl.flock
    observed_while_reg_held = []

    def spy_flock(fd, op):
        res = real_flock(fd, op)
        # When .supervisor.lock is unlocked on exit, verify supervisor.json is gone and .register.lock is still held.
        if hasattr(fd, "name") and fd.name.endswith(".supervisor.lock") and (op & fcntl.LOCK_UN):
            with open(state_dir / ".register.lock", "a+") as probe:
                try:
                    real_flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    reg_held = False
                    real_flock(probe, fcntl.LOCK_UN)
                except BlockingIOError:
                    reg_held = True
            observed_while_reg_held.append((sup_path.exists(), reg_held))
        return res

    monkeypatch.setattr(run_job.fcntl, "flock", spy_flock)
    # 1) Idle exit path
    res = run_job.supervise(
        state_dir=state_dir,
        interval=0.01,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    assert res["already_running"] is False
    assert observed_while_reg_held == [(False, True)]

    # 2) max_ticks exit path also releases .supervisor.lock atomically under .register.lock
    observed_while_reg_held.clear()
    run_job.run_executor.save(sup_path, {"pid": os.getpid(), "lstart": "fake", "interval": 0.1})
    run_job.supervise(
        state_dir=state_dir,
        interval=0.01,
        max_ticks=1,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
    )
    assert observed_while_reg_held == [(False, True)]

    # 3) Replacement supervisor can immediately take ownership and drive a newly registered job.
    run_job.start_job(
        issue=308,
        target="daily-bars",
        cwd=tmp_path,
        state_dir=state_dir,
        allowlist=ALLOW,
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    handoffs = []
    res2 = run_job.supervise(
        state_dir=state_dir,
        interval=0.05,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        handoff_fn=lambda st, _t: handoffs.append(st["issue"]) or "ref-308",
    )
    assert res2["already_running"] is False
    assert handoffs == [308]


def test_send_notification_uses_terminal_notifier_or_osascript_and_raises_on_error(monkeypatch):
    from scripts import run_job

    seen = []

    def ok_run(cmd, capture_output, text, timeout):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_job.shutil, "which", lambda _name: "/usr/local/bin/terminal-notifier")
    monkeypatch.setattr(run_job.subprocess, "run", ok_run)
    run_job._send_notification("Gateway login", "Login needed", group="gw")
    assert seen[-1][:5] == ["/usr/local/bin/terminal-notifier", "-title", "Gateway login", "-message", "Login needed"]

    monkeypatch.setattr(run_job.shutil, "which", lambda _name: None)
    monkeypatch.setattr(run_job.os, "access", lambda _p, _m: False)
    run_job._send_notification('Title "x"', "Msg \\ y")
    assert seen[-1][0] == "osascript"

    def fail_run(cmd, capture_output, text, timeout):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="failed")

    monkeypatch.setattr(run_job.subprocess, "run", fail_run)
    with pytest.raises(RuntimeError, match="exited 1"):
        run_job._send_notification("Title", "Msg")



def test_committed_allowlist_resolves_etf_daily_bars_with_pinned_end_date(tmp_path):
    from scripts import run_job

    state, started = run_job.start_job(
        issue=174,
        target="etf-daily-bars",
        cwd=tmp_path,
        state_dir=tmp_path / "state",
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    assert started is True
    assert state["argv"] == [
        "uv", "run", "python", "-m", "barstore.etf_daily_run",
        "--port", "4002", "--end", "2026-12-04",
    ]


def test_committed_allowlist_keeps_daily_bars_unchanged_beside_etf_daily_bars():
    """#174 AC1: adding etf-daily-bars leaves the existing daily-bars target exactly as it was."""
    import json
    from pathlib import Path

    allow = json.loads((Path(__file__).resolve().parent.parent / "scripts" / "run_allowlist.json").read_text())
    assert set(allow) == {"daily-bars", "etf-daily-bars", "cross-asset-inventory", "cross-asset-daily-bars"}
    assert allow["daily-bars"] == {
        "command": ["uv", "run", "python", "-m", "barstore.daily_run"],
        "args": ["--port", "4002"],
        "end_date_flag": "--end",
    }
    assert allow["etf-daily-bars"] == {
        "command": ["uv", "run", "python", "-m", "barstore.etf_daily_run"],
        "args": ["--port", "4002"],
        "end_date_flag": "--end",
    }


def test_committed_allowlist_resolves_cross_asset_daily_bars_with_pinned_end_date(tmp_path):
    from scripts import run_job

    state, started = run_job.start_job(
        issue=216,
        target="cross-asset-daily-bars",
        cwd=tmp_path,
        state_dir=tmp_path / "state",
        end_date="2026-12-04",
        now=NOW,
        spawn_supervisor=False,
    )
    assert started is True
    assert state["argv"] == [
        "uv", "run", "python", "-m", "barstore.cross_asset_daily_run",
        "--port", "4002", "--end", "2026-12-04",
    ]
