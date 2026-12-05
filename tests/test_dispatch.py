"""The 5-minute dispatcher wakes Claude only for actionable work, from GitHub state alone."""

import json
import subprocess
import sys
import time

import scripts.dispatch as dispatch
from scripts.dispatch import PR, Issue, ci_state, decide, depths, fix_markers, lock_alive, slug, started_at, sweep_locks

GREEN = [{"name": "test", "status": "completed", "conclusion": "success"}]
RED = [{"name": "test", "status": "completed", "conclusion": "failure"}]
RUNNING = [{"name": "test", "status": "in_progress", "conclusion": None}]


def pr(**kw):
    base = dict(number=30, issue=20, branch="20-signals", labels=set(), ci="passed",
                codex=("success", "clean"), requested=True, rounds=0, tried_head=False, locked=False)
    return PR(**{**base, **kw})


def issue(**kw):
    base = dict(number=20, labels={"ready-for-agent"}, blocked_by=0, has_pr=False, locked=False, depth=0)
    return Issue(**{**base, **kw})


def kinds(actions):
    return [(a[0], a[1]) for a in actions]


# --- CI and Codex state -------------------------------------------------------------------

def test_ci_state_from_head_check_runs():
    assert ci_state([]) == "none"
    assert ci_state(GREEN) == "passed"
    assert ci_state(GREEN + RUNNING) == "running"
    assert ci_state(GREEN + RED) == "failed"


def test_fix_rounds_are_the_dispatchers_marker_comments():
    me, bot = {"login": "algoSiliguri"}, {"login": "chatgpt-codex-connector[bot]"}
    comments = [{"user": me, "body": "<!-- dispatch-fix aaa -->\nDispatcher: started ..."},
                {"user": me, "body": "@codex review"},
                {"user": bot, "body": "<!-- dispatch-fix fake -->"},  # only the owner account's markers count
                {"user": me, "body": "<!-- dispatch-fix bbb -->\nDispatcher: started ..."}]
    assert fix_markers(comments, head="ccc") == (2, False)
    assert fix_markers(comments, head="bbb") == (2, True)


# --- When not to wake Claude ---------------------------------------------------------------

def test_no_wake_while_ci_runs():
    assert kinds(decide([pr(ci="running", codex=("failure", "x"))], [], True, 0)) == [("idle", None)]


def test_no_wake_while_codex_has_not_answered_the_latest_request():
    assert kinds(decide([pr(codex=("pending", "stale"), requested=True)], [], True, 0)) == [("idle", None)]


def test_red_ci_still_waits_for_codex_so_one_run_fixes_both():
    assert kinds(decide([pr(ci="failed", codex=("pending", "x"), requested=True)], [], True, 0)) == [("idle", None)]
    assert kinds(decide([pr(ci="failed", codex=("pending", "x"), requested=False)], [], True, 0)) == [
        ("request_review", 30)]


def test_no_wake_for_merge_ready_or_needs_owner_prs():
    for label in ("merge-ready", "needs-owner"):
        assert kinds(decide([pr(ci="failed", labels={label})], [], True, 0)) == [("idle", None)]


def test_no_wake_for_a_pr_whose_worktree_is_running():
    assert kinds(decide([pr(ci="failed", locked=True)], [], True, 1)) == [("idle", None)]


def test_missing_review_request_is_posted_without_claude():
    assert kinds(decide([pr(codex=("pending", "stale"), requested=False)], [], True, 0)) == [("request_review", 30)]


# --- Fix rounds and the circuit breaker ----------------------------------------------------

def test_failed_ci_on_head_wakes_a_fix():
    assert kinds(decide([pr(ci="failed")], [], True, 0)) == [("fix", 30)]


def test_codex_findings_on_head_wake_a_fix():
    assert kinds(decide([pr(codex=("failure", "findings"))], [], True, 0)) == [("fix", 30)]


def test_a_fix_run_that_left_the_head_unchanged_stops_with_needs_owner():
    assert kinds(decide([pr(ci="failed", tried_head=True)], [], True, 0)) == [("needs_owner", 30)]


def test_third_round_done_stops_with_needs_owner():
    assert kinds(decide([pr(ci="failed", rounds=2)], [], True, 0)) == [("fix", 30)]
    assert kinds(decide([pr(ci="failed", rounds=3)], [], True, 0)) == [("needs_owner", 30)]


def test_fix_comes_before_a_new_build():
    acts = decide([pr(ci="failed")], [issue(number=8)], True, 0)
    assert kinds(acts) == [("fix", 30)]


# --- Picking a ticket ----------------------------------------------------------------------

def test_longest_downstream_chain_first_then_oldest():
    issues = [issue(number=8, depth=1), issue(number=20, depth=5), issue(number=21, depth=5)]
    assert kinds(decide([], issues, True, 0)) == [("build", 20)]


def test_blocked_labelled_or_taken_issues_are_skipped():
    issues = [issue(number=15, blocked_by=1), issue(number=16, labels={"ready-for-agent", "needs-owner"}),
              issue(number=17, has_pr=True), issue(number=18, locked=True), issue(number=19, labels=set())]
    assert kinds(decide([], issues, True, 0)) == [("idle", None)]


def test_gateway_ticket_waits_for_port_4002():
    gw = issue(number=8, labels={"ready-for-agent", "needs-gateway"}, depth=9)
    assert kinds(decide([], [gw, issue(number=20, depth=1)], False, 0)) == [("build", 20)]
    assert kinds(decide([], [gw, issue(number=20, depth=1)], True, 0)) == [("build", 8)]


def test_at_most_two_active_prs_or_runs():
    two = [pr(number=30, labels={"merge-ready"}), pr(number=31, issue=8, labels={"merge-ready"})]
    assert kinds(decide(two, [issue()], True, 0)) == [("idle", None)]
    assert kinds(decide([two[0]], [issue()], True, 1)) == [("idle", None)]  # one PR + one live build
    assert kinds(decide([two[0]], [issue()], True, 0)) == [("build", 20)]


def test_never_more_than_two_claude_runs():
    assert kinds(decide([pr(ci="failed")], [], True, 2)) == [("idle", None)]


def test_depths_follow_blocking_edges_among_open_issues():
    blocking = {20: [15], 15: [16], 16: [17], 17: [18], 18: [19], 8: [19], 19: []}
    d = depths(blocking)
    assert (d[20], d[8], d[19]) == (5, 1, 0)


def test_ticket_whose_builds_never_opened_a_pr_stops_with_needs_owner():
    assert kinds(decide([], [issue(builds=1)], True, 0)) == [("build", 20)]
    assert kinds(decide([], [issue(builds=2)], True, 0)) == [("issue_needs_owner", 20)]


def test_branch_slug():
    assert slug(8, "Backfill two years with pacing and resume") == "8-backfill-two-years-with"


# --- Locks hold a PID and its start time, not a timeout ------------------------------------------

def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)


def test_lock_is_alive_only_for_the_same_process():
    p = sleeper()
    try:
        assert lock_alive({"pid": p.pid, "lstart": started_at(p.pid)})
        assert not lock_alive({"pid": p.pid, "lstart": "Thu Jan  1 00:00:00 1970"})  # PID reused by another process
    finally:
        p.kill()
        p.wait()
    assert not lock_alive({"pid": p.pid, "lstart": "anything"})


def write_lock(folder, issue, pid, lstart, started):
    (folder / ".locks").mkdir(exist_ok=True)
    (folder / ".locks" / f"{issue}.json").write_text(
        json.dumps({"pid": pid, "lstart": lstart, "issue": issue, "started": started, "task": ""}))


def test_sweep_frees_a_dead_run_and_keeps_a_live_one(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    live = sleeper()
    try:
        write_lock(tmp_path, 8, dead.pid, "gone", time.time())
        write_lock(tmp_path, 20, live.pid, started_at(live.pid), time.time())
        notes = []
        assert set(sweep_locks(notes)) == {20}
        assert not (tmp_path / ".locks" / "8.json").exists() and (tmp_path / ".locks" / "20.json").exists()
        assert notes == ["run for #8 ended"]
    finally:
        live.kill()
        live.wait()


def test_overdue_run_is_signalled_but_keeps_its_lock_until_it_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        write_lock(tmp_path, 20, p.pid, started_at(p.pid), time.time() - dispatch.RUN_LIMIT_S - 1)
        notes = []
        assert set(sweep_locks(notes)) == {20}  # still occupied this tick
        assert notes == ["run for #20 over 90 min: sent SIGTERM"]
        assert p.wait(timeout=5) == -15
        assert set(sweep_locks([])) == set()    # freed once it has exited
    finally:
        if p.poll() is None:
            p.kill()


def test_dry_run_sweep_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        write_lock(tmp_path, 8, 999999, "gone", time.time())
        write_lock(tmp_path, 20, p.pid, started_at(p.pid), time.time() - dispatch.RUN_LIMIT_S - 1)
        sweep_locks([], dry_run=True)
        assert (tmp_path / ".locks" / "8.json").exists()
        assert p.poll() is None  # not signalled
    finally:
        p.kill()
        p.wait()


def test_live_locks_reach_the_scheduler_as_occupied_worktrees(tmp_path, monkeypatch):
    """A worktree with a live run is skipped; a ticket whose run ended is picked again."""
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        write_lock(tmp_path, 20, p.pid, started_at(p.pid), time.time())
        live = sweep_locks([])
        issues = [issue(number=20, depth=5, locked=20 in live), issue(number=8, depth=1, locked=8 in live)]
        assert kinds(decide([], issues, True, len(live))) == [("build", 8)]
    finally:
        p.kill()
        p.wait()
