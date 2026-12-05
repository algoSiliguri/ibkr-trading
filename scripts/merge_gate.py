"""Merge gate: a PR is ready when CI passed, Codex reviewed its head commit with nothing unresolved, and it doesn't
conflict with main.

Runs from the default branch (so a PR can't change its judge) when CI finishes or Codex comments. It sets the
`codex-review` commit status, adds or removes the `merge-ready` label, and pings the owner once per head commit.
The PR description (template) is what the owner reads; the gate adds no card of its own.
"""

import json
import os
import subprocess
import sys
import time

from scripts.review_currency import latest_state, verdict

OWNER = "algoSiliguri"
PING = "<!-- merge-ready-ping {sha} -->"
OWN_JOBS = {"gate", "gate-targets"}


def gate(checks, codex, mergeable=True):
    """Pure decision: (check runs on the head commit, Codex verdict, GitHub's mergeable) -> reasons it is not ready."""
    reasons = [] if checks else ["CI has not run on this commit"]
    if mergeable is False:
        reasons.append("conflicts with main")
    elif mergeable is None:
        reasons.append("GitHub has not finished checking for conflicts")
    for c in checks:
        if c["status"] != "completed":
            reasons.append(f"CI `{c['name']}` still running")
        elif c["conclusion"] not in ("success", "skipped", "neutral"):
            reasons.append(f"CI `{c['name']}` {c['conclusion']}")
    if codex[0] != "success":
        reasons.append(codex[1])
    return reasons


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def main(repo, pr):
    p = gh("api", f"repos/{repo}/pulls/{pr}")
    for _ in range(6):  # GitHub computes mergeability lazily after main or the PR moves
        if p["mergeable"] is not None:
            break
        time.sleep(5)
        p = gh("api", f"repos/{repo}/pulls/{pr}")
    if p["state"] != "open" or p["draft"]:
        return
    head = p["head"]["sha"]
    # Both the push run and the pull_request run (which tests the merge commit) report on the head SHA.
    checks = [r for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/check-runs")
              for r in page["check_runs"] if r["name"] not in OWN_JOBS]
    comments = [c for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments") for c in page]
    codex = verdict(head, latest_state(comments))
    reasons = gate(checks, codex, p["mergeable"])
    gh("api", f"repos/{repo}/statuses/{head}", "-f", f"state={codex[0]}",
       "-f", "context=codex-review", "-f", f"description={codex[1][:140]}")
    labelled = any(l["name"] == "merge-ready" for l in p["labels"])
    if not reasons and not labelled:
        gh("api", f"repos/{repo}/issues/{pr}/labels", "-f", "labels[]=merge-ready")
    if reasons and labelled:
        gh("api", "-X", "DELETE", f"repos/{repo}/issues/{pr}/labels/merge-ready")
    ping = PING.format(sha=head)
    if not reasons and not any(ping in c["body"] and c["user"]["login"] == "github-actions[bot]" for c in comments):
        body = f"{ping}\n@{OWNER} #{pr} is ready to merge: CI green and Codex clean on `{head[:7]}`."
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))
    print(f"#{pr} {head[:7]} ready={not reasons} {reasons}")


if __name__ == "__main__":
    main(os.environ["REPO"], int(sys.argv[1]))
