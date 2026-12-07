"""The door check judges each issue by its type, so malformed tickets never reach a build."""

import json
import re
from pathlib import Path

from scripts import door_check as dc

ROOT = Path(__file__).resolve().parents[1]
ALLOW = {"daily-bars": {}}
AGENT = "## What to build\nx\n\n## Acceptance criteria\n\n- [ ] AC1: one\n- [ ] AC2: two\n"
RUN = "## What to run\nx\nRun target: daily-bars\n\n## Acceptance criteria\n- [ ] AC1: ran\n"
DECISION = "Decision: x\nOptions: a\nRecommendation: b\n"


def problems(title="Ticket", body=AGENT, labels=(), native=(), allow=ALLOW):
    return dc.check(title, body, set(labels), set(native), allow)


def test_well_formed_tickets_of_each_type_pass():
    assert problems() == []
    assert problems(body=RUN, labels=["needs-gateway"]) == []
    assert problems(body=DECISION) == []
    assert problems(title="Spec: big thing", body="## Problem\nno criteria needed") == []


def test_agent_ticket_without_criteria_fails():
    assert any("No acceptance criteria" in p for p in problems(body="## What to build\nx"))


def test_unnumbered_or_misnumbered_criteria_fail_with_the_exact_one():
    bad = "## Acceptance criteria\n- [ ] AC1: a\n- [ ] does b\n- [ ] AC4: c\n"
    out = problems(body=bad)
    assert len(out) == 2 and "Criterion 2" in out[0] and "Criterion 3" in out[1]


def test_decision_needs_all_three_lines():
    out = problems(body="Decision: x\nOptions: a\n")
    assert out == ["Decision issue is missing its `Recommendation:` line."]


def test_spec_needs_neither_criteria_nor_decision_block():
    assert problems(title="Spec: s", body="plain") == []


def test_blocked_by_lines_and_native_links_must_match_both_ways():
    body = AGENT + "\nBlocked by: #5, #6\n"
    assert problems(body=body, native=[5, 6]) == []
    out = problems(body=body, native=[5, 7])
    assert any("#6" in p and "no native" in p for p in out)
    assert any("#7" in p and "not named" in p for p in out)


def test_blocked_by_section_bullets_count():
    body = AGENT + "\n## Blocked by\n\n- #5\n- #6\n"
    assert problems(body=body, native=[5, 6]) == []


def test_needs_gateway_only_on_run_tickets():
    assert problems(labels=["needs-gateway"]) == ["`needs-gateway` is only for run tickets."]
    assert problems(body=RUN, labels=["needs-gateway"]) == []


def test_run_ticket_names_an_allowlisted_target():
    assert any("names no target" in p for p in problems(body=RUN.replace("Run target: daily-bars", ""), labels=["needs-gateway"]))
    assert any("not in" in p for p in problems(body=RUN.replace("daily-bars", "rm-rf"), labels=["needs-gateway"]))


def test_the_committed_allowlist_has_the_daily_bar_run_first():
    allow = dc.load_allowlist()
    assert next(iter(allow)) == "daily-bars" and allow["daily-bars"]["command"]


def test_allowlist_is_a_guardrail():
    from scripts.merge_gate import risk
    assert risk(["scripts/run_allowlist.json", "scripts/door_check.py"]) == "changes guardrails"


class FakeGh:
    def __init__(self):
        self.calls = []

    def __call__(self, *args, data=None):
        self.calls.append(args)


def run_apply(monkeypatch, problems, labels, comments=()):
    fake = FakeGh()
    monkeypatch.setattr(dc, "gh", fake)
    dc.apply("o/r", 7, problems, set(labels), list(comments))
    return fake.calls


def test_failure_comments_labels_triage_and_removes_ready(monkeypatch):
    calls = run_apply(monkeypatch, ["bad thing"], ["ready-for-agent"])
    flat = [" ".join(c) for c in calls]
    assert any("comments" in c and "bad thing" in c for c in flat)
    assert any("labels[]=needs-triage" in c for c in flat)
    assert any("DELETE" in c and "labels/ready-for-agent" in c for c in flat)


def test_same_problems_are_not_commented_twice(monkeypatch):
    prior = [{"body": dc.comment_body(["bad thing"])}]
    calls = run_apply(monkeypatch, ["bad thing"], ["needs-triage"], prior)
    assert calls == []


def test_clean_pass_removes_needs_triage_and_leaves_other_labels(monkeypatch):
    calls = run_apply(monkeypatch, [], ["needs-triage", "ready-for-agent"])
    assert len(calls) == 1 and "DELETE" in calls[0] and calls[0][-1].endswith("labels/needs-triage")


def test_workflow_runs_from_the_default_branch_on_open_and_edit():
    wf = (ROOT / ".github/workflows/door-check.yml").read_text()
    assert "opened" in wf and "edited" in wf
    assert "ref: ${{ github.event.repository.default_branch }}" in wf


def test_run_ticket_is_recognised_by_its_target_line_alone_and_needs_the_gateway_label():
    body = "Part of #1\nRun target: daily-bars\n\n## Acceptance criteria\n- [ ] AC1: ran\n"
    assert problems(body=body, labels=["needs-gateway"]) == []
    assert problems(body=body) == ["Run tickets need the `needs-gateway` label."]


def test_decision_after_a_parent_line_is_still_a_decision():
    assert problems(body="Part of #1\n\n" + DECISION) == []


def test_empty_decision_fields_fail():
    out = problems(body="Decision:\nOptions:\nRecommendation:\n")
    assert len(out) == 3 and all("empty" in p for p in out)


def test_decision_options_may_be_a_list_on_following_lines():
    assert problems(body="Decision: x\nOptions:\n1. a\n2. b\nRecommendation: a\nBlocked until answered: #3\n") == []


def test_criterion_needs_exact_prefix_colon_and_text():
    for bad in ("AC1", "AC1 no colon", "AC1:"):
        assert problems(body=f"## Acceptance criteria\n- [ ] {bad}\n"), bad


def test_skill_template_asks_for_blockers_in_the_body_too():
    skill = (ROOT / ".agents/skills/to-tickets/SKILL.md").read_text()
    assert "Omit this section" not in skill and "native edge; the door check needs both" in skill


def test_workflow_rechecks_after_unlabel_and_on_a_schedule():
    wf = (ROOT / ".github/workflows/door-check.yml").read_text()
    assert "unlabeled" in wf and "schedule:" in wf


def test_dispatcher_does_not_build_a_malformed_ready_ticket_even_if_the_action_has_not_run(monkeypatch):
    from scripts import dispatch

    def issue(n, body):
        return {"number": n, "title": "t", "body": body, "labels": [{"name": "ready-for-agent"}],
                "issue_dependencies_summary": {"blocked_by": 0}}
    pages = {"issues?state=open&labels=ready-for-agent": [issue(1, AGENT), issue(2, "no criteria here")]}
    monkeypatch.setattr(dispatch, "pages", lambda path, key=None: next(v for k, v in pages.items() if k in path))
    monkeypatch.setattr(dispatch, "gh_json", lambda *a: [])
    _, issues = dispatch.read_github({})
    by = {i.number: i.labels for i in issues}
    assert by[1] == {"ready-for-agent"} and by[2] == {"needs-triage"}


def test_needs_triage_is_a_handled_state_for_housekeeping():
    from scripts import dispatch
    assert "needs-triage" in dispatch.TRIAGE
