"""status.json (written by the dispatcher) and the SwiftBar plugin that reads it."""

import importlib.util
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import scripts.dispatch as dispatch
from scripts.dispatch import PR

pytestmark = pytest.mark.allow_exec("ps", "caffeinate")  # lock checks ask `ps`; caffeinate -w exits with its pid

spec = importlib.util.spec_from_file_location("plugin", Path(dispatch.__file__).parent / "ibkr_status.30s.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)

NOW = 1_800_000_000.0
LSTART = "Sun Dec  6 10:00:00 2026"


def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path / "wt")
    monkeypatch.setattr(dispatch, "read_open_issues", lambda: [])
    (tmp_path / "logs").mkdir()
    (tmp_path / "wt" / ".locks").mkdir(parents=True)


def a_pr(**kw):
    base = dict(number=30, issue=20, branch="20-x", labels={"merge-ready"}, ci="passed", codex=("success", "ok"),
                requested=True, rounds=1, tried_head=False, locked=False, conflicted=False)
    return PR(**{**base, **kw})


def lock(tmp_path, issue=20, **kw):
    lk = {"pid": 4242, "lstart": LSTART, "issue": issue, "started": NOW - 23 * 60, "task": "Build issue #20: x.",
          "log": str(tmp_path / "run.log"), "marker": 9, "token": "fp"}
    return {**lk, **kw}


def read_status(tmp_path):
    return json.loads((tmp_path / "logs" / "status.json").read_text())


# --- status.json ------------------------------------------------------------------------------

def test_a_good_tick_writes_runs_prs_and_flags(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    (tmp_path / "wt" / ".locks" / "20.json").write_text(json.dumps(lock(tmp_path)))
    monkeypatch.setattr(dispatch, "lock_alive", lambda lk: True)
    status = {"runs": [dispatch.run_facts(lock(tmp_path))], "halt": None, "gateway": True,
              "prs": [dispatch.pr_facts(a_pr()), dispatch.pr_facts(a_pr(number=31, labels={"needs-owner"}, conflicted=True,
                                                                          ci="failed", codex=("failure", "x")))]}
    dispatch.write_status(status)
    s = read_status(tmp_path)
    assert datetime.fromisoformat(s["updated_at"]).tzinfo is not None
    assert s["gateway"] is True and s["halt"] is None and s["error"] is None
    assert set(s["runs"][0]) == {"issue", "task", "started", "log", "pid", "lstart"}  # no token fingerprint, no marker
    ready, bad = s["prs"]
    assert (ready["number"], ready["issue"], ready["ci"], ready["codex"], ready["rounds"]) == (30, 20, "passed", "success", 1)
    assert ready["merge_ready"] and not ready["needs_owner"] and not ready["conflict"]
    assert bad["needs_owner"] and bad["conflict"] and bad["ci"] == "failed" and bad["codex"] == "failure"
    assert not list((tmp_path / "logs").glob("*.tmp"))


def test_failed_tick_keeps_live_runs_and_last_prs_and_adds_error(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    dispatch.write_status({"runs": [], "halt": None, "gateway": True, "prs": [dispatch.pr_facts(a_pr())]})
    (tmp_path / "wt" / ".locks" / "20.json").write_text(json.dumps(lock(tmp_path)))
    monkeypatch.setattr(dispatch, "lock_alive", lambda lk: True)

    def boom(*a, **k):
        raise RuntimeError("gh: could not resolve host")
    monkeypatch.setattr(dispatch, "read_github", boom)
    monkeypatch.setattr(dispatch, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(dispatch, "HALT", tmp_path / "logs" / "HALTED")
    monkeypatch.setattr(dispatch, "sweep_locks", lambda notes, dry: {20: lock(tmp_path)})
    dispatch.main()
    s = read_status(tmp_path)
    assert "could not resolve host" in s["error"]
    assert [r["issue"] for r in s["runs"]] == [20]            # the run does not look idle
    assert [p["number"] for p in s["prs"]] == [30]            # last known snapshot


def test_failure_before_the_sweep_still_lists_runs_from_the_lock_files(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    (tmp_path / "wt" / ".locks" / "20.json").write_text(json.dumps(lock(tmp_path)))
    monkeypatch.setattr(dispatch, "lock_alive", lambda lk: True)
    monkeypatch.setattr(dispatch, "sweep_locks", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    dispatch.main()
    s = read_status(tmp_path)
    assert s["error"] == "OSError: disk" and [r["issue"] for r in s["runs"]] == [20]


def test_dry_run_writes_no_status(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch, "sweep_locks", lambda *a: {})
    monkeypatch.setattr(dispatch, "read_github", lambda live: ([], []))
    monkeypatch.setattr(dispatch, "add_depths", lambda i: None)
    monkeypatch.setattr(dispatch, "gateway_ok", lambda *a: False)
    monkeypatch.setattr(dispatch, "read_token", lambda: "t")
    dispatch.main(dry_run=True)
    assert not (tmp_path / "logs" / "status.json").exists()
    dispatch.main()
    s = read_status(tmp_path)
    assert s["runs"] == [] and s["prs"] == [] and s["gateway"] is False and s["error"] is None


# --- stream-json logs --------------------------------------------------------------------------

def tool(name, **inp):
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})


def test_auth_failure_is_detected_in_a_stream_json_log(tmp_path):
    log = tmp_path / "run.log"
    log.write_text(tool("Read", file_path="x") + "\n"
                   + json.dumps({"type": "result", "subtype": "success", "is_error": True,
                                 "result": "Failed to authenticate. API Error: 401 authentication_error"}) + "\n")
    assert dispatch.auth_failed(str(log))
    log.write_text(tool("Read", file_path="x") + "\n" + json.dumps({"type": "result", "is_error": False, "result": "done"}) + "\n")
    assert not dispatch.auth_failed(str(log))


def test_claude_is_started_with_stream_json(tmp_path, monkeypatch):
    from tests.test_dispatch import fake_claude, wait_for_exit  # noqa
    fake_claude(tmp_path, monkeypatch)
    dispatch.start_claude(20, "Build issue #20.", tmp_path, "sk-ant-oat01-TESTTOKEN")
    wait_for_exit(tmp_path)
    argv = (tmp_path / "argv").read_text().split()
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv


# --- plugin ------------------------------------------------------------------------------------

def status_doc(tmp_path, runs=(), updated=NOW - 30, **kw):
    doc = {"updated_at": datetime.fromtimestamp(updated, timezone.utc).isoformat(), "halt": None, "gateway": True,
           "error": None, "runs": list(runs), "prs": [dispatch.pr_facts(a_pr())]}
    return {**doc, **kw}


def run_facts(tmp_path, **kw):
    return dispatch.run_facts(lock(tmp_path, **kw))


def alive_same(pid):
    return LSTART


def alive_dead(pid):
    return None


def test_idle_is_safe_to_close(tmp_path):
    out = plugin.render(status_doc(tmp_path), NOW, alive_same)
    assert out.splitlines()[0] == "○ idle"
    assert "PR #30 (#20) · merge-ready | href=https://github.com/algoSiliguri/ibkr-trading/pull/30" in out


def test_active_run_shows_issue_kind_elapsed_phase_and_last_activity(tmp_path):
    log = tmp_path / "run.log"
    log.write_text(tool("Read", file_path="a") + "\n" + tool("Bash", command="uv run pytest -q") + "\n")
    import os
    os.utime(log, (NOW - 12, NOW - 12))
    out = plugin.render(status_doc(tmp_path, runs=[run_facts(tmp_path)]), NOW, alive_same)
    assert out.splitlines()[0] == "● #20 build · 23m · pytest · 12s ago"


def test_phase_comes_from_the_last_tool_event(tmp_path):
    ev = lambda *e: [json.loads(x) for x in e]
    assert plugin.phase_of(ev(tool("Grep", pattern="x"))) == "reading"
    assert plugin.phase_of(ev(tool("Edit", file_path="x"))) == "editing"
    assert plugin.phase_of(ev(tool("Bash", command="codex review --base main"))) == "codex review"
    assert plugin.phase_of(ev(tool("Bash", command="git push"))) == "git-gh"
    assert plugin.phase_of(ev(tool("Bash", command="gh pr create"))) == "git-gh"
    assert plugin.phase_of(ev(tool("Read", file_path="x"), tool("Edit", file_path="x"))) == "editing"
    assert plugin.phase_of([]) == "thinking"


def test_fix_task_is_shown_as_fix(tmp_path):
    (tmp_path / "run.log").write_text(tool("Edit", file_path="x") + "\n")
    out = plugin.render(status_doc(tmp_path, runs=[run_facts(tmp_path, task="Fix PR #30 (branch x)")]), NOW, alive_same)
    assert out.startswith("● #20 fix · 23m · editing")


def test_finished_run_with_a_stale_lock_is_not_active(tmp_path):
    (tmp_path / "run.log").write_text(tool("Edit", file_path="x") + "\n")
    runs = [run_facts(tmp_path)]
    assert plugin.render(status_doc(tmp_path, runs=runs), NOW, alive_dead).startswith("○ idle")  # dead pid
    (tmp_path / "run.log").write_text(tool("Edit", file_path="x") + "\n" + json.dumps({"type": "result", "result": "ok"}) + "\n")
    assert plugin.render(status_doc(tmp_path, runs=runs), NOW, alive_same).startswith("○ idle")  # result event
    assert plugin.render(status_doc(tmp_path, runs=runs), NOW, lambda pid: "other start").startswith("○ idle")  # pid reused


def test_stale_status_warns(tmp_path):
    out = plugin.render(status_doc(tmp_path, updated=NOW - 11 * 60), NOW, alive_same)
    assert out.splitlines()[0] == "⚠ stale"


def test_error_status_shows_the_error_and_a_live_run(tmp_path):
    (tmp_path / "run.log").write_text(tool("Edit", file_path="x") + "\n")
    doc = status_doc(tmp_path, runs=[run_facts(tmp_path)], error="CalledProcessError: gh failed")
    out = plugin.render(doc, NOW, alive_same)
    assert out.splitlines()[0].startswith("⚠ error ● #20 build")
    assert "Error: CalledProcessError: gh failed" in out


def test_missing_status_file(tmp_path):
    assert plugin.render(None, NOW).startswith("⚠ no status")


def test_a_run_started_by_this_tick_is_listed(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch, "lock_alive", lambda lk: True)
    monkeypatch.setattr(dispatch, "sweep_locks", lambda *a: {})
    monkeypatch.setattr(dispatch, "read_github", lambda live: ([], []))
    monkeypatch.setattr(dispatch, "add_depths", lambda i: None)
    monkeypatch.setattr(dispatch, "gateway_ok", lambda *a: True)
    monkeypatch.setattr(dispatch, "read_token", lambda: "t")
    monkeypatch.setattr(dispatch, "decide", lambda *a: [("build", 20, "x")])

    def start(*a):
        (tmp_path / "wt" / ".locks" / "20.json").write_text(json.dumps(lock(tmp_path)))
        return "started"
    monkeypatch.setattr(dispatch, "act", start)
    dispatch.main()
    assert [r["issue"] for r in read_status(tmp_path)["runs"]] == [20]


def test_a_cleared_halt_stays_cleared_after_a_later_failure(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    dispatch.write_status({"halt": "HALTED: x", "gateway": True, "prs": []})
    dispatch.write_status({"halt": None}, error="boom")
    assert read_status(tmp_path)["halt"] is None


def test_status_is_published_by_rename_so_readers_never_see_a_partial_file(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    dispatch.write_status({"gateway": True, "prs": []})
    seen = {}
    real = dispatch.os.replace

    def spy(src, dst):
        seen["old"] = json.loads(Path(dst).read_text())          # still the complete old snapshot
        seen["new"] = json.loads(Path(src).read_text())          # complete new one waiting to be renamed
        real(src, dst)
    monkeypatch.setattr(dispatch.os, "replace", spy)
    dispatch.write_status({"gateway": False, "prs": []})
    assert seen["old"]["gateway"] is True and seen["new"]["gateway"] is False


def test_a_successful_run_that_quoted_an_auth_message_does_not_halt(tmp_path):
    log = tmp_path / "run.log"
    log.write_text(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result",
                   "content": 'exit_message="Failed to authenticate: OAuth session expired"'}]}}) + "\n"
                   + json.dumps({"type": "result", "is_error": False, "result": "done"}) + "\n")
    assert not dispatch.auth_failed(str(log))


def test_a_dead_process_with_no_recorded_start_time_is_not_active(tmp_path):
    (tmp_path / "run.log").write_text(tool("Edit", file_path="x") + "\n")
    out = plugin.render(status_doc(tmp_path, runs=[run_facts(tmp_path, lstart=None)]), NOW, alive_dead)
    assert out.startswith("○ idle")


def test_stale_status_does_not_claim_it_is_safe_to_close(tmp_path):
    out = plugin.render(status_doc(tmp_path, updated=NOW - 11 * 60), NOW, alive_same)
    assert "Safe to close" not in out and "Unknown whether" in out
