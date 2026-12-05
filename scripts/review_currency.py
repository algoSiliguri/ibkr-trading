"""Decide the `codex-review` commit status from Codex's PR summary comment.

Usage (CI): review_currency.py <head-sha> <comments.json>
comments.json is `gh api --paginate --slurp repos/.../issues/<pr>/comments`.
Prints "<state>\t<message>"; state is success, pending or failure.
"""

import json
import re
import sys

CODEX = "chatgpt-codex-connector[bot]"
STATE = re.compile(r"<!-- codex-review-state:v1 (\{.*?\}) -->")


def latest_state(comments):
    """Codex's latest review state, from a flat list or a list of pages."""
    flat = [c for page in comments for c in page] if comments and isinstance(comments[0], list) else comments
    for c in reversed(flat):
        if c["user"]["login"] == CODEX and (m := STATE.search(c["body"] or "")):
            return json.loads(m.group(1)).get("code_review") or {}
    return None


def verdict(head, review):
    if not review:
        return "pending", "No Codex review yet"
    if review.get("commit_sha") != head:
        return "pending", f"Codex review is stale (reviewed {str(review.get('commit_sha'))[:7]}, head {head[:7]})"
    if review.get("status") != "completed":
        return "pending", f"Codex review {review.get('status')}"
    if review.get("has_unresolved_findings"):
        return "failure", "Codex has unresolved findings on this commit"
    return "success", "Codex reviewed this commit: no open findings"


if __name__ == "__main__":
    head, path = sys.argv[1], sys.argv[2]
    with open(path) as f:
        state, message = verdict(head, latest_state(json.load(f)))
    print(f"{state}\t{message}")
