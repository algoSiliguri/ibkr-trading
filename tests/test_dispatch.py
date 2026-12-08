"""The 5-minute dispatcher wakes Claude only for actionable work, from GitHub state alone."""

import json
import os
import plistlib
from pathlib import Path
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.allow_exec("ps", "caffeinate")  # lock checks ask `ps` about real pids; caffeinate -w exits with its pid

import scripts.dispatch as dispatch
from scripts.dispatch import PR, Issue, ci_state, decide, depths, fix_markers, lock_alive, slug, started_at, sweep_locks

GREEN = [{"name": "test", "status": "completed", "conclusion": "success"}]
RED = [{"name": "test", "status": "completed", "conclusion": "failure"}]
RUNNING = [{"name": "test", "status": "in_progress", "conclusion": None}]


def pr(**kw):
    base = dict(number=30, issue=20, branch="20-signals", labels=set(), ci="passed",
                codex=("success", "clean"), requested=True, rounds=0, tried_head=False, locked=False, conflicted=False)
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


def test_a_fix_run_that_left_the_head_unchanged_makes_the_pr_stuck():
    assert kinds(decide([pr(ci="failed", tried_head=True)], [], True, 0)) == [("stuck", 30)]


def test_second_round_done_makes_the_pr_stuck_not_needs_owner():
    assert kinds(decide([pr(ci="failed", rounds=1)], [], True, 0)) == [("fix", 30)]
    assert kinds(decide([pr(ci="failed", rounds=2)], [], True, 0)) == [("stuck", 30)]
    assert kinds(decide([pr(ci="failed", rounds=2, labels={"stuck"})], [], True, 0)) == [("idle", None)]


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


def test_ticket_whose_builds_never_opened_a_pr_becomes_stuck():
    assert kinds(decide([], [issue(builds=1)], True, 0)) == [("build", 20)]
    assert kinds(decide([], [issue(builds=2)], True, 0)) == [("issue_stuck", 20)]
    assert kinds(decide([], [issue(builds=2, labels={"ready-for-agent", "stuck"})], True, 0)) == [("idle", None)]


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


def write_lock(folder, issue, pid, lstart, started, awake_s=None):
    (folder / ".locks").mkdir(exist_ok=True)
    (folder / ".locks" / f"{issue}.json").write_text(
        json.dumps({"pid": pid, "lstart": lstart, "issue": issue, "started": started, "task": "", "last_seen": time.time(),
                    "awake_s": time.time() - started if awake_s is None else awake_s}))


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


# --- Token, halt and launch path ---------------------------------------------------------------

TOKEN = "sk-ant-oat01-TESTTOKEN"


def fake_claude(tmp_path, monkeypatch, exit_message=""):
    """A `claude` on PATH that records its arguments and whether it got the token from its environment."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/argv"\n'
        f'[ "$CLAUDE_CODE_OAUTH_TOKEN" = "{TOKEN}" ] && echo yes > "{tmp_path}/env_ok"\n'
        f'echo "{exit_message}"\n')
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path / "wt")
    monkeypatch.setattr(dispatch, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(dispatch, "HALT", tmp_path / "logs" / "HALTED")
    (tmp_path / "wt").mkdir()
    (tmp_path / "logs").mkdir()


def wait_for_exit(tmp_path):
    lock = json.loads((tmp_path / "wt" / ".locks" / "20.json").read_text())
    for _ in range(100):
        if not lock_alive(lock):
            return lock
        time.sleep(0.05)
    raise AssertionError("fake claude did not exit")


def test_runs_use_sonnet(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, exit_message="done")
    dispatch.start_claude(20, "Build issue #20.", tmp_path, TOKEN)
    wait_for_exit(tmp_path)
    argv = (tmp_path / "argv").read_text().split()
    assert argv[argv.index("--model") + 1] == "sonnet"


def test_token_reaches_claude_only_through_its_environment(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, exit_message="done")
    dispatch.start_claude(20, "Build issue #20.", tmp_path, TOKEN)
    lock = wait_for_exit(tmp_path)
    assert (tmp_path / "env_ok").read_text().strip() == "yes"
    assert TOKEN not in (tmp_path / "argv").read_text()
    assert "--permission-mode" in (tmp_path / "argv").read_text()
    assert TOKEN not in (tmp_path / "wt" / ".locks" / "20.json").read_text()
    assert TOKEN not in Path(lock["log"]).read_text()


def test_auth_failure_trips_the_halt_and_withdraws_the_attempt_marker(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, exit_message="Failed to authenticate: OAuth session expired")
    monkeypatch.setattr(dispatch, "read_token", lambda: TOKEN)
    deleted = []
    monkeypatch.setattr(dispatch, "gh_write", lambda *a: deleted.append(a))
    dispatch.start_claude(20, "Build issue #20.", tmp_path, TOKEN, marker=555)
    wait_for_exit(tmp_path)
    notes = []
    assert sweep_locks(notes) == {}
    assert dispatch.HALT.exists() and TOKEN not in dispatch.HALT.read_text()
    assert any("AUTH FAILURE" in n for n in notes)
    assert deleted == [("api", "-X", "DELETE", "repos/algoSiliguri/ibkr-trading/issues/comments/555")]


def test_halt_holds_runs_until_a_different_token_is_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "HALT", tmp_path / "HALTED")
    monkeypatch.setattr(dispatch, "read_token", lambda: TOKEN)
    assert dispatch.halt_reason(None, []).startswith("no token")
    assert dispatch.halt_reason(TOKEN, []) is None
    dispatch.trip_halt("run for #20 failed to authenticate")
    assert dispatch.halt_reason(TOKEN, []).startswith("HALTED")       # same token: still halted
    notes = []
    assert dispatch.halt_reason(TOKEN + "new", notes) is None          # re-auth: halt clears itself
    assert notes == ["new token found: halt cleared"] and not dispatch.HALT.exists()


def test_held_runs_still_let_github_only_actions_through():
    actions = [("request_review", 31, ""), ("fix", 30, "CI failed")]
    rest, notes = dispatch.hold_claude_runs(actions, "HALTED: x")
    assert rest == [("request_review", 31, "")]
    assert notes == ["held fix #30: HALTED: x"]
    assert dispatch.hold_claude_runs([("build", 20, "")], "no token")[0] == [("idle", None, "")]


@pytest.mark.allow_exec("sh")  # runs the installer script against stub tools
def test_installer_writes_a_launchd_job_without_secrets(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "launchctl").write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/launchctl.calls"\n')
    (bin_dir / "launchctl").chmod(0o755)
    (bin_dir / "terminal-notifier").write_text("#!/bin/sh\n")  # present, so brew never runs
    (bin_dir / "terminal-notifier").chmod(0o755)
    (bin_dir / "defaults").write_text("#!/bin/sh\nexit 1\n")  # no real SwiftBar preferences
    (bin_dir / "defaults").chmod(0o755)
    script = Path(dispatch.__file__).parent / "install_dispatcher.sh"
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin", "IBKR_SKIP_SWIFTBAR": "1"}
    subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
    plist = tmp_path / "Library/LaunchAgents/com.algosiliguri.ibkr-dispatcher.plist"
    job = plistlib.loads(plist.read_bytes())  # parses only if well-formed; works off macOS too
    assert job["StartInterval"] == 300 and job["ProgramArguments"][0] == "/usr/bin/python3"
    text = plist.read_text()
    assert "<integer>300</integer>" in text and "/usr/bin/python3" in text
    assert f"{tmp_path}/Developer/ibkr-data" in text  # runs never look under ~/Documents
    assert "TOKEN" not in text.upper()
    installed = tmp_path / "Library/Application Support/ibkr-dispatcher"
    assert {f.name for f in installed.iterdir()} >= {"dispatch.py", "review_currency.py", "dispatch_prompt.md"}
    assert "bootstrap" in (tmp_path / "launchctl.calls").read_text()


def _swiftbar_env(tmp_path, configured=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    read = f'echo "{configured}"' if configured else "exit 1"
    stubs = {
        "launchctl": "exit 0",
        "terminal-notifier": "exit 0",
        "brew": f'echo "brew $@" >> "{calls}"',
        "open": f'echo "open $@" >> "{calls}"',
        "defaults": f'if [ "$1" = read ]; then {read}; else echo "defaults $@" >> "{calls}"; fi',
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    script = Path(dispatch.__file__).parent / "install_dispatcher.sh"
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    return script, env, calls


@pytest.mark.allow_exec("sh")  # runs the installer script against stub tools
def test_installer_installs_the_menu_bar_plugin_in_the_default_dir(tmp_path):
    script, env, calls = _swiftbar_env(tmp_path)
    subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
    plugin = tmp_path / "Library/Application Support/SwiftBar/Plugins/ibkr_status.30s.py"
    assert plugin.is_file() and os.access(plugin, os.X_OK)
    assert "brew install --cask swiftbar" in calls.read_text()  # mocked; real brew never runs


@pytest.mark.allow_exec("sh")  # runs the installer script against stub tools
def test_installer_uses_and_uninstall_removes_the_configured_plugin_dir(tmp_path):
    custom = tmp_path / "my plugins"
    script, env, _ = _swiftbar_env(tmp_path, configured=custom)
    subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
    plugin = custom / "ibkr_status.30s.py"
    assert plugin.is_file() and os.access(plugin, os.X_OK)
    assert not (tmp_path / "Library/Application Support/SwiftBar/Plugins/ibkr_status.30s.py").exists()
    subprocess.run(["sh", str(script), "uninstall"], env=env, check=True, capture_output=True)
    assert not plugin.exists()


# --- Worktrees resume existing work and never reset it ---------------------------------------

def repo_with_origin(tmp_path, monkeypatch):
    """origin has main and a pushed 8-backfill-pacing branch; CHECKOUT is a clone of it."""
    run = lambda *a, cwd=tmp_path: subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    run("git", "init", "-q", "-b", "main", "seed")
    seed = tmp_path / "seed"
    run("git", "commit", "-q", "--allow-empty", "-m", "base", cwd=seed)
    run("git", "checkout", "-q", "-b", "8-backfill-pacing", cwd=seed)
    run("git", "commit", "-q", "--allow-empty", "-m", "pushed work", cwd=seed)
    pushed = run("git", "rev-parse", "HEAD", cwd=seed).strip()
    run("git", "checkout", "-q", "main", cwd=seed)
    run("git", "clone", "-q", "--bare", str(seed), "origin.git")
    run("git", "clone", "-q", str(tmp_path / "origin.git"), "checkout")
    monkeypatch.setattr(dispatch, "CHECKOUT", tmp_path / "checkout")
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path / "wt")
    return run, pushed


def test_build_resumes_a_pushed_branch_for_the_issue(tmp_path, monkeypatch):
    run, pushed = repo_with_origin(tmp_path, monkeypatch)
    path = dispatch.worktree_for(8, None, "Backfill two years with pacing and resume")
    assert path.name == "8-backfill-pacing"
    assert run("git", "rev-parse", "HEAD", cwd=path).strip() == pushed


def test_build_without_earlier_work_starts_from_main(tmp_path, monkeypatch):
    run, _ = repo_with_origin(tmp_path, monkeypatch)
    path = dispatch.worktree_for(20, None, "Signals: opening range, breakout")
    assert path.name == "20-signals-opening-range-breakout"
    assert run("git", "rev-parse", "HEAD", cwd=path) == run("git", "rev-parse", "origin/main", cwd=tmp_path / "checkout")


def test_existing_local_branch_is_reused_not_reset(tmp_path, monkeypatch):
    run, pushed = repo_with_origin(tmp_path, monkeypatch)
    co = tmp_path / "checkout"
    run("git", "branch", "8-backfill-pacing", "origin/8-backfill-pacing", cwd=co)
    run("git", "worktree", "add", "-q", str(tmp_path / "tmpwt"), "8-backfill-pacing", cwd=co)
    run("git", "commit", "-q", "--allow-empty", "-m", "unpublished", cwd=tmp_path / "tmpwt")
    local = run("git", "rev-parse", "HEAD", cwd=tmp_path / "tmpwt").strip()
    run("git", "worktree", "remove", str(tmp_path / "tmpwt"), cwd=co)
    path = dispatch.worktree_for(30, "8-backfill-pacing", "")
    assert run("git", "rev-parse", "HEAD", cwd=path).strip() == local != pushed


def test_build_resumes_a_local_only_branch_without_a_worktree(tmp_path, monkeypatch):
    run, _ = repo_with_origin(tmp_path, monkeypatch)
    co = tmp_path / "checkout"
    run("git", "branch", "20-signals-wip", "origin/main", cwd=co)
    path = dispatch.worktree_for(20, None, "Signals: opening range, breakout")
    assert path.name == "20-signals-wip"


def test_auth_halt_records_the_failed_runs_token_not_a_newer_one(tmp_path, monkeypatch):
    """A run that started with an old token fails after the owner saved a new one: the new token keeps working."""
    fake_claude(tmp_path, monkeypatch, exit_message="Failed to authenticate: OAuth session expired")
    monkeypatch.setattr(dispatch, "gh_write", lambda *a: None)
    dispatch.start_claude(20, "Build issue #20.", tmp_path, TOKEN)
    wait_for_exit(tmp_path)
    monkeypatch.setattr(dispatch, "read_token", lambda: TOKEN + "new")  # owner re-authed before the sweep
    sweep_locks([])
    assert dispatch.halt_reason(TOKEN + "new", []) is None


# --- Which review request belongs to the head ------------------------------------------------

ME, BOT = {"login": "algoSiliguri"}, {"login": "chatgpt-codex-connector[bot]"}


def test_request_posted_right_after_the_push_counts_even_before_ci_starts():
    comments = [{"user": ME, "body": "@codex review", "created_at": "2026-12-05T12:00:05Z"}]
    assert dispatch.review_requested(comments, [], head_committed="2026-12-05T12:00:00Z")


def test_request_already_answered_by_codex_does_not_count_for_a_newer_head():
    """Commit made before the old request but pushed after Codex answered it: the head still needs a request."""
    comments = [{"user": ME, "body": "@codex review", "created_at": "2026-12-05T12:10:00Z"},
                {"user": BOT, "body": "<!-- codex-review-receipt:v1 -->\nDidn't find any major issues",
                 "created_at": "2026-12-05T12:12:00Z"}]
    assert not dispatch.review_requested(comments, [], head_committed="2026-12-05T12:05:00Z")
    reviews = [{"user": BOT, "body": "<!-- codex-review-receipt:v1 -->", "submitted_at": "2026-12-05T12:12:00Z"}]
    assert not dispatch.review_requested(comments[:1], reviews, head_committed="2026-12-05T12:05:00Z")


def test_only_the_owners_requests_count():
    comments = [{"user": {"login": "github-actions[bot]"}, "body": "@codex review", "created_at": "2026-12-05T12:01Z"}]
    assert not dispatch.review_requested(comments, [], head_committed="2026-12-05T12:00:00Z")


# --- Merge conflicts with main -------------------------------------------------------------------

def test_conflict_with_main_is_fix_work_even_on_a_merge_ready_pr():
    acts = decide([pr(conflicted=True, labels={"merge-ready"})], [], True, 0)
    assert acts == [("fix", 30, "conflicts with main; fix round 1 of 2")]


def test_conflict_fix_waits_for_nothing_but_a_free_worktree_and_respects_the_stop():
    assert kinds(decide([pr(conflicted=True, ci="running", codex=("pending", "x"))], [], True, 0)) == [("fix", 30)]
    assert kinds(decide([pr(conflicted=True, locked=True)], [], True, 1)) == [("idle", None)]
    assert kinds(decide([pr(conflicted=True, labels={"needs-owner"})], [], True, 0)) == [("idle", None)]
    assert kinds(decide([pr(conflicted=True, tried_head=True)], [], True, 0)) == [("stuck", 30)]
    assert kinds(decide([pr(conflicted=True, rounds=2)], [], True, 0)) == [("stuck", 30)]


def test_fix_prompt_says_merge_main_never_rebase():
    text = dispatch.PROMPT.read_text()
    assert "merge origin/main" in text and "never rebase" in text


# --- Housekeeping: finished specs and unlabelled issues ------------------------------------

def gh_issue(number, labels=(), total=0, completed=0):
    return {"number": number, "labels": [{"name": l} for l in labels],
            "sub_issues_summary": {"total": total, "completed": completed, "percent_completed": 0}}


def test_spec_with_all_sub_issues_closed_is_closed_and_one_with_an_open_one_is_not():
    issues = [gh_issue(42, total=4, completed=4), gh_issue(5, total=3, completed=2)]
    assert dispatch.housekeeping(issues) == [("close_spec", 42)]


def test_unlabelled_plain_issue_is_flagged_but_labelled_issues_and_specs_are_left_alone():
    issues = [gh_issue(59), gh_issue(61, ["ready-for-agent"]), gh_issue(62, ["needs-owner"]),
              gh_issue(63, ["blocked"]), gh_issue(64, ["verification-change"]), gh_issue(5, total=3, completed=1)]
    assert dispatch.housekeeping(issues) == [("flag_unlabelled", 59), ("flag_unlabelled", 64)]  # #104: no triage label


class FakeGitHub:
    """Recorded-shape GitHub: open issues, sub-issues and comments, mutated by the dispatcher's writes."""

    def __init__(self, monkeypatch):
        self.issues = {42: gh_issue(42, ["ready-for-agent"], 2, 2), 59: gh_issue(59), 5: gh_issue(5, [], 2, 1)}
        self.subs = {42: [{"number": 43, "state": "closed"}, {"number": 44, "state": "closed"}],
                     5: [{"number": 6, "state": "closed"}, {"number": 7, "state": "open"}]}
        self.comments = {}
        self.calls = []
        monkeypatch.setattr(dispatch, "gh_write", self.write)
        monkeypatch.setattr(dispatch, "pages", self.pages)
        monkeypatch.setattr(dispatch, "read_open_issues", lambda: list(self.issues.values()))

    def pages(self, path, key=None):
        n = int(path.split("/issues/")[1].split("/")[0].split("?")[0])
        return self.subs[n] if "/sub_issues" in path else self.comments.get(n, [])

    def write(self, *a):
        self.calls.append(a)
        n = int(a[2])
        if a[:2] == ("issue", "comment"):
            self.comments.setdefault(n, []).append({"user": {"login": dispatch.OWNER}, "body": a[a.index("--body") + 1]})
        elif a[:2] == ("issue", "close"):
            del self.issues[n]
        elif a[:2] == ("issue", "edit"):
            self.issues[n]["labels"].append({"name": a[a.index("--add-label") + 1]})


def run_tick(monkeypatch, gh):
    monkeypatch.setattr(dispatch, "sweep_locks", lambda *a: {})
    monkeypatch.setattr(dispatch, "read_github", lambda live: (
        [], [Issue(42, {"ready-for-agent"}, 0, False, False)] if 42 in gh.issues else []))  # closed issues aren't listed
    monkeypatch.setattr(dispatch, "add_depths", lambda i: None)
    monkeypatch.setattr(dispatch, "gateway_ok", lambda *a: True)
    monkeypatch.setattr(dispatch, "read_token", lambda: "t")
    monkeypatch.setattr(dispatch, "halt_reason", lambda *a: None)
    return dispatch.tick(False, {})


def test_tick_closes_finished_spec_and_flags_unlabelled_once_and_does_not_build_the_closed_spec(monkeypatch):
    gh = FakeGitHub(monkeypatch)
    first = run_tick(monkeypatch, gh)
    assert "closed finished spec #42 (#43, #44)" in first and "#59 has no triage label" in first
    assert "build" not in first
    assert 42 not in gh.issues and gh.comments[59][0]["body"].endswith(dispatch.UNLABELLED_COMMENT)
    gh.calls.clear()
    assert "closed" not in run_tick(monkeypatch, gh) and gh.calls == []  # second tick: nothing repeated
    assert 5 in gh.issues  # the spec with an open sub-issue stays


def test_close_is_skipped_when_a_sub_issue_was_reopened_since_the_list(monkeypatch):
    gh = FakeGitHub(monkeypatch)
    gh.subs[42][1]["state"] = "open"
    assert "not closed" in dispatch.act_housekeeping("close_spec", 42)
    assert gh.calls == []


def test_retry_after_a_failed_label_does_not_repeat_the_comment(monkeypatch):
    gh = FakeGitHub(monkeypatch)
    real = gh.write
    monkeypatch.setattr(dispatch, "gh_write", lambda *a: (_ for _ in ()).throw(RuntimeError()) if a[:2] == ("issue", "edit") else real(*a))
    try:
        dispatch.act_housekeeping("flag_unlabelled", 59)
    except RuntimeError:
        pass
    monkeypatch.setattr(dispatch, "gh_write", real)
    dispatch.act_housekeeping("flag_unlabelled", 59)
    assert len(gh.comments[59]) == 1 and {"name": "needs-triage"} in gh.issues[59]["labels"]
    assert {"name": "needs-owner"} not in gh.issues[59]["labels"]


# --- Sleep (#66) ---------------------------------------------------------------------------------

def lock_file(tmp_path, issue=20):
    return tmp_path / ".locks" / f"{issue}.json"


def sleep_lock(tmp_path, pid, lstart, now, **kw):
    (tmp_path / ".locks").mkdir(exist_ok=True)
    lock = {"pid": pid, "lstart": lstart, "issue": 20, "started": now - 30000, "task": "", "marker": 555,
            "last_seen": now, "awake_s": 0, **kw}
    lock_file(tmp_path).write_text(json.dumps(lock))


def stream_log(tmp_path, result):
    path = tmp_path / "run.log"
    events = [{"type": "assistant"}] + ([{"type": "result", "is_error": False}] if result else [])
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    return str(path)


def dead_pid():
    d = subprocess.Popen([sys.executable, "-c", "pass"])
    d.wait()
    return d.pid


def test_awake_time_adds_the_gap_capped_and_flags_sleep(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        now = time.time()
        sleep_lock(tmp_path, p.pid, started_at(p.pid), now, last_seen=now - 300)
        sweep_locks([])
        lock = json.loads(lock_file(tmp_path).read_text())
        assert lock["awake_s"] == pytest.approx(300, abs=1) and not lock.get("slept")
        sleep_lock(tmp_path, p.pid, started_at(p.pid), now, last_seen=now - 8 * 3600, awake_s=100)
        sweep_locks([])
        lock = json.loads(lock_file(tmp_path).read_text())
        assert lock["awake_s"] == pytest.approx(100 + dispatch.TICK_CAP_S, abs=1) and lock["slept"] is True
    finally:
        p.kill()
        p.wait()


def test_sleep_forgiveness_ends_after_a_normal_tick(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        now = time.time()
        sleep_lock(tmp_path, p.pid, started_at(p.pid), now, last_seen=now - 8 * 3600)
        sweep_locks([])
        assert json.loads(lock_file(tmp_path).read_text())["slept"] is True
        data = json.loads(lock_file(tmp_path).read_text())
        data["last_seen"] = time.time() - 60
        lock_file(tmp_path).write_text(json.dumps(data))
        sweep_locks([])
        assert json.loads(lock_file(tmp_path).read_text())["slept"] is False
    finally:
        p.kill()
        p.wait()


def test_run_is_not_killed_on_wake_after_eight_hours_of_sleep(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        now = time.time()
        sleep_lock(tmp_path, p.pid, started_at(p.pid), now, last_seen=now - 8 * 3600, awake_s=60)
        notes = []
        assert set(sweep_locks(notes)) == {20}
        assert p.poll() is None and notes == []
    finally:
        p.kill()
        p.wait()


def test_run_is_killed_when_awake_time_passes_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    p = sleeper()
    try:
        now = time.time()
        sleep_lock(tmp_path, p.pid, started_at(p.pid), now, last_seen=now - 60, awake_s=dispatch.RUN_LIMIT_S)
        sweep_locks([])
        assert p.wait(timeout=5) == -15
    finally:
        if p.poll() is None:
            p.kill()


def sweep_dead(tmp_path, monkeypatch, result, **kw):
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path)
    monkeypatch.setattr(dispatch, "HALT", tmp_path / "HALTED")
    deleted = []
    monkeypatch.setattr(dispatch, "gh_write", lambda *a: deleted.append(a))
    sleep_lock(tmp_path, dead_pid(), "gone", time.time(), log=stream_log(tmp_path, result), **kw)
    notes = []
    sweep_locks(notes)
    return notes, deleted


MARKER_DELETE = ("api", "-X", "DELETE", "repos/algoSiliguri/ibkr-trading/issues/comments/555")


def test_interrupted_run_deletes_its_marker(tmp_path, monkeypatch):
    """Covers a fix (marker = fix round) and a build (marker = build attempt): both comments are deleted."""
    notes, deleted = sweep_dead(tmp_path, monkeypatch, result=False, slept=True)
    assert deleted == [MARKER_DELETE]
    assert any("interrupted by sleep" in n for n in notes)
    assert not lock_file(tmp_path).exists() and not dispatch.HALT.exists()


def test_death_caught_by_the_last_seen_gap_without_a_slept_flag(tmp_path, monkeypatch):
    notes, deleted = sweep_dead(tmp_path, monkeypatch, result=False, last_seen=time.time() - 700)
    assert deleted == [MARKER_DELETE] and any("interrupted by sleep" in n for n in notes)


def test_crash_without_sleep_is_still_charged(tmp_path, monkeypatch):
    notes, deleted = sweep_dead(tmp_path, monkeypatch, result=False)
    assert deleted == [] and not any("interrupted" in n for n in notes)


def test_run_with_a_result_event_is_charged_even_after_sleep(tmp_path, monkeypatch):
    notes, deleted = sweep_dead(tmp_path, monkeypatch, result=True, slept=True)
    assert deleted == []


def test_caffeinate_is_spawned_detached_for_the_run(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, exit_message="done")
    calls = []
    real = subprocess.Popen
    monkeypatch.setattr(dispatch.subprocess, "Popen",
                        lambda cmd, **kw: calls.append((cmd, kw)) or real([sys.executable, "-c", "pass"]) if cmd[0] == "caffeinate"
                        else real(cmd, **kw))
    pid = dispatch.start_claude(20, "Build issue #20.", tmp_path, TOKEN)
    (cmd, kw), = calls
    assert cmd == ["caffeinate", "-i", "-w", str(pid)]
    assert kw["start_new_session"] is True
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL


def test_run_the_dispatcher_timed_out_stays_charged_after_sleep(tmp_path, monkeypatch):
    notes, deleted = sweep_dead(tmp_path, monkeypatch, result=False, slept=True, timed_out=True)
    assert deleted == []


# --- needs-owner is only for decisions (#112) ---------------------------------------------------

DECISION = "Decision: pick one\nOptions: a; b\nRecommendation: a, because x\nBlocked until answered: #1"


def test_decision_block_needs_all_three_lines_with_content():
    assert dispatch.has_decision_block(DECISION)
    assert dispatch.has_decision_block("intro\n**Decision:** x\n**Options:** y\n**Recommendation:** z")
    assert not dispatch.has_decision_block("Decision: x\nOptions: y")
    assert not dispatch.has_decision_block("Gateway login needed")
    assert not dispatch.has_decision_block("Decision: x\nOptions: y\nRecommendation:")
    assert not dispatch.has_decision_block(None)
    assert dispatch.has_decision_block("Decision: x\nOptions:\n- a\n- b\nRecommendation:\na, because y")


def open_item(n, body, labels=("needs-owner",), comments=0):
    return {"number": n, "body": body, "labels": [{"name": l} for l in labels], "comments": comments}


def test_needs_owner_without_a_decision_block_is_reported_invalid_and_ignored(monkeypatch):
    items = [open_item(1, "stuck, please look"), open_item(2, DECISION), open_item(3, "see comment", comments=1)]
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", items)
    monkeypatch.setattr(dispatch, "pages", lambda path, key=None: [{"body": DECISION}])
    notes = []
    dispatch.check_needs_owner(notes)
    assert dispatch.INVALID_OWNER == {1}
    assert notes == ["needs-owner on #1 is invalid: no Decision / Options / Recommendation block"]
    assert [i["number"] for i in dispatch.owner_items([dict(i, title="t", html_url="u", created_at="2026-01-01T00:00:00Z")
                                                       for i in items])] == [2, 3]


def ev(name, at):
    return {"event": "labeled", "label": {"name": name}, "created_at": at}


def mark(at):
    return {"user": {"login": dispatch.OWNER}, "body": dispatch.BUILD_MARKER, "created_at": at}


def test_build_attempts_reset_when_the_ticket_is_relabelled_ready_for_agent():
    comments = [mark("2026-01-02"), mark("2026-01-03")]
    events = [ev("ready-for-agent", "2026-01-01"), ev("needs-triage", "2026-01-04")]
    assert dispatch.build_attempts(comments, events) == 2
    assert dispatch.build_attempts(comments, events + [ev("ready-for-agent", "2026-01-05")]) == 0
    assert dispatch.build_attempts(comments + [mark("2026-01-06")], events + [ev("ready-for-agent", "2026-01-05")]) == 1


class StuckGitHub:
    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(dispatch, "gh_write", lambda *a: self.calls.append(a))


def test_102_dependency_on_unmerged_code_routes_without_needs_owner(monkeypatch):
    # The builder marks it blocked with a native link (prompt rule); the dispatcher then never builds it,
    # and a ticket that keeps ending without a PR goes to stuck.
    assert kinds(decide([], [issue(labels={"blocked"}, blocked_by=1)], True, 0)) == [("idle", None)]
    assert kinds(decide([], [issue(blocked_by=1)], True, 0)) == [("idle", None)]
    gh = StuckGitHub(monkeypatch)
    out = dispatch.act(("issue_stuck", 20, "2 build runs ended without a PR"), [], [], "t")
    assert "stuck" in out and "needs-owner" not in out
    edit = next(c for c in gh.calls if c[:2] == ("issue", "edit"))
    assert "stuck" in edit and "--remove-label" in edit and "needs-owner" not in edit


def test_104_unlabelled_issue_gets_needs_triage_never_needs_owner(monkeypatch):
    gh = StuckGitHub(monkeypatch)
    monkeypatch.setattr(dispatch, "pages", lambda *a, **k: [])
    assert dispatch.act_housekeeping("flag_unlabelled", 104) == "#104 has no triage label: labelled needs-triage"
    edit = next(c for c in gh.calls if c[:2] == ("issue", "edit"))
    assert "needs-triage" in edit and "needs-owner" not in edit and "triage run may only add labels" in dispatch.UNLABELLED_COMMENT


def test_stuck_pr_gets_the_stuck_label_not_needs_owner(monkeypatch):
    gh = StuckGitHub(monkeypatch)
    dispatch.act(("stuck", 30, "CI failed, after 2 fix rounds"), [pr()], [], "t")
    edit = next(c for c in gh.calls if c[:2] == ("pr", "edit"))
    assert "stuck" in edit and "needs-owner" not in edit


def test_a_flagged_issue_whose_triage_label_was_cleared_is_not_flagged_again(monkeypatch):
    gh = StuckGitHub(monkeypatch)
    monkeypatch.setattr(dispatch, "pages", lambda *a, **k: [{"user": {"login": dispatch.OWNER}, "body": dispatch.CHORE_MARKER}])
    assert "left alone" in dispatch.act_housekeeping("flag_unlabelled", 104) and gh.calls == []


def test_builder_prompt_routes_a_run_that_stops_without_a_pr():
    text = dispatch.PROMPT.read_text()
    for needle in ("native blocking link", "label `blocked`", "label `needs-split`", "KEEP `ready-for-agent`",
                   "delete the dispatcher's latest `<!-- dispatch-build -->`", "`stuck`", "never `needs-owner`"):
        assert needle in text
    assert "label the issue needs-owner" not in text


# --- Product tickets before verification-change ---------------------------------------------

def test_product_ticket_beats_longer_verification_change_chain():
    issues = [issue(number=1, labels={"ready-for-agent", "verification-change"}, depth=5),
              issue(number=2, depth=1)]
    assert kinds(decide([], issues, True, 0)) == [("build", 2)]


def test_second_verification_change_not_started_but_product_is():
    vc = {"ready-for-agent", "verification-change"}
    prs = [pr(issue=9, labels=vc | {"merge-ready"})]
    only_vc = [issue(number=1, labels=vc, depth=3)]
    assert kinds(decide(prs, only_vc, True, 0)) == [("idle", None)]
    assert kinds(decide(prs, only_vc + [issue(number=2)], True, 0)) == [("build", 2)]


def test_running_verification_change_build_blocks_another():
    vc = {"ready-for-agent", "verification-change"}
    issues = [issue(number=1, labels=vc, locked=True), issue(number=2, labels=vc)]
    assert kinds(decide([], issues, True, 1)) == [("idle", None)]


def test_live_verification_build_counts_after_its_ticket_left_the_queue():
    vc = {"ready-for-agent", "verification-change"}
    issues = [issue(number=2, labels=vc)]  # #1's run is live but it is no longer ready-for-agent
    assert kinds(decide([], issues, True, 1, 0, {1})) == [("idle", None)]
