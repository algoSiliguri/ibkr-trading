"""Merge gate evidence check (#109): every criterion met, each claim verifiable from CI results and the diff."""

import io
import zipfile
from pathlib import Path

import yaml

from scripts.evidence_gate import evidence_reasons, parse_junit

ROOT = Path(__file__).resolve().parents[1]
ISSUE = "## Acceptance criteria\n- [ ] AC1: a\n- [ ] AC2: b\n"
JUNIT = ('<testsuites><testsuite>'
         '<testcase classname="tests.test_a" name="test_one"/>'
         '<testcase classname="tests.test_a" name="test_two[x]"/>'
         '<testcase classname="tests.test_a" name="test_skip"><skipped message="s"/></testcase>'
         '<testcase classname="tests.test_a" name="test_bad"><failure message="f"/></testcase>'
         '</testsuite></testsuites>')
RESULTS = parse_junit(JUNIT)


def body(*rows):
    return "| Criterion | Status | Evidence |\n|---|---|---|\n" + "\n".join(f"| {r} |" for r in rows)


def reasons(pr_body, issue=ISSUE, changed=()):
    return evidence_reasons(issue, pr_body, RESULTS, set(changed))


def test_all_met_with_passing_tests_is_ready():
    assert reasons(body("AC1 | met | `test_one`", "AC2 | met | `tests/test_a.py::test_two`")) == []


def test_ac2_missing_and_extra_rows_are_reasons():
    r = reasons(body("AC1 | met | `test_one`"))
    assert r == ["evidence table is missing AC2"]
    r = reasons(body("AC1 | met | `test_one`", "AC2 | met | `test_one`", "AC3 | met | `test_one`"))
    assert r == ["evidence table has AC3, which the issue does not"]


def test_ac2_duplicate_row_is_a_reason():
    assert "evidence table has AC1 twice" in reasons(body("AC1 | met | `test_one`", "AC1 | met | `test_one`", "AC2 | met | `test_one`"))


def test_ac3_any_status_but_met_is_a_reason():
    for status in ("not met", "partial", "pending", ""):
        assert any("AC2" in r and "not met" in r for r in reasons(body("AC1 | met | `test_one`", f"AC2 | {status} | `test_one`")))
    assert reasons(body("AC1 | **Met** | `test_one`", "AC2 | met | `test_one`")) == []


def test_ac4_cited_test_must_exist_and_pass_not_skip():
    r = reasons(body("AC1 | met | `test_one`, `test_nope`", "AC2 | met | `test_skip`, `test_bad`"))
    assert "AC1: `test_nope` is not in this commit's test results" in r
    assert "AC2: `test_skip` did not pass (skipped)" in r
    assert "AC2: `test_bad` did not pass (failed)" in r


def test_ac4_a_test_file_cited_must_have_all_its_tests_pass():
    assert any("did not pass" in r for r in reasons(body("AC1 | met | `tests/test_a.py`", "AC2 | met | `test_one`")))
    assert any("not in this commit" in r for r in reasons(body("AC1 | met | `tests/test_zzz.py`", "AC2 | met | `test_one`")))


def test_ac5_file_evidence_only_for_a_changed_non_code_path():
    ok = body("AC1 | met | `docs/reports/x.md`", "AC2 | met | `test_one`")
    assert reasons(ok, changed=["docs/reports/x.md"]) == []
    assert any("not changed" in r for r in reasons(ok))
    code = body("AC1 | met | `barstore/daily.py`", "AC2 | met | `test_one`")
    assert any("is code" in r for r in reasons(code, changed=["barstore/daily.py"]))
    manifest = body("AC1 | met | `scripts/run_allowlist.json`", "AC2 | met | `test_one`")
    assert any("is code" in r for r in reasons(manifest, changed=["scripts/run_allowlist.json"]))


def test_evidence_that_cites_nothing_checkable_is_a_reason():
    assert any("cites no test" in r for r in reasons(body("AC1 | met | it works", "AC2 | met | `test_one`")))


def test_ac6_no_closing_issue_or_no_numbered_criteria_is_not_ready():
    assert evidence_reasons(None, body(), RESULTS, set()) == ["no closing issue (`Closes #n`)"]
    assert "no numbered criteria" in evidence_reasons("## Acceptance criteria\n- [ ] plain\n", body(), RESULTS, set())[0]
    assert "no numbered criteria" in evidence_reasons("no section", body(), RESULTS, set())[0]


def test_ac7_pr_103_before_the_fix_is_refused_for_its_unmet_criterion_and_its_missing_test():
    issue = "## Acceptance criteria\n" + "".join(f"- [ ] AC{i}: x\n" for i in range(1, 6))
    pr = (ROOT / "tests/fixtures/pr103_pre_fix_evidence.md").read_text()
    # What CI had for that code: every test it cites passed except the one renamed away before merge.
    cited = {t for line in pr.splitlines() for t in __import__("re").findall(r"`(test_\w+)`", line)}
    cited.discard("test_rerun_requests_only_the_new_tail_and_keeps_old_bars")
    results = [("tests/test_daily.py", t, "passed") for t in cited] + [("tests/test_safety.py", "test_x", "passed")]
    r = evidence_reasons(issue, pr, results, set())
    assert 'AC4 is "not met", not met' in r
    assert "AC1: `test_rerun_requests_only_the_new_tail_and_keeps_old_bars` is not in this commit's test results" in r


def test_ac1_ci_publishes_junit_results_for_the_commit():
    wf = yaml.safe_load((ROOT / ".github/workflows/check.yml").read_text())
    steps = wf["jobs"]["test"]["steps"]
    assert any("--junitxml" in s.get("run", "") for s in steps)
    upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact"))
    assert upload["with"]["name"] == "test-results" and upload.get("if") == "always()"
    gate_wf = yaml.safe_load((ROOT / ".github/workflows/merge-gate.yml").read_text())
    assert gate_wf["permissions"]["actions"] == "read"


def test_gate_main_reads_results_from_the_head_commits_artifact(monkeypatch):
    import scripts.merge_gate as mg
    from tests.test_merge_gate import FakeGitHub

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("junit.xml", JUNIT)
    pr_body = ("Closes #15\n\n## What do you need from me?\nLook at this. x\n\n" +
               body("AC1 | met | `test_one`", "AC2 | met | `test_skip`"))

    class Fake(FakeGitHub):
        def __call__(self, *a, data=None):
            p = a[-1]
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = pr_body
                return r
            if p.endswith("/issues/15"):
                return {"title": "t", "body": ISSUE}
            if "actions/runs?head_sha=abc" in p:
                return [{"workflow_runs": [{"id": 7, "name": "check", "status": "completed", "event": "push"}]}]
            if p.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": [{"id": 9, "name": "test-results", "expired": False}]}]
            return super().__call__(*a, data=data)

    fake = Fake([True])
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg, "download", lambda repo, artifact: buf.getvalue())
    mg.main("o/r", 31)
    assert fake.deleted_label()  # AC2 cites a skipped test


def test_gate_without_published_results_is_not_ready(monkeypatch):
    import scripts.merge_gate as mg
    from tests.test_merge_gate import FakeGitHub

    fake = FakeGitHub([True])
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg, "published_results", lambda repo, head: [])
    mg.main("o/r", 31)
    assert fake.deleted_label()


def test_commented_out_or_fenced_rows_do_not_count_and_bare_double_colon_is_no_test():
    hidden = body("AC1 | met | `test_one`") + "\n<!--\n| AC2 | met | `test_one` |\n-->\n```\n| AC2 | met | `test_one` |\n```"
    assert reasons(hidden) == ["evidence table is missing AC2"]
    assert any("does not name a test" in r for r in reasons(body("AC1 | met | `tests/test_a.py::`", "AC2 | met | `test_one`")))


def test_pull_request_run_results_are_ignored_and_unreadable_results_clear_the_label(monkeypatch):
    import scripts.merge_gate as mg
    from tests.test_merge_gate import FakeGitHub

    class Fake(FakeGitHub):
        def __call__(self, *a, data=None):
            p = a[-1]
            if a[:2] == ("api", "repos/o/r/pulls/31"):
                r = super().__call__(*a, data=data)
                r["body"] = "Closes #15\n\n## What do you need from me?\nLook at this. x\n\n" + body("AC1 | met | `test_one`", "AC2 | met | `test_one`")
                return r
            if p.endswith("/issues/15"):
                return {"title": "t", "body": ISSUE}
            if "actions/runs?head_sha=abc" in p:
                return [{"workflow_runs": [{"id": 7, "name": "check", "status": "completed", "event": "push"}]}]
            if p.endswith("/actions/runs/7/artifacts"):
                return [{"artifacts": [{"id": 9, "name": "test-results", "expired": False}]}]
            return super().__call__(*a, data=data)

    fake = Fake([True])
    monkeypatch.setattr(mg, "gh", fake)
    monkeypatch.setattr(mg, "download", lambda repo, artifact: b"not a zip")
    mg.main("o/r", 31)
    assert fake.deleted_label()


def test_result_proof_requires_rule_example_and_passing_commit_evidence():
    from scripts.evidence_gate import result_proof_reasons

    missing = "Closes #15\n\n## What do you need from me?\n**Look at this.** x\n"
    assert any("Result change & proof" in r for r in result_proof_reasons(missing, RESULTS, {"research/breakout.py"}))

    incomplete = "### Result change & proof\nApproved rule: PRODUCT.md Strategy #3\n"
    r = result_proof_reasons(incomplete, RESULTS, {"research/breakout.py"})
    assert any("Example:" in x for x in r) and any("Evidence:" in x for x in r)

    stale = ("### Result change & proof\n"
             "Approved rule: PRODUCT.md Strategy #3 strict breakout\n"
             "Example: exact tie at 20-day high -> no signal\n"
             "Evidence: `test_nope`, `test_skip`\n")
    r = result_proof_reasons(stale, RESULTS, {"research/breakout.py"})
    assert any("`test_nope` is not in this commit's test results" in x for x in r)
    assert any("`test_skip` did not pass (skipped)" in x for x in r)

    valid = ("### Result change & proof\n"
             "Approved rule: PRODUCT.md Strategy #3 strict breakout\n"
             "Example: exact tie at 20-day high -> no signal\n"
             "Evidence: `tests/test_a.py::test_two`\n")
    assert result_proof_reasons(valid, RESULTS, {"research/breakout.py"}) == []

    docs_only = ("### Result change & proof\n"
                 "Approved rule: PRODUCT.md Strategy #3 strict breakout\n"
                 "Example: exact tie at 20-day high -> no signal\n"
                 "Evidence: `docs/example.md`\n")
    r_docs = result_proof_reasons(docs_only, RESULTS, {"research/breakout.py", "docs/example.md"})
    assert any("cites no passing test from this commit" in x for x in r_docs)
    # Ordinary AC evidence still accepts changed non-code files.
    ac_docs = body("AC1 | met | `docs/example.md`", "AC2 | met | `test_one`")
    assert reasons(ac_docs, changed={"docs/example.md"}) == []
