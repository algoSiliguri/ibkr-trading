"""Local dispatcher: every 5 minutes (launchd), read GitHub and wake Claude only when there is work.

    python3 scripts/dispatch.py            # one tick; appends one line to the tick log
    python3 scripts/dispatch.py --dry-run  # decide and log, change nothing

Rules (AGENTS.md "Agent loop"):
- An agent PR (branch <issue>-..., issue labelled ready-for-agent) with failed CI on its head, or Codex findings on
  its head, gets a fix run, unless 3 fix rounds are done: then it is labelled needs-owner and left alone.
- Nothing wakes for a PR whose CI is running, whose latest `@codex review` Codex hasn't answered, or that is
  labelled merge-ready or needs-owner. A head with no review request gets `@codex review` from this script.
- Otherwise, with fewer than 2 open agent PRs and live runs, build the unblocked ready ticket with the longest
  chain of open tickets behind it (then the oldest); needs-gateway tickets only while 127.0.0.1:4002 listens.
- At most 2 Claude runs at once, one per worktree. A lock holds the run's PID: a dead PID frees it at the next
  tick, and a run alive after 90 minutes is stopped.
"""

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
MAX_RUNS, MAX_ACTIVE, MAX_ROUNDS, RUN_LIMIT_S = 2, 2, 3, 90 * 60
OWN_JOBS = {"gate"}


@dataclass
class PR:
    number: int
    issue: int
    branch: str
    labels: Set[str]
    ci: str                    # none | running | failed | passed
    codex: Tuple[str, str]     # verdict(): success | pending | failure, message
    requested: bool            # an `@codex review` was posted after the head commit
    rounds: int                # fix rounds already done (earlier failing heads)
    locked: bool               # a live Claude run holds its worktree


@dataclass
class Issue:
    number: int
    labels: Set[str]
    blocked_by: int            # open blockers
    has_pr: bool
    locked: bool
    depth: int = 0             # longest chain of open issues it blocks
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


def fix_rounds(runs, codex_states, head) -> int:
    """Earlier heads that needed a fix: CI `check` failed on them, or Codex left findings on them."""
    failed = {r["head_sha"] for r in runs if r["name"] == "check" and r["conclusion"] == "failure"}
    findings = {s.get("commit_sha") for s in codex_states if s.get("has_unresolved_findings")}
    return len((failed | findings) - {head})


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
        if p.ci == "failed":
            reason = "CI failed on the head commit"
        elif p.codex[0] == "failure":
            reason = "Codex left findings on the head commit"
        else:
            if p.codex[0] == "pending" and not p.requested:
                actions.append(("request_review", p.number, p.codex[1]))
            continue
        if p.rounds >= MAX_ROUNDS:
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
                actions.append(("build", best.number, f"longest chain behind it: {best.depth}"))
    return actions or [("idle", None, "")]


def slug(number: int, title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())[:4]
    return "-".join([str(number), *words])


# --- Locks -------------------------------------------------------------------------------------

def lock_alive(pid: int, program: str = "claude") -> bool:
    """True only if the PID runs and is the expected program, so a reused PID can't hold a worktree."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    return program in cmd and "<defunct>" not in cmd


def sweep_locks(log) -> Dict[int, dict]:
    """Drop locks of finished runs, stop runs past the limit; return the live ones by issue number."""
    live = {}
    for f in (WORKTREES / ".locks").glob("*.json"):
        lock = json.loads(f.read_text())
        if not lock_alive(lock["pid"]):
            f.unlink()
            log.append(f"run for #{lock['issue']} ended")
        elif time.time() - lock["started"] > RUN_LIMIT_S:
            os.killpg(lock["pid"], signal.SIGTERM)
            f.unlink()
            log.append(f"run for #{lock['issue']} stopped after 90 min")
        else:
            live[lock["issue"]] = lock
    return live


# --- GitHub reads and writes ------------------------------------------------------------------

def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def pages(path):
    return [x for page in gh("api", "--paginate", "--slurp", path) for x in page]


def codex_states(comments):
    out = []
    for c in comments:
        if c["user"]["login"] == CODEX:
            for m in STATE.finditer(c["body"] or ""):
                out.append(json.loads(m.group(1)).get("code_review") or {})
    return out


def read_github(live: Dict[int, dict]):
    ready = {i["number"]: i for i in pages(f"repos/{REPO}/issues?state=open&labels=ready-for-agent&per_page=100")
             if "pull_request" not in i}
    prs = []
    for p in gh("pr", "list", "-R", REPO, "--state", "open", "--json", "number,headRefName,headRefOid,labels"):
        m = re.match(r"(\d+)-", p["headRefName"])
        if not m or int(m.group(1)) not in ready:
            continue  # not an agent PR
        n, head = p["number"], p["headRefOid"]
        checks = [r for pg in gh("api", "--paginate", "--slurp", f"repos/{REPO}/commits/{head}/check-runs")
                  for r in pg["check_runs"] if r["name"] not in OWN_JOBS]
        comments = pages(f"repos/{REPO}/issues/{n}/comments?per_page=100")
        states = codex_states(comments)
        pushed = gh("api", f"repos/{REPO}/commits/{head}")["commit"]["committer"]["date"]
        requested = any(c["body"].strip().startswith("@codex review") and c["user"]["login"] == OWNER
                        and c["created_at"] >= pushed for c in comments)
        runs = gh("api", f"repos/{REPO}/actions/runs?branch={p['headRefName']}&per_page=100")["workflow_runs"]
        issue = int(m.group(1))
        prs.append(PR(n, issue, p["headRefName"], {l["name"] for l in p["labels"]}, ci_state(checks),
                      verdict(head, states[-1] if states else None), requested,
                      fix_rounds(runs, states, head), issue in live))
    with_pr = {p.issue for p in prs}
    issues = [Issue(n, {l["name"] for l in i["labels"]}, i["issue_dependencies_summary"]["blocked_by"],
                    n in with_pr, n in live, title=i["title"]) for n, i in ready.items()]
    return prs, issues


def add_depths(issues: List[Issue]):
    candidates = [i for i in issues if not i.blocked_by and not i.has_pr]
    if not candidates:
        return
    open_numbers = {i["number"] for i in pages(f"repos/{REPO}/issues?state=open&per_page=100")}
    blocking = {}
    frontier = [i.number for i in candidates]
    while frontier:
        n = frontier.pop()
        if n in blocking:
            continue
        blocking[n] = [b["number"] for b in gh("api", f"repos/{REPO}/issues/{n}/dependencies/blocking")
                       if b["number"] in open_numbers]
        frontier += blocking[n]
    d = depths(blocking)
    for i in candidates:
        i.depth = d.get(i.number, 0)


def gateway_up() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", 4002)) == 0


# --- Actions ---------------------------------------------------------------------------------

def worktree_for(issue: int, branch: Optional[str], title: str) -> Path:
    existing = [p for p in WORKTREES.glob(f"{issue}-*") if p.is_dir()]
    if existing:
        return existing[0]
    subprocess.run(["git", "-C", str(CHECKOUT), "fetch", "-q", "origin"], check=True)
    if branch:  # fix: the PR branch already exists on GitHub
        path = WORKTREES / branch
        subprocess.run(["git", "-C", str(CHECKOUT), "worktree", "add", "-q", "-B", branch, str(path),
                        f"origin/{branch}"], check=True)
    else:
        branch = slug(issue, title)
        path = WORKTREES / branch
        subprocess.run(["git", "-C", str(CHECKOUT), "worktree", "add", "-q", "-b", branch, str(path),
                        "origin/main"], check=True)
    return path


def start_claude(issue: int, task: str, cwd: Path) -> int:
    (LOGS / "runs").mkdir(parents=True, exist_ok=True)
    out = open(LOGS / "runs" / f"{datetime.now():%Y%m%d-%H%M%S}-{issue}.log", "w")
    prompt = PROMPT.read_text() + f"\n\n## This run\n\n{task}\nWorktree: {cwd}\n"
    proc = subprocess.Popen(["claude", "-p", prompt, "--permission-mode", "auto"], cwd=cwd, stdout=out,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (WORKTREES / ".locks").mkdir(parents=True, exist_ok=True)
    (WORKTREES / ".locks" / f"{issue}.json").write_text(
        json.dumps({"pid": proc.pid, "issue": issue, "started": time.time(), "task": task}))
    return proc.pid


def act(action, prs: List[PR], issues: List[Issue]) -> str:
    kind, n, reason = action
    if kind == "request_review":
        gh("pr", "comment", str(n), "-R", REPO, "--body", "@codex review")
        return f"requested Codex review on PR #{n} ({reason})"
    if kind == "needs_owner":
        p = next(p for p in prs if p.number == n)
        body = (f"Stopped: {reason}.\n\nDecision: how to continue PR #{n}.\n"
                "Options: fix it yourself or by hand with an agent; split the ticket; close the PR.\n"
                f"Recommendation: read the open findings on the head commit; the loop has not converged.\n"
                f"Blocked until answered: #{p.issue}")
        gh("pr", "edit", str(n), "-R", REPO, "--add-label", "needs-owner", "--add-assignee", OWNER)
        gh("pr", "comment", str(n), "-R", REPO, "--body", body)
        return f"PR #{n} labelled needs-owner ({reason})"
    if kind == "fix":
        p = next(p for p in prs if p.number == n)
        pid = start_claude(p.issue, f"Fix PR #{n} (branch {p.branch}) for issue #{p.issue}: {reason}.",
                           worktree_for(p.issue, p.branch, ""))
        return f"started fix run for PR #{n} (pid {pid}; {reason})"
    if kind == "build":
        i = next(i for i in issues if i.number == n)
        pid = start_claude(n, f"Build issue #{n}: {i.title}.", worktree_for(n, None, i.title))
        return f"started build run for #{n} (pid {pid}; {reason})"
    return "idle"


def main(dry_run=False):
    LOGS.mkdir(parents=True, exist_ok=True)
    notes: List[str] = []
    try:
        live = sweep_locks(notes)
        prs, issues = read_github(live)
        add_depths(issues)
        gw = gateway_up()
        actions = decide(prs, issues, gw, len(live))
        state = (f"runs={len(live)}/{MAX_RUNS} gateway={'up' if gw else 'down'} prs="
                 + (",".join(f"#{p.number}:{p.ci}/{p.codex[0]}{'/locked' if p.locked else ''}" for p in prs) or "-"))
        done = [("would " if dry_run else "") + (act(a, prs, issues) if not dry_run else f"{a[0]} {a[1] or ''} {a[2]}")
                for a in actions]
    except Exception as e:  # one bad tick must not stop the next one
        state, done = "error", [f"{type(e).__name__}: {e}"]
    line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} | {state} | {'; '.join(notes + done)}"
    with open(LOGS / "ticks.log", "a") as f:
        f.write(line + "\n")
    print(line)


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
