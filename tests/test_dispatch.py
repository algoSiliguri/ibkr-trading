"""The 5-minute dispatcher wakes Claude only for actionable work, from GitHub state alone."""

import subprocess
import sys

from scripts.dispatch import PR, Issue, ci_state, decide, depths, fix_rounds, lock_alive, slug

GREEN = [{"name": "test", "status": "completed", "conclusion": "success"}]
RED = [{"name": "test", "status": "completed", "conclusion": "failure"}]
RUNNING = [{"name": "test", "status": "in_progress", "conclusion": None}]


def pr(**kw):
    base = dict(number=30, issue=20, branch="20-signals", labels=set(), ci="passed",
                codex=("success", "clean"), requested=True, rounds=0, locked=False)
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


def test_fix_rounds_count_distinct_failing_heads_before_this_one():
    runs = [{"name": "check", "head_sha": "a", "conclusion": "failure"},
            {"name": "check", "head_sha": "a", "conclusion": "failure"},  # push and pull_request runs
            {"name": "check", "head_sha": "b", "conclusion": "success"},
            {"name": "check", "head_sha": "head", "conclusion": "failure"}]
    codex = [{"commit_sha": "b", "has_unresolved_findings": True},
             {"commit_sha": "c", "has_unresolved_findings": False}]
    assert fix_rounds(runs, codex, head="head") == 2  # a (CI) and b (Codex); the current head isn't fixed yet


# --- When not to wake Claude ---------------------------------------------------------------

def test_no_wake_while_ci_runs():
    assert kinds(decide([pr(ci="running", codex=("failure", "x"))], [], True, 0)) == [("idle", None)]


def test_no_wake_while_codex_has_not_answered_the_latest_request():
    assert kinds(decide([pr(codex=("pending", "stale"), requested=True)], [], True, 0)) == [("idle", None)]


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


def test_branch_slug():
    assert slug(8, "Backfill two years with pacing and resume") == "8-backfill-two-years-with"


# --- Locks hold a PID, not a timeout ---------------------------------------------------------

def test_dead_pid_lock_is_not_alive(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert not lock_alive(p.pid, "python")


def test_live_pid_lock_is_alive_only_for_the_expected_program():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        assert lock_alive(p.pid, "python")
        assert not lock_alive(p.pid, "claude")  # a reused PID running something else doesn't hold the lock
    finally:
        p.kill()
        p.wait()
