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




def test_a_new_push_reruns_the_gate():
    assert "pull_request:" in WORKFLOW and "synchronize" in WORKFLOW
    assert "github.event_name == 'pull_request'" in WORKFLOW


def test_conflict_with_main_blocks():
    assert gate(GREEN, CLEAN, mergeable=False) == ["conflicts with main"]


def test_unknown_mergeability_blocks_until_github_has_checked():
    assert gate(GREEN, CLEAN, mergeable=None) == ["GitHub has not finished checking for conflicts"]
    assert gate(GREEN, CLEAN, mergeable=True) == []


def test_gate_reruns_for_every_open_pr_when_main_moves_and_on_a_schedule():
    import yaml

    wf = yaml.safe_load(WORKFLOW)
    on = wf[True]  # YAML reads the key `on` as True
    assert on["push"]["branches"] == ["main"] and on["schedule"]
    assert "gh pr list" in WORKFLOW and "--limit 1000" in WORKFLOW  # every open PR, not the first 30


def test_every_trigger_judges_each_pr_in_one_per_pr_queue():
    import yaml

    gate_job = yaml.safe_load(WORKFLOW)["jobs"]["gate"]
    assert gate_job["concurrency"]["group"] == "gate-${{ matrix.pr }}"
    assert gate_job["strategy"]["fail-fast"] is False
    assert gate_job["name"] == "gate"  # matches OWN_JOBS, so the gate's own runs never count as CI


class FakeGitHub:
    """Answers the gate's gh calls; `mergeable` values are served in turn for each read of the PR."""

    def __init__(self, mergeable, labels=("merge-ready",)):
        self.mergeable, self.labels, self.calls = list(mergeable), list(labels), []

    def __call__(self, *args, data=None):
        self.calls.append(args)
        path = args[-1] if args[0] == "api" and not args[-1].startswith(("state=", "labels[]", "description=")) else ""
        if args[:2] == ("api", "repos/o/r/pulls/31"):
            m = self.mergeable.pop(0) if len(self.mergeable) > 1 else self.mergeable[0]
            return {"state": "open", "draft": False, "head": {"sha": "abc"}, "mergeable": m,
                    "labels": [{"name": n} for n in self.labels]}
        if "check-runs" in path:
            return [{"check_runs": GREEN}]
        if path.endswith("/comments"):
            state = '<!-- codex-review-state:v1 {"code_review": {"commit_sha": "abc", "status": "completed", ' \
                    '"has_unresolved_findings": false}} -->'
            return [[{"user": {"login": "chatgpt-codex-connector[bot]"}, "body": state}]]
        return None

    def deleted_label(self):
        return ("api", "-X", "DELETE", "repos/o/r/issues/31/labels/merge-ready") in self.calls

    def pr_reads(self):
        return sum(1 for c in self.calls if c[:2] == ("api", "repos/o/r/pulls/31"))


def test_gate_rereads_unknown_mergeability_then_removes_merge_ready_on_conflict(monkeypatch):
    import scripts.merge_gate as mg

    fake = FakeGitHub([None, None, False])
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg.time, "sleep", lambda s: None)
    mg.main("o/r", 31)
    assert fake.pr_reads() == 3 and fake.deleted_label()


def test_gate_gives_up_waiting_and_treats_unknown_as_not_ready(monkeypatch):
    import scripts.merge_gate as mg

    fake = FakeGitHub([None])
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg.time, "sleep", lambda s: None)
    mg.main("o/r", 31)
    assert fake.pr_reads() == 7 and fake.deleted_label()


def test_gate_keeps_merge_ready_for_a_clean_mergeable_pr(monkeypatch):
    import scripts.merge_gate as mg

    fake = FakeGitHub([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert not fake.deleted_label()
