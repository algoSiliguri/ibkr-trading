"""The merge card is ready only when every fact about the head commit is green."""

from scripts.merge_gate import gate, sections

HEAD = "c" * 40
BODY = """Closes #6

## What changed
Stores AAPL bars.

## Evidence
| AC | Test |
|---|---|
| 1 | test_x |

## Not verified
Real 2-year pull.

## Decision you're accepting
None.
"""


def facts(**over):
    base = {
        "pr": 9, "head": HEAD, "body": BODY,
        "checks": [{"name": "test", "status": "completed", "conclusion": "success"}],
        "codex": ["success", "Codex reviewed this commit: no open findings"],
        "open_threads": 0, "open_blockers": [], "other_ready": [],
    }
    base.update(over)
    return base


def test_all_green_is_ready():
    result = gate(facts())
    assert result["ready"] and "Ready to merge" in result["card"]


def test_card_shows_the_owner_sections_and_commit():
    card = gate(facts())["card"]
    assert "Stores AAPL bars." in card and "Real 2-year pull." in card and "None." in card and HEAD[:7] in card


def test_failing_or_running_ci_blocks():
    for check in ({"name": "test", "status": "completed", "conclusion": "failure"},
                  {"name": "test", "status": "in_progress", "conclusion": None}):
        assert not gate(facts(checks=[check]))["ready"]


def test_no_ci_at_all_blocks():
    assert not gate(facts(checks=[]))["ready"]


def test_stale_or_unclean_codex_blocks():
    result = gate(facts(codex=["pending", "Codex review is stale"]))
    assert not result["ready"] and "Codex review is stale" in result["card"]


def test_open_review_thread_blocks():
    assert not gate(facts(open_threads=1))["ready"]


def test_open_blocker_blocks_and_names_merge_order():
    result = gate(facts(open_blockers=[5]))
    assert not result["ready"] and "#5" in result["card"]


def test_other_ready_prs_are_listed():
    assert "#11" in gate(facts(other_ready=[11]))["card"]


def test_sections_reads_pr_template_headings():
    s = sections(BODY)
    assert s["What changed"] == "Stores AAPL bars." and s["Decision you're accepting"] == "None."


def test_threads_query_is_well_formed():
    from scripts.merge_gate import threads_query
    q = threads_query("o", "r", 4)
    assert q.count("{") == q.count("}") and "pullRequest(number:4)" in q


def test_more_review_threads_than_one_page_fails_closed():
    from scripts.merge_gate import count_open_threads
    page = {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": True}, "nodes": [{"isResolved": True}] * 100}}}}}
    open_threads, truncated = count_open_threads(page)
    assert (open_threads, truncated) == (0, True)
    assert not gate(facts(threads_truncated=True))["ready"]


def test_threads_query_asks_for_page_info():
    from scripts.merge_gate import threads_query
    assert "hasNextPage" in threads_query("o", "r", 4)


def test_closing_a_blocking_issue_refreshes_open_prs():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/merge-gate.yml").read_text()
    assert "issues:" in workflow and "closed" in workflow and "gh pr list" in workflow


def test_gate_can_be_refreshed_without_a_pr_event():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/merge-gate.yml").read_text()
    assert "workflow_dispatch:" in workflow and "schedule:" in workflow


def test_ci_completion_and_pr_events_share_one_concurrency_group():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/merge-gate.yml").read_text()
    group = next(l for l in workflow.splitlines() if "group: gate-" in l)
    assert "workflow_run.pull_requests[0].number" in group and "head_sha" not in group
    assert "cancel-in-progress: false" in workflow
