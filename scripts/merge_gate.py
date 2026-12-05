"""Merge gate: a PR is ready when CI passed, Codex reviewed its head commit with nothing unresolved, and it doesn't
conflict with main.

Runs from the default branch (so a PR can't change its judge) when CI finishes or Codex comments. It sets the
`codex-review` commit status, adds or removes the `merge-ready` label, and pings the owner once per head commit.
The PR description (template) is what the owner reads; the gate adds no card of its own.
"""

import fnmatch
import json
import os
import re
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


GUARDRAILS = [".github/*", "scripts/merge_gate.py", "scripts/review_currency.py", "scripts/dispatch*", "scripts/install_dispatcher.sh",
              "tests/test_safety.py", "AGENTS.md", "PRODUCT.md", ".agents/skills/*"]
RESULTS = ["research/*", "barstore/*"]  # fnmatch's * crosses "/", so these cover whole trees
RISKS = {
    "changes guardrails": "read the diff yourself",
    "changes results": "run the Try it command and check the output makes sense",
    "plumbing": "merge on green",
}


def risk(files):
    """Highest risk class that applies to the changed file paths."""
    if any(fnmatch.fnmatch(f, g) for f in files for g in GUARDRAILS):
        return "changes guardrails"
    if any(fnmatch.fnmatch(f, g) for f in files for g in RESULTS):
        return "changes results"
    return "plumbing"


def closing_issue(body):
    m = re.search(r"\b(?:closes|fixes|resolves)\s+#(\d+)", body or "", re.I)
    return int(m.group(1)) if m else None


def first_sentence(issue_body):
    """First sentence of the ticket's "What to build" section."""
    m = re.search(r"##\s*What to build\s*\n+(.*?)(?:\n\s*\n|\n##|\Z)", issue_body or "", re.S)
    text = " ".join(m.group(1).split()) if m else ""
    return re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0] if text else ""


def lineage(issue, parent, siblings):
    """One line: where the PR came from. `siblings` = the parent's sub-issues, in order."""
    if parent is None:
        return f"No spec: {issue['title']}"
    m = re.search(r"\(readiness step (\d+)\)", parent["title"])
    step = f"Step {m.group(1)}" if m else "Step ?"
    nums = [s["number"] for s in siblings]
    k = nums.index(issue["number"]) + 1 if issue["number"] in nums else "?"
    return (f"{step} › Spec #{parent['number']} {parent['title']} › ticket {k} of {len(nums)} › "
            f"After this: {first_sentence(issue.get('body'))}")


def merge_order(prs):
    """prs: dicts with number, risk, spec (number or None), ticket (position), created. Guardrails first, then
    ticket order within a spec, then oldest (a spec's PRs sit where its oldest PR would)."""
    oldest = {}
    for p in prs:
        if p["spec"] is not None:
            oldest[p["spec"]] = min(oldest.get(p["spec"], p["created"]), p["created"])

    def key(p):
        slot = oldest[p["spec"]] if p["spec"] is not None else p["created"]
        return (p["risk"] != "changes guardrails", slot, p["spec"] or 0, p["ticket"], p["created"])
    return [p["number"] for p in sorted(prs, key=key)]


def ping_body(sha, pr, line, risk_class, order):
    text = (f"{PING.format(sha=sha)}\n@{OWNER} #{pr} is ready to merge: CI green and Codex clean on `{sha[:7]}`.\n\n"
            f"**Where from:** {line}\n**Risk:** {risk_class}. Action: {RISKS[risk_class]}.")
    if len(order) > 1:
        text += (f"\n**Merge order** ({len(order)} merge-ready): " + ", ".join(f"#{n}" for n in order)
                 + f". Merge #{order[0]} first.")
    return text


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def info(repo, pr):
    """Lineage inputs and ordering key for one PR, from GitHub links."""
    p = gh("api", f"repos/{repo}/pulls/{pr}")
    files = [x for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr}/files") for f in page
             for x in (f["filename"], f.get("previous_filename")) if x]  # a rename touches both paths
    n = closing_issue(p["body"])
    issue = parent = None
    siblings = []
    if n:
        try:
            issue = gh("api", f"repos/{repo}/issues/{n}")
        except subprocess.CalledProcessError as e:
            if "404" not in (e.stderr or ""):
                raise
        try:
            parent = gh("api", f"repos/{repo}/issues/{n}/parent") if issue else None
        except subprocess.CalledProcessError as e:
            if "404" not in (e.stderr or ""):  # 404 means no parent; anything else is a real failure
                raise
            parent = None
        if parent:
            siblings = [s for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{parent['number']}/sub_issues")
                        for s in page]
    nums = [s["number"] for s in siblings]
    line = lineage(issue, parent, siblings) if issue else "No spec: no linked issue found"
    return {"number": pr, "risk": risk(files), "line": line, "spec": parent["number"] if parent else None,
            "ticket": nums.index(n) if n in nums else 0, "created": p["created_at"]}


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
        mine = info(repo, pr)
        if gh("api", f"repos/{repo}/pulls/{pr}")["head"]["sha"] != head:
            return  # pushed while we looked: the next gate run judges the new head
        others = [info(repo, o["number"]) for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues?labels=merge-ready&state=open")
                  for o in page if o["number"] != pr and "pull_request" in o
                  and gh("api", f"repos/{repo}/pulls/{o['number']}")["mergeable"] is True]  # not a stale label
        body = ping_body(head, pr, mine["line"], mine["risk"], merge_order([mine, *others]))
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))
    print(f"#{pr} {head[:7]} ready={not reasons} {reasons}")


if __name__ == "__main__":
    main(os.environ["REPO"], int(sys.argv[1]))
