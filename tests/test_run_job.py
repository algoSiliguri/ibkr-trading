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
        "    print(json.dumps({'state': 'open', 'labels': [{'name': 'ready-for-agent'}], 'issue_dependencies_summary': {'blocked_by': 0}}))\n"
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
    state, created = run_job.start_job(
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

    # Start job with Gateway up, wait for exit 0, then flip Gateway offline BEFORE completion tick!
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

    # Subsequent ticks never duplicate the handoff.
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

    # Extra tick does not report stuck again.
    run_job.tick_all(
        state_dir=state_dir,
        now=NOW + 10,
        probe_fn=lambda _cwd: True,
        eligibility_fn=lambda _r, _i: (True, "ok"),
        stuck_fn=lambda st: stuck_calls.append(st["issue"]) or "stuck",
    )
    assert stuck_calls == [205]
    assert run_job.job_status(state_dir)["jobs"][0]["status"] == "stuck"


def test_launchd_plist_renders_valid_tick_command(tmp_path):
    from scripts import run_job

    plist = run_job.launchd_plist(state_dir=tmp_path / "state", interval=120)
    assert "<string>com.algosiliguri.ibkr-run-job</string>" in plist
    assert "<string>tick</string>" in plist
    assert "<integer>120</integer>" in plist
