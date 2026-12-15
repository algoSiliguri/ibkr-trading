"""A PR is merge-ready only when CI passed and Codex reviewed its head commit with nothing unresolved."""

import json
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


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _evidence_is_tested_in_test_evidence_gate(monkeypatch):
    import scripts.merge_gate as mg

    monkeypatch.setattr(mg, "evidence", lambda *a: [])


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
                    "body": "Closes #15\n\n## What do you need from me?\nLook at this. Read the diff.\n\n## Details\nx", "created_at": "2026-12-04T00:00:00Z",
                    "labels": [{"name": n} for n in (*self.labels, "verification-change")]}  # fake PR touches a guardrail file
        if "check-runs" in path:
            return [{"check_runs": GREEN}]
        if path.endswith("/comments"):
            state = '<!-- codex-review-state:v1 {"code_review": {"commit_sha": "abc", "status": "completed", ' \
                    '"has_unresolved_findings": false}} -->'
            return [[{"user": {"login": "chatgpt-codex-connector[bot]"}, "body": state}]]
        if path.endswith("/pulls/31/files"):
            return [[{"filename": "scripts/merge_gate.py"}]]
        if path.endswith("/issues/15"):
            return TICKET
        if path.endswith("/issues/15/parent"):
            return SPEC
        if path.endswith("/issues/14/sub_issues"):
            return [SIBLINGS]
        if "labels=merge-ready" in path:
            return [[]]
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


def test_gate_refuses_merge_ready_for_a_guardrail_pr_answering_nothing(monkeypatch):
    import scripts.merge_gate as mg

    class Fake(FakeGitHub):
        def __call__(self, *a, data=None):
            r = super().__call__(*a, data=data)
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r["body"] = "Closes #15\n\n## What do you need from me?\n**Nothing, merge.** Fine."
            return r

    fake = Fake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert fake.deleted_label()


def test_gate_keeps_merge_ready_for_a_clean_mergeable_pr(monkeypatch):
    import scripts.merge_gate as mg

    fake = FakeGitHub([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert not fake.deleted_label()


def test_real_ping_flow_posts_the_top_answer_and_part_of(monkeypatch):
    import scripts.merge_gate as mg

    posted = {}

    class Recording(FakeGitHub):
        def __call__(self, *a, data=None):
            if data and "--input" in a and a[-3].endswith("/comments"):
                posted["body"] = json.loads(data)["body"]
            return super().__call__(*a, data=data)

    monkeypatch.setattr(mg, "gh", Recording([True], labels=()))
    mg.main("o/r", 31)
    assert "Part of: AAPL baseline backtest with report" in posted["body"]
    assert "Look at this. Read the diff." in posted["body"] and "ticket" not in posted["body"]


# --- ping content -----------------------------------------------------------------------------------------------
from scripts.merge_gate import answer_kind, closing_issue, merge_order, part_of, ping_body, risk, top_answer  # noqa: E402

SPEC = {"number": 14, "title": "Spec: AAPL baseline backtest with report (readiness step 1)"}
TICKET = {"number": 15, "title": "Trades carry entry, stop, target",
          "body": "## Parent\n\n#14\n\n## What to build\n\nEach signal becomes a trade with entry, stop and target. "
                  "More detail follows.\n\n## Acceptance criteria\n- [ ] x"}
SIBLINGS = [{"number": 13}, {"number": 15}, {"number": 16}]


def test_part_of_is_the_spec_title_in_plain_words():
    assert part_of(TICKET, SPEC) == "AAPL baseline backtest with report"


def test_part_of_without_a_parent_spec_falls_back_to_the_ticket_title():
    assert part_of(TICKET, None) == "Trades carry entry, stop, target"


def test_closing_issue_is_read_from_the_pr_body():
    assert closing_issue("Does things.\n\nCloses #40") == 40
    assert closing_issue("no link") is None


def test_each_risk_class_and_highest_wins():
    assert risk(["scripts/merge_gate.py"]) == "changes guardrails"
    assert risk(["scripts/review_currency.py"]) == "changes guardrails"
    assert risk([".github/workflows/x.yml"]) == "changes guardrails"
    assert risk(["scripts/run_executor.py"]) == "changes guardrails"  # runs allowlisted commands (Codex P2, #126)
    assert risk(["research/report.py"]) == "changes results"
    assert risk(["barstore/store.py"]) == "changes results"
    assert risk(["README.md", "src/foo.py"]) == "plumbing"
    assert risk(["src/foo.py"]) == "plumbing"
    assert risk(["src/foo.py", "research/a.py"]) == "changes results"
    assert risk(["research/a.py", "AGENTS.md", "src/foo.py"]) == "changes guardrails"


def test_invariant_and_integrity_tests_are_guardrails():
    """Spec #70: these tests hold the step 1 rules fixed across variants; changing them needs the owner's look."""
    for path in ["tests/invariants/test_i2_mirror.py", "tests/invariants/helpers/bars.py", "tests/conftest.py",
                 "tests/test_no_silent_skips.py", "tests/test_variants.py", "tests/test_pool_verdict.py",
                 "docs/strategies/03-trend-breakout.md",
                 "docs/adr/0001-pessimistic-next-bar-fills.md",
                 "docs/adr/0002-held-out-period-and-variant-registry.md",
                 "docs/adr/0003-verification-harness.md"]:
        assert risk([path]) == "changes guardrails", path
    assert risk(["tests/test_signals.py"]) == "plumbing"  # example tests stay unlocked so variants aren't slowed


def _pr(n, risk_, spec, ticket, created):
    return {"number": n, "risk": risk_, "spec": spec, "ticket": ticket, "created": created}


def test_merge_order_guardrails_then_ticket_order_then_oldest():
    prs = [_pr(30, "plumbing", 14, 3, "2026-12-03"),
           _pr(31, "plumbing", 14, 1, "2026-12-04"),
           _pr(32, "changes guardrails", None, 0, "2026-12-05"),
           _pr(33, "plumbing", None, 0, "2026-12-01")]
    assert merge_order(prs) == [32, 33, 31, 30]
    # different specs and a standalone PR: age decides, ticket order only within a spec
    mixed = [_pr(1, "plumbing", 20, 1, "2026-12-03"), _pr(2, "plumbing", 14, 1, "2026-12-04"),
             _pr(3, "plumbing", None, 0, "2026-12-02")]
    assert merge_order(mixed) == [3, 1, 2]
    assert merge_order([_pr(5, "plumbing", None, 0, "2026-12-02"), _pr(4, "plumbing", None, 0, "2026-12-01")]) == [4, 5]


ANSWER = "## What do you need from me?\n**Nothing, merge.** It lets you see why a day was skipped.\nGap: #48.\n\n## Details\nx"


def test_ping_is_the_top_answer_and_part_of_and_nothing_else():
    body = ping_body("abcdef1234", 7, "Backtest report", "Nothing, merge. It lets you see why.\nGap: #48.", [7])
    assert "<!-- merge-ready-ping abcdef1234 -->" in body
    assert "Nothing, merge. It lets you see why.\nGap: #48." in body and "Part of: Backtest report" in body
    for gone in ("Where from", "After this", "ticket", "Risk", "Action", "Merge order"):
        assert gone not in body


def test_ping_gives_merge_order_only_when_several_are_ready():
    body = ping_body("abcdef1234", 7, "S", "Nothing, merge.", [8, 7])
    assert "Merge #8 first" in body


def test_top_answer_is_at_most_three_lines_and_stops_at_the_next_section():
    assert top_answer(ANSWER) == "**Nothing, merge.** It lets you see why a day was skipped.\nGap: #48."
    long = "## What do you need from me?\na\nb\nc\nd\n## Next"
    assert top_answer(long) == "a\nb\nc"
    assert top_answer("no section") == ""


def test_the_real_template_filled_in_yields_only_the_visible_answer():
    template = (Path(__file__).resolve().parents[1] / ".github/pull_request_template.md").read_text()
    filled = template.replace("<!-- Plain words", "**Nothing, merge.** Shows why a day was skipped.\n<!-- Plain words", 1)
    assert top_answer(filled) == "**Nothing, merge.** Shows why a day was skipped."
    assert answer_kind(filled) == "nothing"
    assert answer_kind(template) is None  # unanswered template is not an answer


def test_description_edits_rerun_the_gate():
    import yaml

    assert "edited" in yaml.safe_load(WORKFLOW)[True]["pull_request"]["types"]


def test_answer_kinds():
    assert answer_kind(ANSWER) == "nothing"
    assert answer_kind("## What do you need from me?\n**A decision.** Which one?") == "decision"
    assert answer_kind("## What do you need from me?\nLook at this. Open the report.") == "look"
    assert answer_kind("## What changed\nx") is None


def test_guardrail_pr_answering_nothing_merge_is_not_ready():
    reasons = gate(GREEN, CLEAN, risk_class="changes guardrails", answer="nothing")
    assert len(reasons) == 1 and "Look at this" in reasons[0]


def test_guardrail_pr_answering_look_at_this_is_ready():
    assert gate(GREEN, CLEAN, risk_class="changes guardrails", answer="look") == []


def test_nothing_merge_is_fine_for_a_non_guardrail_pr():
    assert gate(GREEN, CLEAN, risk_class="plumbing", answer="nothing") == []


def test_a_rename_out_of_guardrails_still_changes_guardrails(monkeypatch):
    import scripts.merge_gate as mg

    class Fake(FakeGitHub):
        def __call__(self, *a, data=None):
            if a[-1].endswith("/pulls/31/files"):
                return [[{"filename": "docs/ci.yml", "previous_filename": ".github/workflows/ci.yml"}]]
            return super().__call__(*a, data=data)

    monkeypatch.setattr(mg, "gh", Fake([True]))
    assert mg.info("o/r", 31)["risk"] == "changes guardrails"


def test_no_parent_is_a_404_and_gives_the_fallback_line_but_other_errors_fail(monkeypatch):
    import subprocess

    import scripts.merge_gate as mg

    def err(text):
        return subprocess.CalledProcessError(1, "gh", stderr=text)

    class Fake(FakeGitHub):
        failure = "gh: Not Found (HTTP 404)"

        def __call__(self, *a, data=None):
            if a[-1].endswith("/issues/15/parent"):
                raise err(self.failure)
            return super().__call__(*a, data=data)

    fake = Fake([True])
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.info("o/r", 31)["line"] == "Trades carry entry, stop, target"
    fake.failure = "HTTP 500"
    import pytest
    with pytest.raises(subprocess.CalledProcessError):
        mg.info("o/r", 31)


def test_missing_closing_issue_does_not_stop_the_ping(monkeypatch):
    import subprocess

    import scripts.merge_gate as mg

    class Fake(FakeGitHub):
        def __call__(self, *a, data=None):
            if a[-1].endswith("/issues/15"):
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 404")
            return super().__call__(*a, data=data)

    monkeypatch.setattr(mg, "gh", Fake([True]))
    assert mg.info("o/r", 31)["line"] == "the linked issue could not be found"


def test_risk_flags_routes_results_probes_reports_and_combined_guardrails():
    from scripts.merge_gate import risk_flags

    for g in (".archon/workflows/build-ticket.yaml", ".archon/scripts/make_pr_body.py", "skills-lock.json",
              "barstore/guards.py", "barstore/gateway_probe.py", "barstore/ib_source.py", "discovery/probe_ibkr.py"):
        assert "changes guardrails" in risk_flags([g]), g
    assert "changes results" not in risk_flags(["barstore/gateway_probe.py", "discovery/probe_ibkr.py", "barstore/guards.py"])

    for r in ("research/breakout.py", "barstore/daily.py", "membership/resolve.py", "earnings/edgar.py", "pool/select.py"):
        assert risk_flags([r]) == {"changes results"}, r

    assert risk_flags(["docs/reports/146-strategy-3-variant1-development.md"]) == {"verdict report"}
    assert risk_flags(["scripts/merge_gate.py", "research/breakout.py"]) == {"changes guardrails", "changes results"}


def test_gate_enforces_look_or_decision_and_result_proof_across_flags():
    for cls in ("changes results", "verdict report", {"changes guardrails", "changes results"}):
        reasons = gate(GREEN, CLEAN, risk_class=cls, answer="nothing")
        assert any("Look at this" in r for r in reasons), cls
        assert gate(GREEN, CLEAN, risk_class=cls, answer="decision") == []
    combined = gate(GREEN, CLEAN, risk_class={"changes guardrails", "changes results"},
                    answer="look", result_proof=["missing `### Result change & proof` section"])
    assert combined == ["missing `### Result change & proof` section"]


def test_gate_status_and_sticky_comment_lifecycle(monkeypatch):
    import scripts.merge_gate as mg
    from scripts.merge_gate import GATE_STATUS_MARKER, gate_status

    assert gate_status(GREEN, ("pending", "No Codex review yet"), True, ["No Codex review yet"]) == ("pending", "No Codex review yet")
    assert gate_status(GREEN, CLEAN, True, ["evidence table is missing AC1"])[0] == "failure"
    assert gate_status(GREEN, CLEAN, True, []) == ("success", "Ready to merge")

    comments = [{"id": 10, "user": {"login": "chatgpt-codex-connector[bot]"},
                 "body": '<!-- codex-review-state:v1 {"code_review": {"commit_sha": "abc", "status": "completed", "has_unresolved_findings": false}} -->'}]
    statuses, writes = [], []

    class StickyFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            if data and any("/comments" in x for x in a):
                writes.append((a, json.loads(data)["body"]))
                if "-X" not in a:
                    comments.append({"id": 99, "user": {"login": "github-actions[bot]"}, "body": json.loads(data)["body"]})
                else:
                    comments[-1]["body"] = json.loads(data)["body"]
                return {}
            if path.endswith("/comments"):
                return [list(comments)]
            return super().__call__(*a, data=data)

    class FailFake(StickyFake):
        def __call__(self, *a, data=None):
            r = super().__call__(*a, data=data)
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r["body"] = "Closes #15\n\n## What do you need from me?\n**Nothing, merge.** Bad."
            return r

    monkeypatch.setattr(mg, "gh", FailFake([True]))
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=failure" in s for s in statuses)
    assert len(writes) == 1 and GATE_STATUS_MARKER in writes[0][1]

    # Second failure updates the same comment via PATCH instead of creating a new one;
    # later pending clears the stale failure text; later success marks it passed.
    mg.main("o/r", 31)
    assert "-X" in writes[-1][0] and "PATCH" in writes[-1][0] and any("99" in x for x in writes[-1][0])

    class PendingStickyFake(StickyFake):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if path.endswith("/comments"):
                return [[{"id": 10, "user": {"login": "chatgpt-codex-connector[bot]"}, "body": "plain"}, *comments[1:]]]
            return super().__call__(*a, data=data)

    monkeypatch.setattr(mg, "gh", PendingStickyFake([True], labels=()))
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=pending" in s for s in statuses)
    assert "-X" in writes[-1][0] and "PATCH" in writes[-1][0]
    assert GATE_STATUS_MARKER in writes[-1][1] and "Merge gate pending" in writes[-1][1]

    monkeypatch.setattr(mg, "gh", StickyFake([True], labels=()))
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)
    assert any(GATE_STATUS_MARKER in b and "passed" in b.lower() for _, b in writes)


def test_pending_with_no_prior_comment_does_not_post_and_in_progress_push_producer_stays_pending(monkeypatch):
    import scripts.merge_gate as mg

    statuses, comments_written = [], []
    push_status = "in_progress"

    class ProducerFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = ("Closes #15\n\n## What do you need from me?\n**Look at this.** Combined.\n\n"
                             "| Criterion | Status | Evidence |\n|---|---|---|\n| AC1 | met | `test_ok` |\n")
                return r
            if "actions/runs?head_sha=abc" in path:
                return [{"workflow_runs": [{"id": 7, "name": "check", "status": push_status, "event": "push"}]}]
            if path.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": []}]
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            if data and any("/comments" in x for x in a):
                comments_written.append(json.loads(data)["body"])
                return {}
            return super().__call__(*a, data=data)

    monkeypatch.undo()
    monkeypatch.setattr(mg, "gh", ProducerFake([True]))
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=pending" in s for s in statuses)
    assert comments_written == []  # pending with no prior comment creates no comment

    statuses.clear()
    push_status = "completed"
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=failure" in s for s in statuses)
    assert len(comments_written) == 1 and "Merge gate failed" in comments_written[0]


def test_main_checks_result_proof_even_when_guardrails_also_changed(monkeypatch):
    import io
    import zipfile
    import scripts.merge_gate as mg

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("junit.xml", '<testsuites><testsuite><testcase classname="tests.test_a" name="test_ok"/></testsuite></testsuites>')

    class CombinedFake(FakeGitHub):
        pr_body = ("Closes #15\n\n## What do you need from me?\n**Look at this.** Combined.\n\n"
                   "| Criterion | Status | Evidence |\n|---|---|---|\n| AC1 | met | `test_ok` |\n")

        def __call__(self, *a, data=None):
            p = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = self.pr_body
                return r
            if p.endswith("/pulls/31/files"):
                return [[{"filename": "scripts/merge_gate.py"}, {"filename": "research/breakout.py"}]]
            if p.endswith("/issues/15"):
                return {"title": "t", "body": "## Acceptance criteria\n- [ ] AC1: a\n"}
            if "actions/runs?head_sha=abc" in p:
                return [{"workflow_runs": [{"id": 7, "name": "check", "status": "completed", "event": "push"}]}]
            if p.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": [{"id": 9, "name": "test-results", "expired": False}]}]
            return super().__call__(*a, data=data)

    monkeypatch.undo()
    monkeypatch.setattr(mg, "gh", CombinedFake([True]))
    monkeypatch.setattr(mg, "download", lambda repo, artifact: buf.getvalue())
    fake = CombinedFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert fake.deleted_label()  # missing Result change & proof

    CombinedFake.pr_body += ("\n### Result change & proof\nApproved rule: PRODUCT.md\n"
                             "Example: x -> y\nEvidence: `test_ok`\n")
    fake2 = CombinedFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake2)
    mg.main("o/r", 31)
    # Proof is now complete, so the only thing left blocking this mixed PR is the mixing rule itself.
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") not in fake2.calls
    statuses = [c for c in fake2.calls if "context=merge-gate" in c]
    assert statuses and any("mixes guardrail files" in part for part in statuses[-1])


def test_top_answer_rejects_pr187_original_and_accepts_pr187_rewritten():
    from scripts.merge_gate import top_answer_reasons

    original = (
        "Closes #178\n\n## What do you need from me?\n"
        "**Look at this.** Open docs/reports/178-strategy-4-variant1-development.md and check the verdict "
        "(No edge: average net R -0.096, as-traded drawdown 48.6R vs 20R limit) and that the held-out start "
        "(2023-12-10) is stated as unused; good means the numbers and stress exclusions read plausibly and the "
        "data gate (0.173% missing) passes.\n\n"
        "<details><summary>Details for agents, Codex and audits</summary>\n\n"
        "Report: `docs/reports/178-strategy-4-variant1-development.md`\n</details>\n"
    )
    rewritten = (
        "Closes #178\n\n## What do you need from me?\n"
        "**Look at this.** Strategy #4's development verdict is No edge: it loses about a tenth of its risk per "
        "trade on average, and its worst drawdown is more than twice the limit. Check that the verdict report "
        "reads plausibly, that the held-out years were never used, and that missing data stays far under the limit.\n\n"
        "<details><summary>Details for agents, Codex and audits</summary>\n\n"
        "Report: `docs/reports/178-strategy-4-variant1-development.md`\n</details>\n"
    )
    reasons = top_answer_reasons(original)
    assert len(reasons) == 1
    assert "docs/reports/178-strategy-4-variant1-development.md" in reasons[0]
    assert gate(GREEN, CLEAN, risk_class="verdict report", answer="look", answer_problems=reasons) == reasons
    assert top_answer_reasons(rewritten) == []


def test_top_answer_rejects_each_forbidden_token_category():
    from scripts.merge_gate import top_answer_forbidden_tokens, top_answer_reasons

    cases = [
        ("Look at this. Check `foo` before merging.", "`foo`"),
        ("Look at this. Check `wrapped\nsummary` before merging.", "`wrapped\nsummary`"),
        ("Look at this. Open scripts/merge_gate to verify.", "scripts/merge_gate"),
        ("Look at this. Open ~/Library/LaunchAgents to verify.", "~/Library/LaunchAgents"),
        ("Look at this. Open merge_gate.py to verify.", "merge_gate.py"),
        ("Look at this. Open PRODUCT.md to verify.", "PRODUCT.md"),
        ("Look at this. Open report.json to verify.", "report.json"),
        ("Look at this. Open report.html to verify.", "report.html"),
        ("Look at this. Open data.csv to verify.", "data.csv"),
        ("Look at this. Open variants.toml to verify.", "variants.toml"),
        ("Look at this. Open check.yaml to verify.", "check.yaml"),
        ("Look at this. See test_edge_fails for details.", "test_edge_fails"),
        ("Look at this. Pass --out-dir when running.", "--out-dir"),
        ("Look at this. Pass --x when running.", "--x"),
        ("Look at this. Run it with -q before merging.", "-q"),
        ("Look at this.\n#191 lists the checks in verdict.md.", "verdict.md"),
        ("Look at this. Check .github/workflows before merging.", ".github/workflows"),
        ("Look at this. Check .archon/workflows, then merge.", ".archon/workflows"),
        ("Look at this. Should I inspect .github/workflows?", ".github/workflows"),
        ("Look at this. Open scripts/merge_gate!", "scripts/merge_gate"),
    ]
    for ans, token in cases:
        body = f"## What do you need from me?\n{ans}\n\n<details>\n`ok` scripts/x.py test_ok --flag\n</details>\n"
        found = top_answer_forbidden_tokens(body)
        assert token in found, (ans, found)
        reasons = top_answer_reasons(body)
        assert len(reasons) == 1 and token in reasons[0]

    # Tokens inside <details> or after a heading/table never trigger top-answer failure.
    clean = (
        "## What do you need from me?\n**Nothing, merge.** Clean plain summary.\n\n"
        "<details>\nCheck `scripts/merge_gate.py`, `test_ok`, `--flag`, `data.csv`.\n</details>\n"
    )
    assert top_answer_reasons(clean) == []


def test_top_answer_allows_plain_english_rates_ratios_and_dates():
    from scripts.merge_gate import top_answer_reasons

    body = (
        "## What do you need from me?\n"
        "**Look at this.** Strategy #4 loses -0.096R at $0.01/share ($0.02/share sensitivity) on a 20/10 rule "
        "in the long/short mirror and accept/reject check from 2002-01-02 (12/11/2026).\n\n"
        "<details>\n`scripts/x.py`\n</details>\n"
    )
    assert top_answer_reasons(body) == []


def test_gate_main_blocks_top_answer_with_filename_and_passes_when_rewritten(monkeypatch):
    import scripts.merge_gate as mg

    pr_body = (
        "Closes #15\n\n## What do you need from me?\n"
        "**Look at this.** Check docs/reports/verdict.md and test_verdict --strict.\n\n"
        "<details>\nOk\n</details>\n"
    )

    class TopAnswerFake(FakeGitHub):
        def __call__(self, *a, data=None):
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = pr_body
                return r
            return super().__call__(*a, data=data)

    fake = TopAnswerFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert fake.deleted_label()

    pr_body = (
        "Closes #15\n\n## What do you need from me?\n"
        "**Look at this.** Check the verdict report and verify no held-out data ran.\n\n"
        "<details>\n`docs/reports/verdict.md` `test_verdict` `--strict`\n</details>\n"
    )
    fake2 = TopAnswerFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake2)
    mg.main("o/r", 31)
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") in fake2.calls


def test_retro3_planted_loosened_assertion_fails_undeclared_and_passes_when_declared():
    from scripts.merge_gate import undeclared_test_assertion_reasons

    patch = (
        "@@ -88,4 +88,4 @@ def test_spy_gap_invalidates_only_the_21_sigma_window():\n"
        "     scan = find_signals(actual, adjusted, costs)\n"
        "-    assert len(scan.sigma_invalid_days) == 21\n"
        "+    assert len(scan.sigma_invalid_days) <= 273\n"
    )
    entries = [{"filename": "tests/test_etf_dip.py", "status": "modified", "patch": patch}]

    reasons = undeclared_test_assertion_reasons(entries, "Closes #1\n\n## What do you need from me?\n**Nothing, merge.** Fix.\n")
    assert len(reasons) == 1
    assert "tests/test_etf_dip.py::test_spy_gap_invalidates_only_the_21_sigma_window" in reasons[0]
    assert gate(GREEN, CLEAN, test_changes=reasons) == reasons

    no_reason = "Closes #1\n\nTests changed: test_spy_gap_invalidates_only_the_21_sigma_window\n"
    assert undeclared_test_assertion_reasons(entries, no_reason)

    declared_bare = "Closes #1\n\nTests changed: `test_spy_gap_invalidates_only_the_21_sigma_window` — tightened after Option B rule\n"
    assert undeclared_test_assertion_reasons(entries, declared_bare) == []

    declared_full = (
        "Closes #1\n\nTests changed:\n"
        "- `tests/test_etf_dip.py::test_spy_gap_invalidates_only_the_21_sigma_window`: tightened after Option B rule\n"
    )
    assert undeclared_test_assertion_reasons(entries, declared_full) == []


def test_approx_tolerance_and_parametrize_changes_require_declaration():
    from scripts.merge_gate import changed_test_assertions, undeclared_test_assertion_reasons

    approx_patch = (
        "@@ -10,4 +10,4 @@ def test_net_r_precision():\n"
        "     got = compute()\n"
        "-    assert got == pytest.approx(0.125, rel=1e-6)\n"
        "+    assert got == pytest.approx(0.125, rel=1e-2)\n"
    )
    param_remove_patch = (
        "@@ -20,7 +20,6 @@ def test_previous():\n"
        " @pytest.mark.parametrize('val,ok', [\n"
        "     (1, True),\n"
        "-    (2, False),\n"
        " ])\n"
        " def test_bounds(val, ok):\n"
        "     pass\n"
    )
    param_add_patch = (
        "@@ -20,5 +20,6 @@\n"
        " @pytest.mark.parametrize('val,ok', [\n"
        "-    (1, True)\n"
        "+    (1, True),\n"
        "+    (2, False),\n"
        " ])\n"
        " def test_bounds(val, ok):\n"
        "     pass\n"
    )
    assert changed_test_assertions([{"filename": "tests/test_x.py", "status": "modified", "patch": approx_patch}]) == [
        "tests/test_x.py::test_net_r_precision"
    ]
    assert changed_test_assertions([{"filename": "tests/test_x.py", "status": "modified", "patch": param_remove_patch}]) == [
        "tests/test_x.py::test_bounds"
    ]
    assert undeclared_test_assertion_reasons(
        [{"filename": "tests/test_x.py", "status": "modified", "patch": param_add_patch}],
        "Closes #1\n",
    ) == []


def test_adding_new_tests_passes_without_declaration():
    from scripts.merge_gate import undeclared_test_assertion_reasons

    new_func_patch = (
        "@@ -50,0 +51,4 @@ def test_existing():\n"
        "+def test_brand_new():\n"
        "+    assert 1 == 1\n"
    )
    entries = [
        {"filename": "tests/test_brand_new.py", "status": "added", "patch": "+def test_a():\n+    assert True\n"},
        {"filename": "tests/test_existing.py", "status": "modified", "patch": new_func_patch},
    ]
    assert undeclared_test_assertion_reasons(entries, "Closes #1\n") == []


def test_gate_main_blocks_undeclared_test_assertion_change(monkeypatch):
    import scripts.merge_gate as mg

    patch = (
        "@@ -10,3 +10,3 @@ def test_exact():\n"
        "-    assert 1 == 1\n"
        "+    assert 1 <= 2\n"
    )
    pr_body = "Closes #15\n\n## What do you need from me?\n**Nothing, merge.** Tweak.\n\n## Details\nx"

    class TestDiffFake(FakeGitHub):
        def __call__(self, *a, data=None):
            p = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = pr_body
                return r
            if p.endswith("/pulls/31/files"):
                return [[{"filename": "tests/test_a.py", "status": "modified", "patch": patch}]]
            return super().__call__(*a, data=data)

    fake = TestDiffFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert fake.deleted_label()

    pr_body += "\n\nTests changed: `tests/test_a.py::test_exact` — updated tolerance after spec change\n"
    fake2 = TestDiffFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake2)
    mg.main("o/r", 31)
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") in fake2.calls


def test_retro_doc_records_retro3_planted_bug_coverage():
    doc = (Path(__file__).resolve().parents[1] / "docs/agents/cross-run-retro.md").read_text().lower()
    for phrase in (
        "retro 3 (caught by unit tests)",
        "retro 3 (caught by a unit test)",
        "retro 3 (caught only by the merge gate",
    ):
        assert phrase in doc
    assert "not yet" not in doc.split("loosened assertion")[1].splitlines()[0]


def test_ast_catches_multiline_assertions_parametrize_without_hunk_def_and_ignores_string_fixtures():
    from scripts.merge_gate import changed_test_assertions

    old_earnings = (
        "def at(s):\n"
        "    return s\n\n"
        "@pytest.mark.parametrize('accepted, session', [\n"
        "    ('2026-10-30 07:05', '2026-10-30'),\n"
        "    ('2026-10-29 16:30', '2026-10-30'),\n"
        "])\n"
        "def test_reaction_session(accepted, session):\n"
        "    assert (\n"
        "        accepted == session\n"
        "        and len(accepted) > 0\n"
        "    )\n"
    )
    # Remove first case, middle case, or edit multiline assert body: all attribute to test_reaction_session, never `at`.
    no_first = old_earnings.replace("    ('2026-10-30 07:05', '2026-10-30'),\n", "")
    no_mid = old_earnings.replace("    ('2026-10-29 16:30', '2026-10-30'),\n", "")
    weak_assert = old_earnings.replace("        and len(accepted) > 0\n", "        or len(accepted) >= 0\n")
    for mod in (no_first, no_mid, weak_assert):
        assert changed_test_assertions([{"filename": "tests/test_earnings.py", "status": "modified",
                                         "old_source": old_earnings, "new_source": mod}]) == [
            "tests/test_earnings.py::test_reaction_session"
        ]

    # Appending to an inline parametrize list passes without declaration.
    old_inline = "@pytest.mark.parametrize('x,y', [(1, 2), (3, 4)])\ndef test_inline(x, y):\n    assert x < y\n"
    add_inline = "@pytest.mark.parametrize('x,y', [(1, 2), (3, 4), (5, 6)])\ndef test_inline(x, y):\n    assert x < y\n"
    assert changed_test_assertions([{"filename": "tests/test_barstore_guards.py", "status": "modified",
                                     "old_source": old_inline, "new_source": add_inline}]) == []

    # Editing assertion/approx text inside a string literal fixture passes without declaration.
    old_str = "def test_fixture():\n    s = 'assert x == pytest.approx(0.125, rel=1e-6)'\n    assert s\n"
    new_str = "def test_fixture():\n    s = 'assert x == pytest.approx(0.125, rel=1e-3)'\n    assert s\n"
    assert changed_test_assertions([{"filename": "tests/test_merge_gate.py", "status": "modified",
                                     "old_source": old_str, "new_source": new_str}]) == []


def test_missing_patch_with_deletions_is_flagged_and_reason_refs_and_ambiguous_bare_names_do_not_clear():
    from scripts.merge_gate import undeclared_test_assertion_reasons

    # Unavailable patch on a modified test file with deletions must not pass silently.
    no_patch = [{"filename": "tests/test_earnings.py", "status": "modified", "deletions": 1, "additions": 1, "changes": 2}]
    assert undeclared_test_assertion_reasons(no_patch, "Closes #1\n")

    # Test names mentioned inside the reason do not declare themselves.
    two_entries = [
        {"filename": "tests/test_a.py", "status": "modified",
         "old_source": "def test_a():\n    assert 1 == 1\n",
         "new_source": "def test_a():\n    assert 1 <= 2\n"},
        {"filename": "tests/test_b.py", "status": "modified",
         "old_source": "def test_b():\n    assert 2 == 2\n",
         "new_source": "def test_b():\n    assert 2 <= 3\n"},
    ]
    sneaky_reason = "Closes #1\n\nTests changed: `test_a` — to keep it aligned with `test_b`\n"
    r = undeclared_test_assertion_reasons(two_entries, sneaky_reason)
    assert len(r) == 1 and "tests/test_b.py::test_b" in r[0] and "tests/test_a.py::test_a" not in r[0]

    # Ambiguous bare test names across two files require file-qualified paths.
    same_name_entries = [
        {"filename": "tests/test_s2_verdict.py", "status": "modified",
         "old_source": "def test_edge():\n    assert 1 == 1\n",
         "new_source": "def test_edge():\n    assert 1 <= 2\n"},
        {"filename": "tests/test_s3_verdict.py", "status": "modified",
         "old_source": "def test_edge():\n    assert 2 == 2\n",
         "new_source": "def test_edge():\n    assert 2 <= 3\n"},
    ]
    ambiguous = "Closes #1\n\nTests changed: `test_edge` — updated edge threshold\n"
    assert undeclared_test_assertion_reasons(same_name_entries, ambiguous)
    qualified = (
        "Closes #1\n\nTests changed:\n"
        "- `tests/test_s2_verdict.py::test_edge` — updated s2 edge threshold\n"
        "- `tests/test_s3_verdict.py::test_edge` — updated s3 edge threshold\n"
    )
    assert undeclared_test_assertion_reasons(same_name_entries, qualified) == []


def test_gate_main_fetches_full_test_sources_and_fails_on_fetch_error(monkeypatch):
    import base64
    import subprocess
    import scripts.merge_gate as mg

    old_src = "def at(s):\n    return s\n\n@pytest.mark.parametrize('a', [1, 2])\ndef test_r(a):\n    assert a > 0\n"
    new_src = "def at(s):\n    return s\n\n@pytest.mark.parametrize('a', [1])\ndef test_r(a):\n    assert a > 0\n"
    pr_body = "Closes #15\n\n## What do you need from me?\n**Nothing, merge.** Tweak.\n\n## Details\nx"
    fail_fetch = False

    class ContentsFake(FakeGitHub):
        def __call__(self, *a, data=None):
            p = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["base"] = {"sha": "main_tip"}
                r["body"] = pr_body
                return r
            if p.endswith("/pulls/31/files"):
                return [[{"filename": "tests/test_earnings.py", "status": "modified", "deletions": 1}]]
            if p.endswith("/compare/main_tip...abc"):
                return {"merge_base_commit": {"sha": "mergebase123"}}
            if "contents/tests/test_earnings.py?ref=" in p:
                if fail_fetch:
                    raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 500")
                if p.endswith("ref=main_tip"):
                    # Simulate a new test added on main after the PR branched; must NOT be fetched as old_src.
                    return {"content": base64.b64encode((old_src + "\ndef test_added_on_main():\n    assert True\n").encode()).decode()}
                src = old_src if p.endswith("ref=mergebase123") else new_src
                return {"content": base64.b64encode(src.encode()).decode()}
            return super().__call__(*a, data=data)

    fake = ContentsFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert fake.deleted_label()

    pr_body += "\n\nTests changed: `tests/test_earnings.py::test_r` — dropped redundant case\n"
    fake2 = ContentsFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake2)
    mg.main("o/r", 31)
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") in fake2.calls

    fail_fetch = True
    pr_body += "\n- `tests/test_earnings.py` — file-level note cannot clear an inspection error\n"
    fake3 = ContentsFake([True])
    monkeypatch.setattr(mg, "gh", fake3)
    mg.main("o/r", 31)
    assert fake3.deleted_label()


def test_ast_catches_module_pytestmark_conditional_assert_class_ids_and_bold_header():
    from scripts.merge_gate import changed_test_assertions, undeclared_test_assertion_reasons

    # 1. Module-level pytestmark narrowing flags all test_* functions in the file.
    old_mod = (
        "pytestmark = pytest.mark.parametrize('variant', variants_for(4), ids=lambda v: f'v{v.id}')\n"
        "def helper():\n    return 1\n"
        "def test_i1():\n    assert helper() == 1\n"
        "def test_i3():\n    assert True\n"
    )
    new_mod = old_mod.replace("variants_for(4)", "variants_for(4)[:1]")
    assert changed_test_assertions([{"filename": "tests/invariants/test_s4_invariants.py", "status": "modified",
                                     "old_source": old_mod, "new_source": new_mod}]) == [
        "tests/invariants/test_s4_invariants.py::test_i1",
        "tests/invariants/test_s4_invariants.py::test_i3",
    ]

    # 2. Moving an assertion under an `if` branch changes its execution guarantee and is flagged.
    old_uncond = "def test_stress():\n    s = scan()\n    assert len(s.sigma_invalid_days) == 21\n"
    new_cond = "def test_stress():\n    s = scan()\n    if s.sigma_invalid_days:\n        assert len(s.sigma_invalid_days) == 21\n"
    assert changed_test_assertions([{"filename": "tests/test_etf_dip.py", "status": "modified",
                                     "old_source": old_uncond, "new_source": new_cond}]) == [
        "tests/test_etf_dip.py::test_stress"
    ]

    # 3. Class-qualified IDs prevent one class's test_defaults from clearing another class's.
    old_cls = (
        "class TestA:\n    def test_defaults(self):\n        assert 1 == 1\n"
        "class TestB:\n    def test_defaults(self):\n        assert 2 == 2\n"
    )
    new_cls = (
        "class TestA:\n    def test_defaults(self):\n        assert 1 <= 2\n"
        "class TestB:\n    def test_defaults(self):\n        assert 2 <= 3\n"
    )
    cls_entries = [{"filename": "tests/test_cls.py", "status": "modified", "old_source": old_cls, "new_source": new_cls}]
    assert changed_test_assertions(cls_entries) == [
        "tests/test_cls.py::TestA::test_defaults",
        "tests/test_cls.py::TestB::test_defaults",
    ]
    assert undeclared_test_assertion_reasons(cls_entries, "**Tests changed:** `test_defaults` — reason\n")

    # 4. Bold `**Tests changed:**` header on its own line reads bullets below it.
    bold_decl = (
        "**Tests changed:**\n"
        "- `tests/test_cls.py::TestA::test_defaults` — updated A defaults\n"
        "- `tests/test_cls.py::TestB::test_defaults` — updated B defaults\n"
    )
    assert undeclared_test_assertion_reasons(cls_entries, bold_decl) == []


def test_ast_catches_class_level_parametrize_and_pytestmark():
    from scripts.merge_gate import changed_test_assertions

    # 1. Class decorator @pytest.mark.parametrize narrowing flags test_* methods in the class.
    old_dec = (
        "@pytest.mark.parametrize('x', [1, 2])\n"
        "class TestBounds:\n"
        "    def test_one(self, x):\n        assert x > 0\n"
        "    def test_two(self, x):\n        assert x < 10\n"
    )
    new_dec = old_dec.replace("[1, 2]", "[1]")
    assert changed_test_assertions([{"filename": "tests/test_cls.py", "status": "modified",
                                     "old_source": old_dec, "new_source": new_dec}]) == [
        "tests/test_cls.py::TestBounds::test_one",
        "tests/test_cls.py::TestBounds::test_two",
    ]
    # Pure addition passes without declaration.
    assert changed_test_assertions([{"filename": "tests/test_cls.py", "status": "modified",
                                     "old_source": old_dec, "new_source": old_dec.replace("[1, 2]", "[1, 2, 3]")}]) == []

    # 2. Class-level pytestmark narrowing flags test_* methods in the class.
    old_mark = (
        "class TestMark:\n"
        "    pytestmark = pytest.mark.parametrize('x', [1, 2])\n"
        "    def test_one(self, x):\n        assert x > 0\n"
    )
    new_mark = old_mark.replace("[1, 2]", "[1]")
    assert changed_test_assertions([{"filename": "tests/test_cls.py", "status": "modified",
                                     "old_source": old_mark, "new_source": new_mark}]) == [
        "tests/test_cls.py::TestMark::test_one",
    ]


def test_ast_catches_nested_classes_and_match_guards():
    from scripts.merge_gate import changed_test_assertions, undeclared_test_assertion_reasons

    # 1. Nested test classes: weakened assertion, removed method, and outer class parametrization narrowing.
    old_nested = (
        "@pytest.mark.parametrize('n', [1, 2])\n"
        "class TestOuter:\n"
        "    class TestInner:\n"
        "        def test_limit(self, n):\n"
        "            assert n == 1\n"
    )
    weak_nested = old_nested.replace("assert n == 1", "assert n <= 2")
    narrow_outer = old_nested.replace("[1, 2]", "[1]")
    for mod in (weak_nested, narrow_outer):
        entries = [{"filename": "tests/test_nested.py", "status": "modified", "old_source": old_nested, "new_source": mod}]
        assert changed_test_assertions(entries) == ["tests/test_nested.py::TestOuter::TestInner::test_limit"]
        assert undeclared_test_assertion_reasons(
            entries, "Tests changed: `tests/test_nested.py::TestOuter::TestInner::test_limit` — updated check\n"
        ) == []

    # 2. Match guards: narrowing guard or approx tolerance in guard is flagged.
    old_match = (
        "def test_match():\n"
        "    val = 1\n"
        "    match val:\n"
        "        case x if x > 0:\n"
        "            assert x == 1\n"
        "        case y if y == pytest.approx(2.0, rel=1e-6):\n"
        "            pass\n"
    )
    narrow_guard = old_match.replace("case x if x > 0:", "case x if x > 2:")
    loose_guard_approx = old_match.replace("rel=1e-6", "rel=1e-2")
    for mod in (narrow_guard, loose_guard_approx):
        assert changed_test_assertions([{"filename": "tests/test_match.py", "status": "modified",
                                         "old_source": old_match, "new_source": mod}]) == [
            "tests/test_match.py::test_match"
        ]


def test_ci_checks_match_check_workflow_jobs():
    import yaml

    from scripts.merge_gate import CI_JOBS

    wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/check.yml").read_text())
    assert CI_JOBS == {job.get("name", k) for k, job in wf["jobs"].items()}


def test_gate_ignores_own_cancelled_run_reproducing_181(monkeypatch):
    import scripts.merge_gate as mg
    from scripts.merge_gate import gate_status

    checks = GREEN + [
        {"name": "gate (181)", "status": "completed", "conclusion": "cancelled"},
        {"name": "gate-targets", "status": "completed", "conclusion": "success"},
        {"name": "check", "status": "completed", "conclusion": "failure"},
    ]
    reasons = gate(checks, CLEAN)
    assert reasons == []
    assert gate_status(checks, CLEAN, True, reasons) == ("success", "Ready to merge")

    statuses = []

    class CancelledGateFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if "check-runs" in path:
                return [{"check_runs": checks}]
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            return super().__call__(*a, data=data)

    fake = CancelledGateFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert not fake.deleted_label()
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)


def test_gate_ignores_own_in_progress_run_reproducing_186(monkeypatch):
    import io
    import zipfile
    import scripts.merge_gate as mg
    from scripts.merge_gate import gate_status

    checks = GREEN + [
        {"name": "gate (186)", "status": "in_progress", "conclusion": None},
        {"name": "gate-targets", "status": "completed", "conclusion": "success"},
    ]
    reasons = gate(checks, CLEAN)
    assert reasons == []
    assert gate_status(checks, CLEAN, True, reasons) == ("success", "Ready to merge")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("junit.xml", '<testsuites><testsuite><testcase classname="tests.test_a" name="test_ok"/></testsuite></testsuites>')

    statuses = []

    class InProgressGateFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = ("Closes #15\n\n## What do you need from me?\n**Look at this.** Gate update.\n\n"
                             "| Criterion | Status | Evidence |\n|---|---|---|\n| AC1 | met | `test_ok` |\n")
                return r
            if "check-runs" in path:
                return [{"check_runs": checks}]
            if path.endswith("/issues/15"):
                return {"title": "t", "body": "## Acceptance criteria\n- [ ] AC1: a\n"}
            if "actions/runs?head_sha=abc" in path:
                return [{"workflow_runs": [
                    {"id": 7, "name": "check", "path": ".github/workflows/check.yml", "status": "completed", "event": "push"},
                    {"id": 8, "name": "merge-gate", "path": ".github/workflows/merge-gate.yml", "status": "in_progress", "event": "pull_request"},
                ]}]
            if path.endswith("/actions/runs/7/jobs"):
                return [{"jobs": GREEN}]
            if path.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": [{"id": 9, "name": "test-results", "expired": False}]}]
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            return super().__call__(*a, data=data)

    monkeypatch.undo()
    fake = InProgressGateFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg, "download", lambda repo, artifact: buf.getvalue())
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)
    assert not any("state=pending" in s and "context=merge-gate" in s for s in statuses)
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") in fake.calls


def test_gate_waits_when_only_own_runs_exist_without_test():
    only_gate = [
        {"name": "gate (186)", "status": "in_progress", "conclusion": None},
        {"name": "gate-targets", "status": "completed", "conclusion": "success"},
    ]
    assert gate(only_gate, CLEAN) == ["CI has not run on this commit"]


def test_gate_ignores_same_name_test_job_from_other_workflow(monkeypatch):
    import io
    import zipfile
    import scripts.merge_gate as mg

    runs_both = [
        {"id": 7, "name": "check", "path": ".github/workflows/check.yml", "check_suite_id": 100, "status": "completed", "event": "push"},
        {"id": 9, "name": "other", "path": ".github/workflows/other.yml", "check_suite_id": 999, "status": "completed", "event": "push"},
    ]
    checks_both = [
        {"name": "test", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
        {"name": "test", "status": "completed", "conclusion": "failure", "check_suite": {"id": 999}},
    ]
    assert gate(checks_both, CLEAN, workflow_runs=runs_both) == []

    # Before check.yml has run, another workflow's passing `test` job must not satisfy CI.
    runs_other_only = [
        {"id": 9, "name": "other", "path": ".github/workflows/other.yml", "check_suite_id": 999, "status": "completed", "event": "push"},
    ]
    checks_other_only = [
        {"name": "test", "status": "completed", "conclusion": "success", "check_suite": {"id": 999}},
    ]
    assert gate(checks_other_only, CLEAN, workflow_runs=runs_other_only) == ["CI has not run on this commit"]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("junit.xml", '<testsuites><testsuite><testcase classname="tests.test_a" name="test_ok"/></testsuite></testsuites>')

    statuses = []
    workflow_runs = list(runs_both)

    class OtherWorkflowFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = ("Closes #15\n\n## What do you need from me?\n**Look at this.** Gate update.\n\n"
                             "| Criterion | Status | Evidence |\n|---|---|---|\n| AC1 | met | `test_ok` |\n")
                return r
            if path.endswith("/issues/15"):
                return {"title": "t", "body": "## Acceptance criteria\n- [ ] AC1: a\n"}
            if "actions/runs?head_sha=abc" in path:
                return [{"workflow_runs": list(workflow_runs)}]
            if path.endswith("/actions/runs/7/jobs"):
                return [{"jobs": GREEN}]
            if path.endswith("/actions/runs/9/jobs"):
                return [{"jobs": [{"name": "test", "status": "completed", "conclusion": "failure"}]}]
            if path.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": [{"id": 9, "name": "test-results", "expired": False}]}]
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            return super().__call__(*a, data=data)

    monkeypatch.undo()
    fake = OtherWorkflowFake([True], labels=())
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg, "download", lambda repo, artifact: buf.getvalue())
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)
    assert ("api", "repos/o/r/issues/31/labels", "-f", "labels[]=merge-ready") in fake.calls

    statuses.clear()
    workflow_runs[:] = runs_other_only
    fake2 = OtherWorkflowFake([True])
    monkeypatch.setattr(mg, "gh", fake2)
    mg.main("o/r", 31)
    assert any("context=merge-gate" in s and "state=pending" in s for s in statuses)
    assert fake2.deleted_label()


def test_gate_main_handles_actions_api_error_and_custom_job_display_name(monkeypatch):
    import subprocess
    import scripts.merge_gate as mg

    statuses = []
    mode = "jobs_error"

    class ApiFailureFake(FakeGitHub):
        def __call__(self, *a, data=None):
            path = a[-1] if a[0] == "api" and not a[-1].startswith(("state=", "labels[]", "description=")) else ""
            if "actions/runs?head_sha=abc" in path:
                if mode == "runs_error":
                    raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
                return [{"workflow_runs": [
                    {"id": 7, "name": "check", "path": ".github/workflows/check.yml", "check_suite_id": 100, "status": "completed", "event": "push"},
                ]}]
            if path.endswith("/actions/runs/7/jobs"):
                if mode == "jobs_error":
                    raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
                return [{"jobs": [{"name": "Pytest suite", "status": "completed", "conclusion": "success"}]}]
            if "check-runs" in path:
                return [{"check_runs": [
                    {"name": "test", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
                    {"name": "test", "status": "completed", "conclusion": "failure", "check_suite": {"id": 999}},
                ]}]
            if len(a) >= 2 and a[1] == "repos/o/r/statuses/abc":
                statuses.append(a[2:])
                return {}
            return super().__call__(*a, data=data)

    # 1. /jobs error falls back to suite-matched check-runs and ignores unrelated suite 999.
    fake = ApiFailureFake([True])
    monkeypatch.setattr(mg, "gh", fake)
    mg.main("o/r", 31)
    assert not fake.deleted_label()
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)

    # 2. Custom job display name inside check.yml is accepted.
    statuses.clear()
    mode = "display_name"
    fake_display = ApiFailureFake([True])
    monkeypatch.setattr(mg, "gh", fake_display)
    mg.main("o/r", 31)
    assert not fake_display.deleted_label()
    assert any("context=merge-gate" in s and "state=success" in s for s in statuses)

    # 3. /actions/runs error removes stale merge-ready and marks merge-gate pending.
    statuses.clear()
    mode = "runs_error"
    fake_err = ApiFailureFake([True])
    monkeypatch.setattr(mg, "gh", fake_err)
    mg.main("o/r", 31)
    assert fake_err.deleted_label()
    assert any("context=merge-gate" in s and "state=pending" in s for s in statuses)


# File lists replayed from the PRs the weekly retro flagged (#208).
PR_184_FILES = ["tests/invariants/test_i1_no_lookahead.py", "tests/invariants/test_i3_conservation.py",
                "tests/invariants/test_i4_monotonicity.py", "tests/invariants/test_i5_boundaries.py",
                "tests/invariants/test_s4_invariants.py", "tests/invariants/test_strategies_covered.py"]
PR_181_FILES = ["scripts/run_allowlist.json", "tests/test_run_job.py"]
PR_202_FILES = ["barstore/cross_asset_inventory.py", "scripts/run_allowlist.json",
                "tests/test_cross_asset_inventory.py", "tests/test_run_job.py"]


def test_guardrail_pr_without_verification_change_label_is_refused():
    from scripts.merge_gate import guardrail_reasons

    for files in (PR_184_FILES, PR_181_FILES):
        reasons = guardrail_reasons(files, ["agent-ticket"])
        assert reasons and "verification-change" in reasons[0]
        assert guardrail_reasons(files, ["verification-change"]) == []


def test_guardrail_pr_mixed_with_product_code_is_refused_even_when_labelled():
    from scripts.merge_gate import guardrail_reasons

    reasons = guardrail_reasons(PR_202_FILES, ["verification-change"])
    assert len(reasons) == 1 and "barstore/cross_asset_inventory.py" in reasons[0]


def test_plain_product_pr_needs_no_label_and_gate_blocks_on_guardrail_reasons():
    from scripts.merge_gate import guardrail_reasons

    assert guardrail_reasons(["barstore/daily.py", "tests/test_daily.py"], []) == []
    reasons = guardrail_reasons(PR_202_FILES, [])
    assert gate(GREEN, CLEAN, guardrail_problems=reasons, answer="look") == reasons
    assert gate(GREEN, CLEAN, guardrail_problems=[]) == []


def test_gate_and_tests_read_one_guardrail_list():
    from scripts import merge_gate as mg

    # One representative path per pattern in the shared list, so a new pattern is covered automatically.
    for pattern in mg.VERIFICATION_GUARDRAILS:
        path = pattern.replace("*", "x.py") if pattern.endswith("*") else pattern
        assert mg.guardrail_reasons([path], []), pattern


def test_product_docs_and_variant_registry_pr_is_not_blocked_by_guardrail_isolation():
    from scripts import merge_gate as mg

    pr_221_files = ["PRODUCT.md", "docs/strategies/05-cross-asset-trend.md", "research/variants.toml"]
    assert mg.guardrail_reasons(pr_221_files, []) == []
    assert "changes guardrails" in mg.risk_flags(pr_221_files)
    assert mg.guardrail_reasons(["docs/adr/0003-verification-harness.md"], [])
    assert mg.guardrail_reasons(["docs/adr/0003-verification-harness.md"], ["verification-change"]) == []
    assert mg.guardrail_reasons(["docs/adr/0001-something.md", "research/variants.toml"], []) == []


def test_label_changes_rerun_the_gate():
    assert "labeled" in WORKFLOW and "unlabeled" in WORKFLOW
