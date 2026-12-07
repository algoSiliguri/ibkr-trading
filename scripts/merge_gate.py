"""Merge gate: a PR is ready when CI passed, Codex reviewed its head commit with nothing unresolved, and it doesn't
conflict with main.

Runs from the default branch (so a PR can't change its judge) when CI finishes or Codex comments. It sets the
`codex-review` commit status, adds or removes the `merge-ready` label, and pings the owner once per head commit.
The ping is the PR's own top answer plus the spec it is part of; the gate adds no card of its own.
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


def gate(checks, codex, mergeable=True, risk_class=None, answer=None):
    """Pure decision: (check runs on the head commit, Codex verdict, GitHub's mergeable, the PR's risk class and
    the kind of its top answer) -> reasons it is not ready."""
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
    if risk_class == "changes guardrails" and answer == "nothing":
        reasons.append('changes guardrails but the PR answers "Nothing, merge"; it must answer "Look at this"')
    return reasons


ANSWER_HEADING = re.compile(r"^#+\s*What do you need from me\?\s*$", re.I | re.M)


def top_answer(body):
    """The PR's answer to "What do you need from me?": its first three non-empty lines, up to the next heading."""
    m = ANSWER_HEADING.search(body or "")
    if not m:
        return ""
    lines = []
    for line in re.sub(r"<!--.*?-->", "", body[m.end():], flags=re.S).splitlines():
        if line.startswith(("#", "<details")):
            break
        if line.strip():
            lines.append(line.strip())
    return "\n".join(lines[:3])


def answer_kind(body):
    """nothing / decision / look, from how the top answer starts; None when it is missing or unrecognised."""
    first = re.sub(r"[*_`>\s]+", " ", top_answer(body).split("\n")[0]).strip().lower()
    for kind, start in (("nothing", "nothing"), ("decision", "a decision"), ("look", "look at this")):
        if first.startswith(start):
            return kind
    return None


GUARDRAILS = [".github/*", "scripts/merge_gate.py", "scripts/review_currency.py", "scripts/door_check.py", "scripts/run_allowlist.json", "scripts/dispatch*", "scripts/install_dispatcher.sh",
              "tests/test_safety.py", "AGENTS.md", "PRODUCT.md", ".agents/skills/*",
              # Verification harness (ADR 0003): invariants and step 1 integrity rules hold across every variant.
              "tests/invariants/*", "tests/conftest.py", "tests/test_no_silent_skips.py", "tests/test_variants.py",
              "tests/test_pool_verdict.py", "docs/adr/0003-verification-harness.md"]
RESULTS = ["research/*", "barstore/*"]  # fnmatch's * crosses "/", so these cover whole trees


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


def part_of(issue, parent):
    """The spec's title in plain words, or the ticket's own title when there is no spec."""
    title = parent["title"] if parent else issue["title"]
    title = re.sub(r"\s*\(readiness step \d+\)\s*$", "", title)
    return re.sub(r"^spec:\s*", "", title, flags=re.I)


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


def ping_body(sha, pr, part, answer, order):
    text = (f"{PING.format(sha=sha)}\n@{OWNER} #{pr} is ready to merge.\n\n{answer}\n\nPart of: {part}")
    if len(order) > 1:
        text += f"\n\nMerge order ({len(order)} merge-ready): " + ", ".join(f"#{n}" for n in order) + f". Merge #{order[0]} first."
    return text


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def info(repo, pr):
    """Part-of title and ordering key for one PR, from GitHub links."""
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
    line = part_of(issue, parent) if issue else "the linked issue could not be found"
    return {"number": pr, "risk": risk(files), "line": line, "body": p["body"], "spec": parent["number"] if parent else None,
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
    files = [x for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr}/files") for f in page
             for x in (f["filename"], f.get("previous_filename")) if x]
    reasons = gate(checks, codex, p["mergeable"], risk(files), answer_kind(p["body"]))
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
        body = ping_body(head, pr, mine["line"], top_answer(mine["body"]) or "(the PR has no answer to \"What do you need from me?\")", merge_order([mine, *others]))
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))
    print(f"#{pr} {head[:7]} ready={not reasons} {reasons}")


if __name__ == "__main__":
    main(os.environ["REPO"], int(sys.argv[1]))
