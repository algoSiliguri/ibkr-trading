"""Door check: every opened or edited issue is checked against its type, so malformed tickets never reach a build.

Types: agent ticket, run ticket, spec, decision. Runs from the default branch (an issue edit can't change its judge).
On failure it comments the exact problems, adds `needs-triage` and removes `ready-for-agent`; on a later clean pass
it removes `needs-triage`. Repairs are metadata only (labels, links, criterion numbering).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

MARKER = "<!-- door-check -->"
ALLOWLIST = Path(__file__).resolve().parent / "run_allowlist.json"
CRITERION = re.compile(r"^\s*-\s*\[[ xX]\]\s*(.*)$")
NUMBERED = re.compile(r"^AC(\d+):\s*\S")


def load_allowlist():
    return json.loads(ALLOWLIST.read_text())


def issue_type(title, body):
    """spec / decision / run / agent. An explicit `Type: <t>` line in the body wins."""
    m = re.search(r"^\s*Type:\s*(agent|run|spec|decision)\s*$", body, re.M | re.I)
    if m:
        return m.group(1).lower()
    if re.match(r"\s*spec\b\s*:", title, re.I):
        return "spec"
    if re.search(r"^\s*\**Decision\**\s*:", body, re.M | re.I):
        return "decision"
    if re.search(r"^#+\s*What to run\b", body, re.M | re.I) or re.search(r"^\s*Run target:", body, re.M | re.I):
        return "run"
    return "agent"


def criteria(body):
    """The checkbox lines under the acceptance criteria heading, as text."""
    m = re.search(r"^#+\s*Acceptance criteria\s*$(.*?)(?=^#+\s|\Z)", body, re.M | re.S | re.I)
    return [c.group(1) for line in (m.group(1).splitlines() if m else []) if (c := CRITERION.match(line))]


def body_blockers(body):
    """Issue numbers named by `Blocked by:` lines or a `## Blocked by` section."""
    nums = set()
    for m in re.finditer(r"^\s*(?:[-*]\s*)?\**Blocked by\**:?\**[ \t]*(.*)$", body, re.M | re.I):
        nums |= {int(n) for n in re.findall(r"#(\d+)", m.group(1))}
    for m in re.finditer(r"^#+\s*Blocked by\s*$(.*?)(?=^#+\s|\Z)", body, re.M | re.S | re.I):
        nums |= {int(n) for n in re.findall(r"#(\d+)", m.group(1))}
    return nums


def run_target(body):
    m = re.search(r"^\s*Run target:\s*`?([\w.-]+)`?\s*$", body, re.M | re.I)
    return m.group(1) if m else None


def check(title, body, labels, native_blockers, allowlist):
    """Pure decision: the problems with one issue (empty when it passes)."""
    body = body or ""
    kind = issue_type(title, body)
    problems = []
    if kind in ("agent", "run"):
        crit = criteria(body)
        if not crit:
            problems.append("No acceptance criteria: add a checklist under `## Acceptance criteria`.")
        for i, text in enumerate(crit, 1):
            m = NUMBERED.match(text)
            if not m or int(m.group(1)) != i:
                problems.append(f"Criterion {i} must start `AC{i}:` (found `{text[:40]}`).")
    if kind == "decision":
        for word, nxt in (("Decision", "Options|Recommendation"), ("Options", "Recommendation|Decision"),
                          ("Recommendation", "Options|Decision")):
            m = re.search(rf"^\s*\**{word}\**\s*:(.*?)(?=^\s*\**(?:{nxt}|Blocked until answered)\**\s*:|\Z)", body,
                          re.M | re.S | re.I)
            if not m:
                problems.append(f"Decision issue is missing its `{word}:` line.")
            elif not m.group(1).strip():
                problems.append(f"Decision issue has an empty `{word}:` field.")
    named = body_blockers(body)
    for n in sorted(named - native_blockers):
        problems.append(f"Body says blocked by #{n} but no native blocking link exists.")
    for n in sorted(native_blockers - named):
        problems.append(f"Native blocking link to #{n} is not named in a `Blocked by:` line in the body.")
    if "needs-gateway" in labels and kind != "run":
        problems.append("`needs-gateway` is only for run tickets.")
    if kind == "run":
        if "needs-gateway" not in labels:
            problems.append("Run tickets need the `needs-gateway` label.")
        target = run_target(body)
        if target is None:
            problems.append("Run ticket names no target: add a `Run target: <name>` line.")
        elif target not in allowlist:
            problems.append(f"Run target `{target}` is not in scripts/run_allowlist.json ({', '.join(sorted(allowlist))}).")
    return problems


def comment_body(problems):
    return MARKER + "\nDoor check failed:\n" + "\n".join(f"- {p}" for p in problems)


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def apply(repo, n, problems, labels, comments):
    """Side effects: comment (once per distinct problem list), then fix the labels."""
    if problems:
        text = comment_body(problems)
        last = next((c["body"] for c in reversed(comments) if c["body"].startswith(MARKER)), None)
        if last != text:
            gh("api", f"repos/{repo}/issues/{n}/comments", "-f", f"body={text}")
        if "needs-triage" not in labels:
            gh("api", f"repos/{repo}/issues/{n}/labels", "-f", "labels[]=needs-triage")
        if "ready-for-agent" in labels:
            gh("api", "-X", "DELETE", f"repos/{repo}/issues/{n}/labels/ready-for-agent")
    elif "needs-triage" in labels:
        gh("api", "-X", "DELETE", f"repos/{repo}/issues/{n}/labels/needs-triage")


def main(n):
    repo = os.environ["REPO"]
    issue = gh("api", f"repos/{repo}/issues/{n}")
    if "pull_request" in issue or issue["state"] != "open":
        return
    labels = {x["name"] for x in issue["labels"]}
    pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{n}/dependencies/blocked_by") or []
    native = {b["number"] for page in pages for b in page}
    comments = [c for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{n}/comments") for c in page]
    problems = check(issue["title"], issue["body"], labels, native, load_allowlist())
    apply(repo, n, problems, labels, comments)
    print(f"#{n}: " + ("; ".join(problems) if problems else "ok"))


def sweep():
    """Recheck every open issue (catches repairs that raise no issue event, like a native link change)."""
    repo = os.environ["REPO"]
    for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues?state=open&per_page=100") or []:
        for i in page:
            if "pull_request" not in i:
                main(i["number"])


if __name__ == "__main__":
    sweep() if sys.argv[1] == "all" else main(int(sys.argv[1]))
