"""The codex-review status is green only for a finished, clean review of the head commit."""

import json

from scripts.review_currency import latest_state, verdict

HEAD = "a" * 40
OLD = "b" * 40


def summary(sha, status="completed", unresolved=False):
    state = {"code_review": {"commit_sha": sha, "has_any_findings": unresolved,
                             "has_unresolved_findings": unresolved, "status": status}}
    return f"<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 {json.dumps(state)} -->\nbody"


def comment(body, login="chatgpt-codex-connector[bot]"):
    return {"user": {"login": login}, "body": body}


def test_no_codex_comment_is_pending():
    assert verdict(HEAD, latest_state([comment("@codex review", "algoSiliguri")])) == ("pending", "No Codex review yet")


def test_clean_review_of_head_is_success():
    assert verdict(HEAD, latest_state([comment(summary(HEAD))]))[0] == "success"


def test_review_of_older_commit_is_stale():
    state, message = verdict(HEAD, latest_state([comment(summary(OLD))]))
    assert state == "pending" and "stale" in message


def test_running_review_is_pending():
    assert verdict(HEAD, latest_state([comment(summary(HEAD, status="running"))]))[0] == "pending"


def test_unresolved_findings_fail():
    assert verdict(HEAD, latest_state([comment(summary(HEAD, unresolved=True))]))[0] == "failure"


def test_latest_codex_comment_wins_across_pages():
    pages = [[comment(summary(OLD, unresolved=True))], [comment("thanks", "algoSiliguri"), comment(summary(HEAD))]]
    assert verdict(HEAD, latest_state(pages))[0] == "success"


def test_lookalike_comment_from_someone_else_is_ignored():
    assert verdict(HEAD, latest_state([comment(summary(HEAD), login="mallory")]))[0] == "pending"
