"""Merge gate: one current card per PR, built from facts about its head commit.

CI runs `python3 scripts/merge_gate.py <pr>` from the default branch. It:
- sets the `codex-review` commit status on the head commit,
- writes or updates the PR's merge card comment,
- adds or removes the `merge-ready` label,
- pings the owner once per head commit when the PR becomes ready.
The builder writes the PR body; everything else on the card comes from GitHub.
"""

import json
import os
import re
import subprocess
import sys

from scripts.review_currency import latest_state, verdict

OWNER = "algoSiliguri"
CARD = "<!-- merge-card -->"
PING = "<!-- merge-ready-ping {sha} -->"
OWN_JOBS = {"gate"}
OWNER_SECTIONS = ["What changed", "Not verified", "Decision you're accepting"]


def sections(body):
    parts = re.split(r"^## +(.+?)\s*$", body or "", flags=re.M)
    return {parts[i].strip(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def gate(f):
    """Pure decision: facts in, {ready, reasons, card} out."""
    reasons = []
    checks = f["checks"]
    if not checks:
        reasons.append("CI has not run on this commit")
    for c in checks:
        if c["status"] != "completed":
            reasons.append(f"CI `{c['name']}` still running")
        elif c["conclusion"] not in ("success", "skipped", "neutral"):
            reasons.append(f"CI `{c['name']}` {c['conclusion']}")
    codex_state, codex_msg = f["codex"]
    if codex_state != "success":
        reasons.append(codex_msg)
    if f["open_threads"]:
        reasons.append(f"{f['open_threads']} review thread(s) unresolved")
    if f.get("threads_truncated"):
        reasons.append("more than 100 review threads: check them by hand")
    for n in f["open_blockers"]:
        reasons.append(f"merge #{n} first: its issue blocks this one")
    ready = not reasons

    s = sections(f["body"])
    sha = f["head"][:7]
    lines = [CARD, f"## {'✅ Ready to merge' if ready else '⏳ Not ready yet'}",
             f"Facts for commit `{sha}` (refreshed on every push, CI result and Codex review):", ""]
    lines += [f"- {r}" for r in reasons] or [f"- CI green, Codex clean, no open threads, nothing blocking."]
    for name in OWNER_SECTIONS:
        lines += ["", f"**{name}**", s.get(name) or "_(not filled in)_"]
    lines += ["", "Acceptance criteria and their tests: see **Evidence** in the PR description."]
    if f["other_ready"]:
        lines += ["", "Also ready to merge: " + ", ".join(f"#{n}" for n in f["other_ready"])]
    return {"ready": ready, "reasons": reasons, "card": "\n".join(lines)}


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def threads_query(owner, name, pr):
    return (f'{{repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{pr})'
            "{reviewThreads(first:100){pageInfo{hasNextPage}nodes{isResolved}}}}}")


def count_open_threads(response):
    """(open threads, truncated). Fails closed: a second page means we didn't see them all."""
    threads = response["data"]["repository"]["pullRequest"]["reviewThreads"]
    return sum(not t["isResolved"] for t in threads["nodes"]), threads["pageInfo"]["hasNextPage"]


def collect(repo, pr):
    p = gh("api", f"repos/{repo}/pulls/{pr}")
    head = p["head"]["sha"]
    runs = [r for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/check-runs")
            for r in page["check_runs"] if r["name"] not in OWN_JOBS]
    comments = gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments")
    owner, name = repo.split("/")
    threads = gh("api", "graphql", "-f", f"query={threads_query(owner, name, pr)}")
    open_threads, truncated = count_open_threads(threads)
    blockers = []
    for issue in re.findall(r"(?i)\bcloses #(\d+)", p["body"] or ""):
        for b in gh("api", f"repos/{repo}/issues/{issue}/dependencies/blocked_by") or []:
            if b["state"] == "open":
                blockers.append(b["number"])
    ready_prs = gh("api", f"repos/{repo}/issues?labels=merge-ready&state=open") or []
    return p, comments, {
        "pr": pr, "head": head, "body": p["body"] or "",
        "checks": [{"name": r["name"], "status": r["status"], "conclusion": r["conclusion"]} for r in runs],
        "codex": list(verdict(head, latest_state(comments))),
        "open_threads": open_threads, "threads_truncated": truncated, "open_blockers": blockers,
        "other_ready": [i["number"] for i in ready_prs if "pull_request" in i and i["number"] != pr],
    }


def main(repo, pr):
    p, comments, f = collect(repo, pr)
    if p["state"] != "open" or p["draft"]:
        return
    result = gate(f)
    head = f["head"]
    gh("api", f"repos/{repo}/statuses/{head}", "-f", f"state={f['codex'][0]}",
       "-f", "context=codex-review", "-f", f"description={f['codex'][1][:140]}")
    flat = [c for page in comments for c in page]
    mine = [c for c in flat if c["user"]["login"] == "github-actions[bot]"]
    card = next((c for c in mine if CARD in c["body"]), None)
    payload = json.dumps({"body": result["card"]})
    if card:
        gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{card['id']}", "--input", "-", data=payload)
    else:
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=payload)
    labels = {l["name"] for l in p["labels"]}
    if result["ready"] and "merge-ready" not in labels:
        gh("api", f"repos/{repo}/issues/{pr}/labels", "-f", "labels[]=merge-ready")
    if not result["ready"] and "merge-ready" in labels:
        gh("api", "-X", "DELETE", f"repos/{repo}/issues/{pr}/labels/merge-ready")
    ping = PING.format(sha=head)
    if result["ready"] and not any(ping in c["body"] for c in mine):
        body = f"{ping}\n@{OWNER} #{pr} is ready to merge (commit `{head[:7]}`). Read the merge card above."
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))
    print(f"#{pr} {head[:7]} ready={result['ready']} {result['reasons']}")


if __name__ == "__main__":
    main(os.environ["REPO"], int(sys.argv[1]))
