"""A PR is merge-ready only when CI passed and Codex reviewed its head commit with nothing unresolved."""

from pathlib import Path

from scripts.merge_gate import gate

GREEN = [{"name": "test", "status": "completed", "conclusion": "success"}]
CLEAN = ("success", "Codex reviewed this commit: no open findings")
WORKFLOW = (Path(__file__).resolve().parents[1] / ".github/workflows/merge-gate.yml").read_text()


def test_ci_green_and_codex_clean_is_ready():
    assert gate(GREEN, CLEAN) == []


def test_failing_or_running_ci_blocks():
    for check in ({"name": "test", "status": "completed", "conclusion": "failure"},
                  {"name": "test", "status": "in_progress", "conclusion": None}):
        assert gate([check], CLEAN)


def test_one_failing_run_among_green_ones_blocks():
    # The push run and the pull_request (merge-commit) run both report on the head SHA.
    failing = {"name": "test", "status": "completed", "conclusion": "failure"}
    assert gate(GREEN + [failing], CLEAN) == ["CI `test` failure"]


def test_no_ci_at_all_blocks():
    assert gate([], CLEAN) == ["CI has not run on this commit"]


def test_stale_or_unclean_codex_blocks_with_its_reason():
    assert gate(GREEN, ("pending", "Codex review is stale")) == ["Codex review is stale"]


def test_gate_runs_when_ci_finishes_or_codex_comments():
    assert "workflow_run:" in WORKFLOW and "issue_comment:" in WORKFLOW
    assert "chatgpt-codex-connector[bot]" in WORKFLOW


def test_gate_runs_serialize_per_pr():
    assert "group: gate-${{ github.event.pull_request.number || github.event.issue.number || github.event.workflow_run.pull_requests[0].number" in WORKFLOW


def test_a_new_push_reruns_the_gate():
    assert "pull_request:" in WORKFLOW and "synchronize" in WORKFLOW
    assert "github.event_name == 'pull_request'" in WORKFLOW


def test_conflict_with_main_blocks():
    assert gate(GREEN, CLEAN, mergeable=False) == ["conflicts with main"]


def test_unknown_mergeability_blocks_until_github_has_checked():
    assert gate(GREEN, CLEAN, mergeable=None) == ["GitHub has not finished checking for conflicts"]
    assert gate(GREEN, CLEAN, mergeable=True) == []


def test_gate_reruns_for_every_open_pr_when_main_moves():
    assert "push:" in WORKFLOW and "branches: [main]" in WORKFLOW
    assert "github.event_name == 'push'" in WORKFLOW
    assert "gh pr list" in WORKFLOW  # a push to main has no PR of its own: every open PR is judged again
