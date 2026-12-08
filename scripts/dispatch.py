"""Local dispatcher: every 5 minutes (launchd), read GitHub and wake Claude only when there is work.

    python3 scripts/dispatch.py            # one tick; appends one line to the tick log
    python3 scripts/dispatch.py --dry-run  # decide and log, change nothing (no comments, locks or signals)

Rules (AGENTS.md "Agent loop"):
- An agent PR (branch <issue>-..., issue labelled ready-for-agent) with failed CI or Codex findings on its head, or
  a conflict with main (even if labelled merge-ready), gets a fix run. Each fix run is recorded as a marker comment on the PR; after 2, or when a fix run left the head
  unchanged, the PR is labelled stuck instead.
- Nothing wakes for a PR whose CI is running, whose latest `@codex review` Codex hasn't answered, or that is
  labelled merge-ready, needs-owner or stuck. `needs-owner` counts only with a Decision / Options / Recommendation
  block in the item's body or comments; without one the tick reports it as invalid and ignores the label. A head with no review request gets `@codex review` from this script.
- Otherwise, with fewer than 2 open agent PRs and running builds, build the unblocked ready ticket without
  verification-change first, else one with it; within each group the longest chain of open tickets behind it (then
  the oldest). At most 1 verification-change item (open agent PR or running build) is in flight; needs-gateway tickets only while the last gateway health probe
  (a read-only SPY history request, scripts/gateway_health.py) passed.
- An open spec (has sub-issues) whose sub-issues are all closed is closed as completed with one comment. An open
  plain issue with no triage label gets needs-triage and one comment (once: the label).
- A ticket whose 2 build runs ended without a PR (counted since it was last labelled ready-for-agent) loses
  ready-for-agent and is labelled stuck.
- Claude runs get the token from the Keychain (item ibkr-dispatcher-claude), in their environment only. A run that
  ends with an authentication error writes a halt file: no new runs until a different token is saved.
- At most 2 Claude runs at once, one per worktree. A lock holds the run's PID and process start time: a finished
  run frees it at the next tick; a run alive after 90 minutes of awake time (sleep doesn't count) gets SIGTERM, then SIGKILL, and keeps its lock until
  it has exited.
"""

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_currency import CODEX, STATE, verdict  # noqa: E402  same judge as the merge gate
import door_check  # noqa: E402
import gateway_health  # noqa: E402  same judge as the door-check Action
import hub  # noqa: E402
import notify  # noqa: E402
import run_executor  # noqa: E402

REPO = os.environ.get("IBKR_REPO", "algoSiliguri/ibkr-trading")
# The dispatcher's own clone, outside ~/Documents: macOS doesn't let launchd jobs read ~/Documents.
CHECKOUT = Path(os.environ.get("IBKR_CHECKOUT", Path.home() / "Developer" / "ibkr-trading"))
WORKTREES = Path(os.environ.get("IBKR_WORKTREES", Path.home() / "Developer" / "ibkr-worktrees"))
LOGS = Path(os.environ.get("IBKR_DISPATCH_LOGS", Path.home() / "Library" / "Logs" / "ibkr-dispatcher"))
PROMPT = Path(__file__).resolve().parent / "dispatch_prompt.md"
OWNER = "algoSiliguri"
MARKER = "<!-- dispatch-fix {sha} -->"
BUILD_MARKER = "<!-- dispatch-build -->"
VC = "verification-change"
MAX_RUNS, MAX_ACTIVE, MAX_ROUNDS, MAX_BUILDS = 2, 2, 2, 2
RUN_LIMIT_S, KILL_AFTER_S = 90 * 60, 5 * 60  # measured in awake time, not wall-clock
TICK_CAP_S, SLEEP_GAP_S = 6 * 60, 10 * 60  # most awake time one tick adds; a longer gap since last_seen means sleep
TOKEN_SERVICE = "ibkr-dispatcher-claude"  # Keychain item holding the `claude setup-token` token
HALT = LOGS / "HALTED"
JOBS = LOGS / "jobs"  # one state file per run ticket (scripts/run_executor.py)
AUTH_ERROR = re.compile(r"Failed to authenticate|Not logged in|OAuth .*(expired|revoked)|Invalid (API key|bearer token)"
                        r"|authentication_error|token.{0,20}expired", re.I)
OWN_JOBS = {"gate", "gate-targets"}


@dataclass
class PR:
    number: int
    issue: int
    branch: str
    labels: Set[str]
    ci: str                    # none | running | failed | passed
    codex: Tuple[str, str]     # verdict(): success | pending | failure, message
    requested: bool            # an `@codex review` was posted after this head was pushed
    rounds: int                # fix runs started on this PR (marker comments)
    tried_head: bool           # a fix run already started on this exact head
    locked: bool               # a live Claude run holds its worktree
    conflicted: bool = False   # GitHub says it conflicts with main


@dataclass
class Issue:
    number: int
    labels: Set[str]
    blocked_by: int            # open blockers
    has_pr: bool
    locked: bool
    depth: int = 0             # longest chain of open issues it blocks
    builds: int = 0            # build runs started on it (marker comments)
    title: str = field(default="", compare=False)
    run_target: Optional[str] = None  # run ticket: the allowlist name from its body (a name only, never a command)
    job: Optional[str] = None         # its background job's status: new|running|paused|retry|done|stuck, or None


# --- Pure decisions ------------------------------------------------------------------------------

def ci_state(checks) -> str:
    if not checks:
        return "none"
    if any(c["status"] != "completed" for c in checks):
        return "running"
    if any(c["conclusion"] not in ("success", "skipped", "neutral") for c in checks):
        return "failed"
    return "passed"


def fix_markers(comments, head) -> Tuple[int, bool]:
    """(fix runs started on the PR, whether one started on this head), from the dispatcher's marker comments."""
    marks = [c for c in comments if c["user"]["login"] == OWNER and "<!-- dispatch-fix " in (c["body"] or "")]
    return len(marks), any(MARKER.format(sha=head) in c["body"] for c in marks)


def review_requested(comments, reviews, head_committed: str) -> bool:
    """An owner `@codex review` posted after the head commit and after Codex's last answer belongs to this head.
    (The builder requests right after pushing, often before CI starts, so CI timing can't be the boundary.)"""
    answers = [c["created_at"] for c in comments if c["user"]["login"] == CODEX and "codex-review-receipt" in (c["body"] or "")]
    answers += [r["submitted_at"] for r in reviews if r["user"]["login"] == CODEX]
    since = max([head_committed, *answers])
    return any(c["user"]["login"] == OWNER and (c["body"] or "").strip().startswith("@codex review")
               and c["created_at"] > since for c in comments)


def depths(blocking: Dict[int, List[int]]) -> Dict[int, int]:
    """Longest chain of open issues behind each issue (edges: issue -> issues it blocks)."""
    memo: Dict[int, int] = {}

    def d(n, seen=()):
        if n not in memo:
            memo[n] = max((1 + d(m, seen + (n,)) for m in blocking.get(n, []) if m not in seen), default=0)
        return memo[n]

    return {n: d(n) for n in blocking}


def decide(prs: List[PR], issues: List[Issue], gateway_up: bool, live_runs: int, jobs_active: int = 0,
           vc_running: Set[int] = frozenset()):
    """-> list of (kind, number, reason). Kinds: request_review, stuck, fix, build, start_job, issue_stuck, idle."""
    actions, fixes = [], []
    for p in prs:
        if p.locked or p.labels & {"needs-owner", "stuck"}:
            continue
        if p.conflicted:  # nothing else can move until it merges main; a merge-ready label may be stale
            reason = "conflicts with main"
        elif "merge-ready" in p.labels or p.ci in ("none", "running"):
            continue
        elif p.codex[0] == "pending":  # wait for Codex so its findings and red CI are fixed in one run
            if not p.requested:
                actions.append(("request_review", p.number, p.codex[1]))
            continue
        elif p.ci == "failed":
            reason = "CI failed on the head commit"
        elif p.codex[0] == "failure":
            reason = "Codex left findings on the head commit"
        else:
            continue
        if p.tried_head:
            actions.append(("stuck", p.number, f"{reason}, and the last fix run left the head unchanged"))
        elif p.rounds >= MAX_ROUNDS:
            actions.append(("stuck", p.number, f"{reason}, after {p.rounds} fix rounds"))
        else:
            fixes.append(("fix", p.number, f"{reason}; fix round {p.rounds + 1} of {MAX_ROUNDS}"))

    # A run ticket's job starts outside the Claude run and build-slot limits; one job at a time (one Gateway client).
    starts = [i for i in issues if i.run_target and i.job is None and "ready-for-agent" in i.labels
              and "needs-owner" not in i.labels and not i.blocked_by and not i.has_pr and not i.locked]
    if starts and gateway_up and not jobs_active:
        best = min(starts, key=lambda i: (-i.depth, i.number))
        actions.append(("start_job", best.number, f"run target {best.run_target}"))

    builds_running = live_runs - sum(p.locked for p in prs)
    if live_runs < MAX_RUNS:
        if fixes:
            actions.append(fixes[0])
        elif len(prs) + builds_running < MAX_ACTIVE:
            vc_busy = bool(set(vc_running) | {p.issue for p in prs if VC in p.labels}
                           | {i.number for i in issues if VC in i.labels and (i.has_pr or i.locked)})
            ready = [i for i in issues if "ready-for-agent" in i.labels and not i.labels & {"needs-owner", "stuck"}
                     and not i.blocked_by and not i.has_pr and not i.locked
                     and (gateway_up or "needs-gateway" not in i.labels or i.job == "done")  # hand-off reads saved output
                     and (not i.run_target or i.job == "done")  # a run ticket builds only to hand off its output
                     and not (vc_busy and VC in i.labels)]  # at most 1 verification-change in flight
            if ready:
                best = min(ready, key=lambda i: (VC in i.labels, -i.depth, i.number))  # product first
                if best.builds >= MAX_BUILDS:
                    actions.append(("issue_stuck", best.number, f"{best.builds} build runs ended without a PR"))
                else:
                    actions.append(("build", best.number, f"longest chain behind it: {best.depth}"))
    return actions or [("idle", None, "")]


TRIAGE = {"ready-for-agent", "needs-owner", "blocked", "needs-triage", "needs-split", "stuck"}
CHORE_MARKER = "<!-- dispatch-housekeeping -->"
UNLABELLED_COMMENT = ("No agent will pick this up: it has no triage label. A triage run may only add labels, "
                      "links and criterion numbers (never criterion text or scope).")
DECISION_WORDS = ("Decision", "Options", "Recommendation")


def has_decision_block(text) -> bool:
    """True when one text holds Decision:, Options: and Recommendation: lines, each with content (the
    owner-decision shape of AGENTS.md). Only such an item may wait on the owner."""
    text = text or ""
    names = "|".join(DECISION_WORDS + ("Blocked until answered",))
    return all(
        (m := re.search(rf"^[\s>*_#-]*{w}[*_]*\s*:(.*?)(?=^[\s>*_#-]*(?:{names})[*_]*\s*:|\Z)", text, re.M | re.S | re.I))
        and re.search(r"[^\s*_]", m.group(1))
        for w in DECISION_WORDS)


def build_attempts(comments, events) -> int:
    """Build runs started since the ticket was last labelled ready-for-agent (relabelling resets the count)."""
    since = max((e["created_at"] for e in events if e.get("event") == "labeled"
                 and (e.get("label") or {}).get("name") == "ready-for-agent"), default="")
    return sum(c["user"]["login"] == OWNER and BUILD_MARKER in (c["body"] or "") and c["created_at"] > since
               for c in comments)


def housekeeping(open_issues) -> List[Tuple[str, int]]:
    """-> [(close_spec | flag_unlabelled, number)] from open issues (no PRs) as GitHub returns them.
    A spec is an issue with sub-issues; it is finished when all of them are closed. A plain issue with no triage
    label is flagged by labelling it needs-triage, which is also what keeps it from being flagged again."""
    out = []
    for i in open_issues:
        total, done = i["sub_issues_summary"]["total"], i["sub_issues_summary"]["completed"]
        if total:
            if done == total:
                out.append(("close_spec", i["number"]))
        elif not TRIAGE & {l["name"] for l in i["labels"]}:
            out.append(("flag_unlabelled", i["number"]))
    return out


def hold_claude_runs(actions, blocked: str):
    """GitHub-only actions still happen while Claude runs are off; fix and build are held and logged."""
    held = [a for a in actions if a[0] in ("fix", "build")]
    rest = [a for a in actions if a not in held] or [("idle", None, "")]
    return rest, [f"held {a[0]} #{a[1]}: {blocked}" for a in held] or [blocked]


def slug(number: int, title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())[:4]
    return "-".join([str(number), *words])


# --- Locks -------------------------------------------------------------------------------------

def started_at(pid: int) -> Optional[str]:
    """The process's start time as ps reports it, or None if it doesn't exist. PID + start time names one process."""
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return out or None


def lock_alive(lock: dict) -> bool:
    return started_at(lock["pid"]) == lock["lstart"]


def has_result(log_path: Optional[str]) -> bool:
    """Did the stream-json run log reach its final `result` event?"""
    if not log_path or not Path(log_path).exists():
        return False
    with open(log_path, "rb") as f:
        for line in f:
            if b'"result"' in line:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "result":
                    return True
    return False


def sweep_locks(log: List[str], dry_run: bool = False) -> Dict[int, dict]:
    """Free locks of finished runs; stop runs past the limit, keeping their lock until they exit. -> live locks."""
    live, now = {}, time.time()
    for f in sorted((WORKTREES / ".locks").glob("*.json")):
        lock = json.loads(f.read_text())
        if not lock_alive(lock):
            log.append(f"run for #{lock['issue']} ended")
            if auth_failed(lock.get("log")):
                log.append(f"AUTH FAILURE in run for #{lock['issue']}: Claude runs halted until a new token is saved")
                if not dry_run:
                    trip_halt(f"run for #{lock['issue']} failed to authenticate ({lock.get('log')})", lock.get("token"))
                    if lock.get("marker"):  # the run never worked, so it doesn't count as a fix or build attempt
                        gh_write("api", "-X", "DELETE", f"repos/{REPO}/issues/comments/{lock['marker']}")
            elif not lock.get("timed_out") and not has_result(lock.get("log")) and (lock.get("slept") or now - lock.get("last_seen", now) > SLEEP_GAP_S):
                # killed by sleep, not a failure: it counts as neither a fix round nor a build attempt
                log.append(f"run for #{lock['issue']} was interrupted by sleep: not counted")
                if lock.get("marker") and not dry_run:
                    gh_write("api", "-X", "DELETE", f"repos/{REPO}/issues/comments/{lock['marker']}")
            if not dry_run:
                f.unlink()
            continue
        # awake time: each tick adds the time since the last one, capped, so sleep adds almost nothing
        gap = now - lock.get("last_seen", lock["started"])
        lock["awake_s"] = lock.get("awake_s", 0) + min(max(gap, 0), TICK_CAP_S)  # old locks start counting now
        lock["last_seen"] = now
        lock["slept"] = gap > SLEEP_GAP_S  # forgiveness lasts one tick: a later normal tick shows the run survived
        if not dry_run:
            tmp = f.with_suffix(".tmp")  # replace whole, so a stopped tick never leaves a half-written lock
            tmp.write_text(json.dumps(lock))
            tmp.replace(f)
        live[lock["issue"]] = lock
        age = lock["awake_s"]
        if age > RUN_LIMIT_S and not dry_run:
            sig = signal.SIGKILL if age > RUN_LIMIT_S + KILL_AFTER_S else signal.SIGTERM
            lock["timed_out"] = True  # our kill, not sleep: the attempt stays charged
            f.write_text(json.dumps(lock))
            os.killpg(lock["pid"], sig)
            log.append(f"run for #{lock['issue']} over 90 min: sent {sig.name}")
    return live


# --- Token and halt -----------------------------------------------------------------------------

def read_token() -> Optional[str]:
    """The long-lived Claude token from the login Keychain, or None. Never logged."""
    r = subprocess.run(["security", "find-generic-password", "-s", TOKEN_SERVICE, "-a", os.environ.get("USER", ""),
                        "-w"], capture_output=True, text=True)
    token = r.stdout.strip() if r.returncode == 0 else ""
    return token or None


def fingerprint(token: Optional[str]) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()[:12]


def auth_failed(log_path: Optional[str]) -> bool:
    if not log_path or not Path(log_path).exists():
        return False
    with open(log_path, "rb") as f:
        size = Path(log_path).stat().st_size
        f.seek(max(0, size - 4000))
        lines = f.read().decode(errors="replace").splitlines()
    for i, line in enumerate(lines):
        try:
            event = json.loads(line)
        except ValueError:
            if not (i == 0 and size > 4000) and AUTH_ERROR.search(line):  # plain-text log; skip a cut first line
                return True
            continue
        # stream-json: only a failed result counts; tool output may quote auth messages (e.g. test fixtures)
        if isinstance(event, dict) and event.get("type") == "result" and event.get("is_error") \
                and AUTH_ERROR.search(json.dumps(event)):
            return True
    return False


def trip_halt(reason: str, token_fingerprint: Optional[str] = None):
    """Halt on the token the failed run used, so a token saved since then isn't blocked."""
    fp = token_fingerprint or fingerprint(read_token())
    HALT.write_text(json.dumps({"reason": reason, "token": fp, "at": time.time()}))


def halt_reason(token: Optional[str], log: List[str], dry_run: bool = False) -> Optional[str]:
    """Why Claude runs are off, or None. A halt clears itself once a different token is in the Keychain."""
    if not token:
        return f"no token in Keychain item {TOKEN_SERVICE}"
    if not HALT.exists():
        return None
    halt = json.loads(HALT.read_text())
    if halt["token"] != fingerprint(token):
        log.append("new token found: halt cleared")
        if not dry_run:
            HALT.unlink()
        return None
    return f"HALTED: {halt['reason']}; save a new token to resume"


# --- GitHub reads and writes ------------------------------------------------------------------

def gh_json(*args):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


def gh_write(*args):
    subprocess.run(["gh", *args], check=True, capture_output=True, text=True)


def pages(path, key=None):
    return [x for page in gh_json("api", "--paginate", "--slurp", path) for x in (page[key] if key else page)]


def latest_codex_state(comments):
    for c in reversed(comments):
        if c["user"]["login"] == CODEX and (m := STATE.search(c["body"] or "")):
            return json.loads(m.group(1)).get("code_review") or {}
    return None


def read_github(live: Dict[int, dict]):
    ready = {i["number"]: i for i in pages(f"repos/{REPO}/issues?state=open&labels=ready-for-agent&per_page=100")
             if "pull_request" not in i}
    prs = []
    for p in gh_json("pr", "list", "-R", REPO, "--state", "open", "--json", "number,headRefName,headRefOid,labels,mergeable"):
        m = re.match(r"(\d+)-", p["headRefName"])
        if not m or int(m.group(1)) not in ready:
            continue  # not an agent PR
        n, head, issue = p["number"], p["headRefOid"], int(m.group(1))
        checks = [r for r in pages(f"repos/{REPO}/commits/{head}/check-runs", "check_runs")
                  if r["name"] not in OWN_JOBS]
        comments = pages(f"repos/{REPO}/issues/{n}/comments?per_page=100")
        committed = gh_json("api", f"repos/{REPO}/commits/{head}")["commit"]["committer"]["date"]
        requested = review_requested(comments, pages(f"repos/{REPO}/pulls/{n}/reviews?per_page=100"), committed)
        rounds, tried = fix_markers(comments, head)
        labels = {l["name"] for l in p["labels"]} - ({"needs-owner"} if n in INVALID_OWNER else set())
        prs.append(PR(n, issue, p["headRefName"], labels, ci_state(checks),
                      verdict(head, latest_codex_state(comments)), requested, rounds, tried, issue in live,
                      p["mergeable"] == "CONFLICTING"))
    with_pr = {p.issue for p in prs}
    issues = [Issue(n, {l["name"] for l in i["labels"]} - ({"needs-owner"} if n in INVALID_OWNER else set()),
                    i["issue_dependencies_summary"]["blocked_by"],
                    n in with_pr, n in live, title=i["title"]) for n, i in ready.items()]
    for i in issues:
        body = ready[i.number]["body"] or ""
        i.run_target = door_check.run_target(body) if door_check.issue_type(i.title, body) == "run" else None
        state = run_executor.load(JOBS / f"{i.number}.json")
        i.job = state["status"] if state else None
    for i in issues:  # the door check may still be queued: judge the current body here, so a malformed ticket never builds
        if i.has_pr or i.locked:
            continue
        native = {b["number"] for b in gh_json("api", f"repos/{REPO}/issues/{i.number}/dependencies/blocked_by") or []}
        if door_check.check(i.title, ready[i.number]["body"], i.labels, native, door_check.load_allowlist()):
            i.labels = (i.labels - {"ready-for-agent"}) | {"needs-triage"}
    return prs, issues


def add_depths(issues: List[Issue]):
    candidates = [i for i in issues if not i.blocked_by and not i.has_pr]
    if not candidates:
        return
    open_numbers = {i["number"] for i in pages(f"repos/{REPO}/issues?state=open&per_page=100")}
    blocking: Dict[int, List[int]] = {}
    frontier = [i.number for i in candidates]
    while frontier:
        n = frontier.pop()
        if n not in blocking:
            blocking[n] = [b["number"] for b in gh_json("api", f"repos/{REPO}/issues/{n}/dependencies/blocking")
                           if b["number"] in open_numbers]
            frontier += blocking[n]
    d = depths(blocking)
    for i in candidates:
        i.depth = d.get(i.number, 0)
        i.builds = build_attempts(pages(f"repos/{REPO}/issues/{i.number}/comments?per_page=100"),
                                  pages(f"repos/{REPO}/issues/{i.number}/events?per_page=100"))


INVALID_OWNER: Set[int] = set()  # open items labelled needs-owner without a Decision block, this tick


def check_needs_owner(notes: List[str]):
    """needs-owner means "the owner must decide": an item without the Decision / Options / Recommendation block is
    reported and its label ignored (not waited on, not shown in the hub or notified)."""
    INVALID_OWNER.clear()
    for i in OPEN_ITEMS:
        if "needs-owner" not in {l["name"] for l in i["labels"]}:
            continue
        comments = pages(f"repos/{REPO}/issues/{i['number']}/comments?per_page=100") if i.get("comments") else []
        if not any(has_decision_block(t) for t in [i.get("body"), *(c["body"] for c in comments)]):
            INVALID_OWNER.add(i["number"])
            i["labels"] = [l for l in i["labels"] if l["name"] != "needs-owner"]
            notes.append(f"needs-owner on #{i['number']} is invalid: no Decision / Options / Recommendation block")


def read_open_issues():
    OPEN_ITEMS[:] = pages(f"repos/{REPO}/issues?state=open&per_page=100")  # issues and PRs; the hub reuses them
    return [i for i in OPEN_ITEMS if "pull_request" not in i]


def housekeeping_comment(n: int, body: str):
    """Post the notice unless the dispatcher already did, so a retry after a half-done action doesn't repeat it."""
    if not any(c["user"]["login"] == OWNER and CHORE_MARKER in (c["body"] or "")
               for c in pages(f"repos/{REPO}/issues/{n}/comments?per_page=100")):
        gh_write("issue", "comment", str(n), "-R", REPO, "--body", f"{CHORE_MARKER}\n{body}")


def act_housekeeping(kind: str, n: int) -> str:
    if kind == "close_spec":
        subs = pages(f"repos/{REPO}/issues/{n}/sub_issues?per_page=100")  # re-read: it may have changed since the list
        if not subs or any(s["state"] != "closed" for s in subs):
            return f"spec #{n} not closed: its sub-issues changed"
        names = ", ".join(f"#{s['number']}" for s in subs)
        housekeeping_comment(n, f"All tickets are closed: {names}. Closing this spec.")
        gh_write("issue", "close", str(n), "-R", REPO, "--reason", "completed")
        return f"closed finished spec #{n} ({names})"
    if any(c["user"]["login"] == OWNER and CHORE_MARKER in (c["body"] or "")  # flagged before: the door check may have
           for c in pages(f"repos/{REPO}/issues/{n}/comments?per_page=100")):  # cleared the label; don't flap
        return f"#{n} was flagged before: left alone"
    gh_write("issue", "edit", str(n), "-R", REPO, "--add-label", "needs-triage")  # label first: a failed label retries
    housekeeping_comment(n, UNLABELLED_COMMENT)
    return f"#{n} has no triage label: labelled needs-triage"


def log_age(lock: dict) -> Optional[float]:
    try:
        return time.time() - Path(lock["log"]).stat().st_mtime
    except (OSError, KeyError, TypeError):
        return None


def gateway_ok(issues, live, notes, jobs_active: bool = False) -> bool:
    """Healthy = a read-only history request answered, checked only when gateway work waits or a run looks stalled."""
    ok, note = gateway_health.check(LOGS / "gateway_health.json", CHECKOUT, issues, live, time.time(), log_age,
                                    lambda title, msg: notify.send(title, msg, (LOGS / "hub.html").resolve().as_uri()),
                                    jobs_active=jobs_active)
    notes.append(note)
    return ok


def last_closed_session_date(cwd: Path) -> str:
    code = ("from datetime import datetime; from barstore.fetch import ET; from barstore.report import last_closed_session; "
            "print(last_closed_session(datetime.now(ET)))")
    return subprocess.run(["uv", "run", "python", "-c", code], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip().splitlines()[-1]


def manage_jobs(gateway: bool, notes: List[str], dry_run: bool, eligible: Optional[Set[int]] = None) -> int:
    """Advance every background job one tick. -> jobs still going (running, paused or waiting for a retry)."""
    active = 0
    for f in sorted(JOBS.glob("*.json")):
        state = run_executor.load(f)
        if not state or state["status"] == "done":
            continue
        if state["status"] == "stuck" and state.get("reported") and not run_executor.is_alive(state):
            continue
        if dry_run:
            active += state["status"] not in ("done", "stuck")
            continue
        n = state["issue"]
        if eligible is not None and n not in eligible and state["status"] != "stuck":
            # authorization withdrawn (closed, unlabelled, blocked, needs-owner): stop it, never resume it
            if run_executor.is_alive(state):
                run_executor.stop(state)
                notes.append(f"job #{n} stopped: ticket no longer ready")
            active += run_executor.is_alive(state)
            continue
        state, note = run_executor.tick(f, LOGS / "runs", worktree_for(n, None, ""), gateway)
        notes.append(note)
        if state["status"] == "stuck" and not state.get("reported"):
            gh_write("issue", "edit", str(n), "-R", REPO, "--add-label", "stuck", "--remove-label", "ready-for-agent")
            gh_write("issue", "comment", str(n), "-R", REPO, "--body",
                     f"Dispatcher: job `{state['target']}` spent {state['retries']} retries (crash or no progress "
                     f"with Gateway healthy). Labelled `stuck`. Log: `{state['log']}`.")
            state["reported"] = True
            run_executor.save(f, state)
        # a stuck job still holds its slot (Gateway client, store lock) until its process group is gone
        active += state["status"] not in ("done", "stuck") or run_executor.is_alive(state)
    return active


# --- Worktrees and runs ----------------------------------------------------------------------

def git(*args, check=True):
    return subprocess.run(["git", "-C", str(CHECKOUT), *args], check=check, capture_output=True, text=True).stdout


def worktrees_by_branch() -> Dict[str, Path]:
    out, path = {}, None
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:])
        elif line.startswith("branch refs/heads/"):
            out[line[18:]] = path
    return out


def worktree_for(issue: int, branch: Optional[str], title: str) -> Path:
    """The worktree checked out on the PR branch (fix) or on the issue's earlier <issue>-... branch (build), local or
    pushed; else a new branch from origin/main. An existing local branch is reused as it is, never reset."""
    git("fetch", "-q", "origin")  # always, so a fix merges the main GitHub compared against
    have = worktrees_by_branch()
    if branch and branch in have:
        return have[branch]
    if not branch:
        mine = [b for b in have if b.startswith(f"{issue}-")]
        if mine:
            return have[mine[0]]
        refs = git("for-each-ref", "--format=%(refname)", f"refs/remotes/origin/{issue}-*", f"refs/heads/{issue}-*")
        earlier = [re.sub(r"^refs/(heads|remotes/origin)/", "", r) for r in refs.split()]
        branch = sorted(set(earlier))[0] if earlier else slug(issue, title)
    path = WORKTREES / branch
    if git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).strip():
        git("worktree", "add", "-q", str(path), branch)
    elif git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}", check=False).strip():
        git("worktree", "add", "-q", "--track", "-b", branch, str(path), f"origin/{branch}")
    else:
        git("worktree", "add", "-q", "-b", branch, str(path), "origin/main")
    return path


def start_claude(issue: int, task: str, cwd: Path, token: str, marker: Optional[int] = None) -> int:
    """Start a headless run. The token goes only into the child's environment: not argv, not the lock, not logs."""
    (LOGS / "runs").mkdir(parents=True, exist_ok=True)
    (WORKTREES / ".locks").mkdir(parents=True, exist_ok=True)
    log_path = LOGS / "runs" / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{issue}.log"
    out = open(log_path, "a")
    prompt = PROMPT.read_text() + f"\n\n## This run\n\n{task}\nWorktree: {cwd}\n"
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": token}
    proc = subprocess.Popen(["claude", "-p", prompt, "--model", "sonnet", "--permission-mode", "auto",
                             "--output-format", "stream-json", "--verbose"], cwd=cwd, stdout=out, env=env,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        lock = {"pid": proc.pid, "lstart": started_at(proc.pid), "issue": issue, "started": time.time(), "task": task,
                "last_seen": time.time(), "awake_s": 0,
                "log": str(log_path), "marker": marker, "token": fingerprint(token)}
        (WORKTREES / ".locks" / f"{issue}.json").write_text(json.dumps(lock))
    except BaseException:
        os.killpg(proc.pid, signal.SIGKILL)  # never leave a run the next tick can't see
        raise
    try:  # keep the Mac awake while the run lives; detached so it never holds the tick lock or launchd's pipes
        subprocess.Popen(["caffeinate", "-i", "-w", str(proc.pid)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
    return proc.pid


def post_marker(n: int, body: str) -> int:
    return gh_json("api", f"repos/{REPO}/issues/{n}/comments", "-f", f"body={body}")["id"]


def act(action, prs: List[PR], issues: List[Issue], token: Optional[str]) -> str:
    kind, n, reason = action
    if kind == "request_review":
        gh_write("pr", "comment", str(n), "-R", REPO, "--body", "@codex review")
        return f"requested Codex review on PR #{n} ({reason})"
    if kind == "stuck":
        body = (f"Dispatcher stopped: {reason}. Automatic retries are capped at 2, so this PR is `stuck`: it needs "
                "a person to read the open findings on the head commit. Fix it by hand; `stuck` stays until the PR merges or closes.")
        gh_write("pr", "comment", str(n), "-R", REPO, "--body", body)
        gh_write("pr", "edit", str(n), "-R", REPO, "--add-label", "stuck")
        return f"PR #{n} labelled stuck ({reason})"
    if kind == "issue_stuck":
        body = (f"Dispatcher stopped: {reason}. Automatic retries are capped at 2, so this is `stuck`. "
                "Read the run logs in ~/Library/Logs/ibkr-dispatcher/runs/; to try again, remove `stuck` and relabel `ready-for-agent` (that resets the count).")
        gh_write("issue", "comment", str(n), "-R", REPO, "--body", body)
        gh_write("issue", "edit", str(n), "-R", REPO, "--add-label", "stuck", "--remove-label", "ready-for-agent")
        return f"#{n} labelled stuck ({reason})"
    if kind == "fix":
        p = next(p for p in prs if p.number == n)
        head = gh_json("pr", "view", str(n), "-R", REPO, "--json", "headRefOid")["headRefOid"]
        cwd = worktree_for(p.issue, p.branch, "")
        marker = post_marker(n, f"{MARKER.format(sha=head)}\nDispatcher: started {reason} on `{head[:7]}`.")
        pid = start_claude(p.issue, f"Fix PR #{n} (branch {p.branch}) for issue #{p.issue}: {reason}.", cwd, token,
                           marker)
        return f"started fix run for PR #{n} (pid {pid}; {reason})"
    if kind == "start_job":
        i = next(i for i in issues if i.number == n)
        allow = door_check.load_allowlist()
        cwd = worktree_for(n, None, i.title)
        end = last_closed_session_date(cwd) if allow.get(i.run_target, {}).get("end_date_flag") else None
        state = run_executor.pin(n, i.run_target, allow, time.time(), end)  # KeyError: not allowlisted
        run_executor.save(JOBS / f"{n}.json", state)
        state, note = run_executor.tick(JOBS / f"{n}.json", LOGS / "runs", cwd, True)
        gh_write("issue", "comment", str(n), "-R", REPO, "--body",
                 f"Dispatcher: started background job `{i.run_target}`: `{' '.join(state['argv'])}` (pinned; every resume "
                 f"reuses it). Log: `{state['log']}`.")
        return f"started job for #{n} ({note})"
    if kind == "build":
        i = next(i for i in issues if i.number == n)
        cwd = worktree_for(n, None, i.title)
        marker = post_marker(n, f"{BUILD_MARKER}\nDispatcher: started build run {i.builds + 1} of {MAX_BUILDS} ({reason}).")
        task = f"Build issue #{n}: {i.title}."
        if i.run_target:
            state = run_executor.load(JOBS / f"{n}.json")
            task = (f"Finish run ticket #{n}: {i.title}. Its background job `{i.run_target}` has finished (log: "
                    f"{state['log']}; pinned command: {' '.join(state['argv'])}). Make no code changes to the run. Check "
                    "the output against the ticket's criteria, then open the PR with the manifest and the real output.")
        pid = start_claude(n, task, cwd, token, marker)
        return f"started build run for #{n} (pid {pid}; {reason})"
    return "idle"


# --- Status for the menu-bar plugin ----------------------------------------------------------------

STATUS = "status.json"
RUN_FIELDS = ("issue", "task", "started", "log", "pid", "lstart")


def run_facts(lock: dict) -> dict:
    return {k: lock.get(k) for k in RUN_FIELDS}  # never the token fingerprint or marker


def pr_facts(p: PR) -> dict:
    return {"number": p.number, "issue": p.issue, "url": f"https://github.com/{REPO}/pull/{p.number}",
            "ci": p.ci, "codex": p.codex[0], "rounds": p.rounds, "merge_ready": "merge-ready" in p.labels,
            "needs_owner": "needs-owner" in p.labels, "conflict": p.conflicted, "locked": p.locked}


OPEN_ITEMS: List[dict] = []  # every open issue and PR as read by this tick, for the hub page


def owner_items(open_items) -> List[dict]:
    """Open issues and PRs labelled needs-owner or merge-ready (needs-owner first when both), oldest first."""
    out = []
    for i in open_items:
        names = {l["name"] for l in i["labels"]}
        label = "needs-owner" if "needs-owner" in names else "merge-ready" if "merge-ready" in names else None
        if label:
            out.append({"number": i["number"], "title": i["title"], "url": i["html_url"], "label": label,
                        "kind": "PR" if "pull_request" in i else "Issue",
                        "created_at": datetime.fromisoformat(i["created_at"].replace("Z", "+00:00"))})
    return sorted(out, key=lambda x: x["created_at"])


def update_hub(status: dict, live: Dict[int, dict]):
    """Rebuild hub.html from main (the dispatcher's clone) and this tick's GitHub read; put the menu-bar facts in the status.
    `live` is read after the tick's actions, so a run started by this tick shows."""
    subprocess.run(["git", "-C", str(CHECKOUT), "fetch", "-q", "origin"], check=True, capture_output=True, timeout=60)
    items = owner_items(OPEN_ITEMS)
    now = time.time()
    runs = [{"issue": l["issue"], "task": "fix" if l["task"].startswith("Fix") else "build",
             "minutes": int((now - l["started"]) // 60)} for l in live.values()]
    rows = hub.load_reports(git=lambda *a: git(*a))
    page, last, reports = hub.build(None, items, runs, rows=rows)
    (LOGS / hub.LINK_DIR).mkdir(parents=True, exist_ok=True)
    for name, text in reports.items():
        (LOGS / hub.LINK_DIR / name).write_text(text)
    tmp = LOGS / "hub.html.tmp"
    tmp.write_text(page)
    os.replace(tmp, LOGS / "hub.html")
    status.update(needs_owner=len(items), last_verdict=last, hub=str(LOGS / "hub.html"), hub_error=None)
    try:  # a notification failure never fails the hub refresh
        notify.notify_new(LOGS / "notified.json", items, rows, (LOGS / "hub.html").resolve().as_uri(), send=notify.send)
    except Exception as e:
        status["notify_error"] = f"{type(e).__name__}: {e}"


def read_locks() -> Dict[int, dict]:
    """Locks of runs whose process is alive, read without touching anything (works when the tick failed)."""
    live, now = {}, time.time()
    for f in sorted((WORKTREES / ".locks").glob("*.json")):
        try:
            lock = json.loads(f.read_text())
            if lock_alive(lock):
                live[lock["issue"]] = lock
        except (OSError, ValueError, KeyError):
            continue
    return live


def write_status(status: dict, error: Optional[str] = None):
    """Atomically write status.json. After a failed tick: live runs from the local locks, the last known PRs, an error."""
    path = LOGS / STATUS
    if error is not None:
        try:
            previous = json.loads(path.read_text())
        except (OSError, ValueError):
            previous = {}
        status = {"halt": previous.get("halt"), "gateway": previous.get("gateway"), "prs": previous.get("prs", []),
                  **status, "error": error}
    try:  # a failed hub refresh keeps the last good hub facts, flagged by hub_error
        previous = json.loads(path.read_text())
    except (OSError, ValueError):
        previous = {}
    status = {**{k: previous[k] for k in ("needs_owner", "last_verdict", "hub") if k in previous}, **status}
    # Runs come from the locks as they are now, so a run started by this very tick is listed.
    status = {"updated_at": datetime.now(timezone.utc).isoformat(), "error": None, **status,
              "runs": [run_facts(l) for l in read_locks().values()]}
    tmp = path.with_name(STATUS + ".tmp")
    tmp.write_text(json.dumps(status, indent=1))
    os.replace(tmp, path)


def tick(dry_run: bool, status: Optional[dict] = None) -> str:
    status = status if status is not None else {}
    notes: List[str] = []
    live = sweep_locks(notes, dry_run)
    status["runs"] = [run_facts(l) for l in live.values()]
    open_issues = read_open_issues()
    check_needs_owner(notes)  # first: housekeeping and scheduling see only needs-owner labels that are real decisions
    chores = housekeeping(open_issues)
    prs, issues = read_github(live)
    closing = {n for k, n in chores if k == "close_spec"}
    issues = [i for i in issues if i.number not in closing]  # a spec closed this tick is not built
    add_depths(issues)
    # A dry run never connects or notifies: it reads the last result.
    jobs = len([f for f in JOBS.glob("*.json") if (st := run_executor.load(f)) and st["status"] not in ("done", "stuck")])
    gw = gateway_health.load(LOGS / "gateway_health.json")["ok"] if dry_run else gateway_ok(issues, live, notes, jobs > 0)
    jobs = manage_jobs(gw, notes, dry_run, {i.number for i in issues if "ready-for-agent" in i.labels
                                          and "needs-owner" not in i.labels and not i.blocked_by})
    vc_running = {n for n in live if VC in {l["name"] for l in gh_json("issue", "view", str(n), "-R", REPO, "--json", "labels")["labels"]}}
    actions = decide(prs, issues, gw, len(live), jobs, vc_running)  # a live run keeps its slot after its label changed
    token = read_token()
    blocked = halt_reason(token, notes, dry_run)
    status.update(halt=blocked, gateway=gw, prs=[pr_facts(p) for p in prs])
    if blocked:
        actions, held = hold_claude_runs(actions, blocked)
        notes += held
    state = (f"runs={len(live)}/{MAX_RUNS} gateway={'up' if gw else 'down'} prs="
             + (",".join(f"#{p.number}:ci-{p.ci}/codex-{p.codex[0]}/r{p.rounds}{'/conflict' if p.conflicted else ''}"
                         f"{'/locked' if p.locked else ''}"
                         for p in prs) or "-"))
    chores = [f"would {k} #{n}" if dry_run else act_housekeeping(k, n) for k, n in chores]
    done = [f"would {a[0]} {a[1] or ''} {a[2]}".strip() if dry_run else act(a, prs, issues, token) for a in actions]
    if not dry_run:
        try:
            update_hub(status, read_locks())
        except Exception as e:  # the page is a convenience: a failure is reported, never stops the tick
            status["hub_error"] = f"{type(e).__name__}: {e}"
            notes.append(f"hub page not updated: {status['hub_error']}")
    return f"{state} | {'; '.join(notes + chores + done)}"


def main(dry_run=False):
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(LOGS / ".tick.lock", "w") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one tick at a time, launchd or manual
        except BlockingIOError:
            body = "busy | another tick is running"
        else:
            status: dict = {}
            try:
                body = tick(dry_run, status)
                error = None
            except Exception as e:  # one bad tick must not stop the next one
                body = f"error | {type(e).__name__}: {e}"
                error = f"{type(e).__name__}: {e}"
            if not dry_run:
                try:
                    write_status(status, error)
                except Exception as e:
                    body += f" | status.json not written: {e}"
    line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} | {body}"
    with open(LOGS / "ticks.log", "a") as f:
        f.write(line + "\n")
    print(line)


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
