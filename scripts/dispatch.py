"""Local dispatcher: every 5 minutes (launchd), read GitHub and wake Claude only when there is work.

    python3 scripts/dispatch.py            # one tick; appends one line to the tick log
    python3 scripts/dispatch.py --dry-run  # decide and log, change nothing (no comments, locks or signals)

Rules (AGENTS.md "Agent loop"):
- An agent PR (branch <issue>-..., issue labelled ready-for-agent) with failed CI or Codex findings on its head gets
  a fix run. Each fix run is recorded as a marker comment on the PR; after 3, or when a fix run left the head
  unchanged, the PR is labelled needs-owner instead.
- Nothing wakes for a PR whose CI is running, whose latest `@codex review` Codex hasn't answered, or that is
  labelled merge-ready or needs-owner. A head with no review request gets `@codex review` from this script.
- Otherwise, with fewer than 2 open agent PRs and running builds, build the unblocked ready ticket with the longest
  chain of open tickets behind it (then the oldest); needs-gateway tickets only while 127.0.0.1:4002 listens.
- A ticket whose 2 build runs ended without a PR is labelled needs-owner.
- At most 2 Claude runs at once, one per worktree. A lock holds the run's PID and process start time: a finished
  run frees it at the next tick; a run alive after 90 minutes gets SIGTERM, then SIGKILL, and keeps its lock until
  it has exited.
"""

import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_currency import CODEX, STATE, verdict  # noqa: E402  same judge as the merge gate

REPO = os.environ.get("IBKR_REPO", "algoSiliguri/ibkr-trading")
CHECKOUT = Path(os.environ.get("IBKR_CHECKOUT", Path.home() / "Documents" / "IBKR Trading"))
WORKTREES = Path(os.environ.get("IBKR_WORKTREES", Path.home() / "Documents" / "ibkr-worktrees"))
LOGS = Path(os.environ.get("IBKR_DISPATCH_LOGS", Path.home() / "Library" / "Logs" / "ibkr-dispatcher"))
PROMPT = Path(__file__).resolve().parent / "dispatch_prompt.md"
OWNER = "algoSiliguri"
MARKER = "<!-- dispatch-fix {sha} -->"
BUILD_MARKER = "<!-- dispatch-build -->"
MAX_RUNS, MAX_ACTIVE, MAX_ROUNDS, MAX_BUILDS = 2, 2, 3, 2
RUN_LIMIT_S, KILL_AFTER_S = 90 * 60, 5 * 60
OWN_JOBS = {"gate"}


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


def depths(blocking: Dict[int, List[int]]) -> Dict[int, int]:
    """Longest chain of open issues behind each issue (edges: issue -> issues it blocks)."""
    memo: Dict[int, int] = {}

    def d(n, seen=()):
        if n not in memo:
            memo[n] = max((1 + d(m, seen + (n,)) for m in blocking.get(n, []) if m not in seen), default=0)
        return memo[n]

    return {n: d(n) for n in blocking}


def decide(prs: List[PR], issues: List[Issue], gateway_up: bool, live_runs: int):
    """-> list of (kind, number, reason). Kinds: request_review, needs_owner, fix, build, idle."""
    actions, fixes = [], []
    for p in prs:
        if p.locked or {"merge-ready", "needs-owner"} & p.labels or p.ci in ("none", "running"):
            continue
        if p.codex[0] == "pending":  # wait for Codex so its findings and red CI are fixed in one run
            if not p.requested:
                actions.append(("request_review", p.number, p.codex[1]))
            continue
        if p.ci == "failed":
            reason = "CI failed on the head commit"
        elif p.codex[0] == "failure":
            reason = "Codex left findings on the head commit"
        else:
            continue
        if p.tried_head:
            actions.append(("needs_owner", p.number, f"{reason}, and the last fix run left the head unchanged"))
        elif p.rounds >= MAX_ROUNDS:
            actions.append(("needs_owner", p.number, f"{reason}, after {p.rounds} fix rounds"))
        else:
            fixes.append(("fix", p.number, f"{reason}; fix round {p.rounds + 1} of {MAX_ROUNDS}"))

    builds_running = live_runs - sum(p.locked for p in prs)
    if live_runs < MAX_RUNS:
        if fixes:
            actions.append(fixes[0])
        elif len(prs) + builds_running < MAX_ACTIVE:
            ready = [i for i in issues if "ready-for-agent" in i.labels and "needs-owner" not in i.labels
                     and not i.blocked_by and not i.has_pr and not i.locked
                     and (gateway_up or "needs-gateway" not in i.labels)]
            if ready:
                best = min(ready, key=lambda i: (-i.depth, i.number))
                if best.builds >= MAX_BUILDS:
                    actions.append(("issue_needs_owner", best.number, f"{best.builds} build runs ended without a PR"))
                else:
                    actions.append(("build", best.number, f"longest chain behind it: {best.depth}"))
    return actions or [("idle", None, "")]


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


def sweep_locks(log: List[str], dry_run: bool = False) -> Dict[int, dict]:
    """Free locks of finished runs; stop runs past the limit, keeping their lock until they exit. -> live locks."""
    live = {}
    for f in sorted((WORKTREES / ".locks").glob("*.json")):
        lock = json.loads(f.read_text())
        if not lock_alive(lock):
            log.append(f"run for #{lock['issue']} ended")
            if not dry_run:
                f.unlink()
            continue
        live[lock["issue"]] = lock
        age = time.time() - lock["started"]
        if age > RUN_LIMIT_S and not dry_run:
            sig = signal.SIGKILL if age > RUN_LIMIT_S + KILL_AFTER_S else signal.SIGTERM
            os.killpg(lock["pid"], sig)
            log.append(f"run for #{lock['issue']} over 90 min: sent {sig.name}")
    return live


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
    for p in gh_json("pr", "list", "-R", REPO, "--state", "open", "--json", "number,headRefName,headRefOid,labels"):
        m = re.match(r"(\d+)-", p["headRefName"])
        if not m or int(m.group(1)) not in ready:
            continue  # not an agent PR
        n, head, issue = p["number"], p["headRefOid"], int(m.group(1))
        checks = [r for r in pages(f"repos/{REPO}/commits/{head}/check-runs", "check_runs")
                  if r["name"] not in OWN_JOBS]
        comments = pages(f"repos/{REPO}/issues/{n}/comments?per_page=100")
        pushed = min((c["started_at"] for c in checks), default="9999")  # CI starts when GitHub receives the push
        requested = any(c["user"]["login"] == OWNER and (c["body"] or "").strip().startswith("@codex review")
                        and c["created_at"] >= pushed for c in comments)
        rounds, tried = fix_markers(comments, head)
        prs.append(PR(n, issue, p["headRefName"], {l["name"] for l in p["labels"]}, ci_state(checks),
                      verdict(head, latest_codex_state(comments)), requested, rounds, tried, issue in live))
    with_pr = {p.issue for p in prs}
    issues = [Issue(n, {l["name"] for l in i["labels"]}, i["issue_dependencies_summary"]["blocked_by"],
                    n in with_pr, n in live, title=i["title"]) for n, i in ready.items()]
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
        i.builds = sum(c["user"]["login"] == OWNER and BUILD_MARKER in (c["body"] or "")
                       for c in pages(f"repos/{REPO}/issues/{i.number}/comments?per_page=100"))


def gateway_up() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", 4002)) == 0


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
    """The worktree checked out on the PR branch (fix) or on any <issue>-... branch (build); created if missing.
    An existing local branch is reused as it is, never reset."""
    have = worktrees_by_branch()
    if branch and branch in have:
        return have[branch]
    if not branch:
        mine = [b for b in have if b.startswith(f"{issue}-")]
        if mine:
            return have[mine[0]]
        branch = slug(issue, title)
    git("fetch", "-q", "origin")
    path = WORKTREES / branch
    if git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).strip():
        git("worktree", "add", "-q", str(path), branch)
    elif git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}", check=False).strip():
        git("worktree", "add", "-q", "--track", "-b", branch, str(path), f"origin/{branch}")
    else:
        git("worktree", "add", "-q", "-b", branch, str(path), "origin/main")
    return path


def start_claude(issue: int, task: str, cwd: Path) -> int:
    (LOGS / "runs").mkdir(parents=True, exist_ok=True)
    (WORKTREES / ".locks").mkdir(parents=True, exist_ok=True)
    out = open(LOGS / "runs" / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{issue}.log", "a")
    prompt = PROMPT.read_text() + f"\n\n## This run\n\n{task}\nWorktree: {cwd}\n"
    proc = subprocess.Popen(["claude", "-p", prompt, "--permission-mode", "auto"], cwd=cwd, stdout=out,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        lock = {"pid": proc.pid, "lstart": started_at(proc.pid), "issue": issue, "started": time.time(), "task": task}
        (WORKTREES / ".locks" / f"{issue}.json").write_text(json.dumps(lock))
    except BaseException:
        os.killpg(proc.pid, signal.SIGKILL)  # never leave a run the next tick can't see
        raise
    return proc.pid


def act(action, prs: List[PR], issues: List[Issue]) -> str:
    kind, n, reason = action
    if kind == "request_review":
        gh_write("pr", "comment", str(n), "-R", REPO, "--body", "@codex review")
        return f"requested Codex review on PR #{n} ({reason})"
    if kind == "needs_owner":
        p = next(p for p in prs if p.number == n)
        body = (f"Dispatcher stopped: {reason}.\n\nDecision: how to continue PR #{n}.\n"
                "Options: fix it by hand or in an interactive session; split the ticket; close the PR.\n"
                "Recommendation: read the open findings on the head commit; the fix loop has not converged.\n"
                f"Blocked until answered: #{p.issue}")
        gh_write("pr", "comment", str(n), "-R", REPO, "--body", body)
        gh_write("pr", "edit", str(n), "-R", REPO, "--add-label", "needs-owner", "--add-assignee", OWNER)
        return f"PR #{n} labelled needs-owner ({reason})"
    if kind == "issue_needs_owner":
        body = (f"Dispatcher stopped: {reason}.\n\nDecision: how to continue #{n}.\n"
                "Options: build it in an interactive session; split or clarify the ticket.\n"
                "Recommendation: read the run logs in ~/Library/Logs/ibkr-dispatcher/runs/ for this issue.\n"
                f"Blocked until answered: #{n}")
        gh_write("issue", "comment", str(n), "-R", REPO, "--body", body)
        gh_write("issue", "edit", str(n), "-R", REPO, "--add-label", "needs-owner", "--add-assignee", OWNER)
        return f"#{n} labelled needs-owner ({reason})"
    if kind == "fix":
        p = next(p for p in prs if p.number == n)
        head = gh_json("pr", "view", str(n), "-R", REPO, "--json", "headRefOid")["headRefOid"]
        cwd = worktree_for(p.issue, p.branch, "")
        gh_write("pr", "comment", str(n), "-R", REPO, "--body",
                 f"{MARKER.format(sha=head)}\nDispatcher: started {reason} on `{head[:7]}`.")
        pid = start_claude(p.issue, f"Fix PR #{n} (branch {p.branch}) for issue #{p.issue}: {reason}.", cwd)
        return f"started fix run for PR #{n} (pid {pid}; {reason})"
    if kind == "build":
        i = next(i for i in issues if i.number == n)
        cwd = worktree_for(n, None, i.title)
        gh_write("issue", "comment", str(n), "-R", REPO, "--body",
                 f"{BUILD_MARKER}\nDispatcher: started build run {i.builds + 1} of {MAX_BUILDS} ({reason}).")
        pid = start_claude(n, f"Build issue #{n}: {i.title}.", cwd)
        return f"started build run for #{n} (pid {pid}; {reason})"
    return "idle"


def tick(dry_run: bool) -> str:
    notes: List[str] = []
    live = sweep_locks(notes, dry_run)
    prs, issues = read_github(live)
    add_depths(issues)
    gw = gateway_up()
    actions = decide(prs, issues, gw, len(live))
    state = (f"runs={len(live)}/{MAX_RUNS} gateway={'up' if gw else 'down'} prs="
             + (",".join(f"#{p.number}:ci-{p.ci}/codex-{p.codex[0]}/r{p.rounds}{'/locked' if p.locked else ''}"
                         for p in prs) or "-"))
    done = [f"would {a[0]} {a[1] or ''} {a[2]}".strip() if dry_run else act(a, prs, issues) for a in actions]
    return f"{state} | {'; '.join(notes + done)}"


def main(dry_run=False):
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(LOGS / ".tick.lock", "w") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one tick at a time, launchd or manual
        except BlockingIOError:
            body = "busy | another tick is running"
        else:
            try:
                body = tick(dry_run)
            except Exception as e:  # one bad tick must not stop the next one
                body = f"error | {type(e).__name__}: {e}"
    line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} | {body}"
    with open(LOGS / "ticks.log", "a") as f:
        f.write(line + "\n")
    print(line)


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
