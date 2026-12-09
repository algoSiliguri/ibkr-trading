"""Offline tests for the automated weekly upstream skill-update workflow and helper script."""

import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.door_check import check as door_check_issue
from scripts.evidence_gate import evidence_reasons, parse_junit
from scripts.merge_gate import answer_kind, top_answer

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".archon" / "scripts" / "skill_update.py"
WORKFLOW = ROOT / ".archon" / "workflows" / "update-skills.yaml"
LOCKFILE = ROOT / "skills-lock.json"


def _lock(entries: dict[str, tuple[str, str]]) -> dict:
    return {
        "version": 2,
        "skills": {
            name: {
                "commit": commit,
                "computedHash": digest,
                "skillPath": f"skills/{name}/SKILL.md",
                "source": "example/skills",
                "sourceType": "github",
            }
            for name, (commit, digest) in entries.items()
        },
    }


def test_diff_lockfiles_detects_no_change_and_revision_diffs():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    before = _lock({"alpha": ("c1", "h1"), "beta": ("c2", "h2")})
    assert su.diff_lockfiles(before, before) == []

    after = _lock({"alpha": ("c1-new", "h1-new"), "gamma": ("c3", "h3")})
    changes = su.diff_lockfiles(before, after)
    assert [(c.name, c.kind, c.old_commit, c.new_commit) for c in changes] == [
        ("alpha", "updated", "c1", "c1-new"),
        ("beta", "removed", "c2", None),
        ("gamma", "added", None, "c3"),
    ]


def test_representative_tasks_cover_every_locked_skill():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    locked = json.loads(LOCKFILE.read_text())["skills"]
    assert set(locked) <= set(su.REPRESENTATIVE_TASKS)
    for name in locked:
        task = su.REPRESENTATIVE_TASKS[name]
        assert set(task["providers"]) <= {"claude", "codex"}
        assert task["providers"]
        assert isinstance(task["prompt"], str) and len(task["prompt"].strip()) > 20
        assert f"SKILL_VERIFIED: {name}" in task["prompt"]
        assert task["required_tokens"]
    assert set(su.REPRESENTATIVE_TASKS["test-driven-development"]["providers"]) == {"claude", "codex"}
    assert set(su.REPRESENTATIVE_TASKS["doubt-driven-development"]["providers"]) == {"claude", "codex"}


def test_exercise_changed_skills_requires_skill_verification_and_fails_on_refusal_or_error(tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    staging = tmp_path / "staging"
    staging.mkdir()
    changes = [
        su.SkillChange("test-driven-development", "updated", "c1", "c2", "h1", "h2"),
        su.SkillChange("old-removed-skill", "removed", "c0", None, "h0", None),
    ]
    calls = []

    def fake_runner(provider, prompt, cwd):
        calls.append((provider, cwd, prompt))
        return 0, f"{provider}: raise ValueError on '0' in RED first.\nSKILL_VERIFIED: test-driven-development"

    results = su.exercise_changed_skills(changes, staging, runner=fake_runner)
    assert [(c[0], c[1]) for c in calls] == [("claude", staging), ("codex", staging)]
    assert [r["status"] for r in results] == ["passed", "passed", "skipped"]
    assert results[2]["skill"] == "old-removed-skill"

    def failing_runner(provider, prompt, cwd):
        return 1, "provider failed"

    with pytest.raises(RuntimeError, match="failed"):
        su.exercise_changed_skills([changes[0]], staging, runner=failing_runner)

    def empty_runner(provider, prompt, cwd):
        return 0, "   "

    with pytest.raises(RuntimeError, match="empty"):
        su.exercise_changed_skills([changes[0]], staging, runner=empty_runner)

    def unverified_runner(provider, prompt, cwd):
        return 0, "I could not read the skill file and skipped the task."

    with pytest.raises(RuntimeError, match="did not verify"):
        su.exercise_changed_skills([changes[0]], staging, runner=unverified_runner)

    def marker_only_runner(provider, prompt, cwd):
        name = prompt.rsplit("SKILL_VERIFIED: ", 1)[-1].rstrip(".")
        return 0, f"SKILL_VERIFIED: {name}"

    for skill_name in ("test-driven-development", "constraint-driven-development", "doubt-driven-development", "to-spec"):
        ch = su.SkillChange(skill_name, "updated", "c1", "c2", "h1", "h2")
        with pytest.raises(RuntimeError, match="did not verify"):
            su.exercise_changed_skills([ch], staging, runner=marker_only_runner)


def test_default_runner_enforces_read_only_and_uses_stdout_only(monkeypatch, tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    seen = []

    def fake_run(cmd, cwd, capture_output, text, timeout):
        seen.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="diagnostic noise")

    monkeypatch.setattr(su.subprocess, "run", fake_run)
    # Empty stdout must stay empty even when stderr has text.
    assert su._default_runner("claude", "hello", tmp_path) == (0, "")
    assert su._default_runner("codex", "hello", tmp_path) == (0, "")
    assert seen[0][0] == [
        "claude", "-p", "hello", "--model", "sonnet", "--permission-mode", "plan", "--tools", "Read,Grep,Glob"
    ]
    assert seen[1][0] == [
        "codex", "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "hello"
    ]


def test_build_pr_body_passes_merge_gate_evidence_and_door_check():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    assert door_check_issue("chore: update upstream skills lockfile", su.TRACKING_ISSUE_BODY, {"verification-change"}, set(), {}) == []

    changes = [su.SkillChange("test-driven-development", "updated", "old1234", "new5678", "hash1", "hash2")]
    probes = [{"skill": "test-driven-development", "provider": "claude", "status": "passed", "excerpt": "Applied RED first."}]
    body = su.build_pr_body(
        issue_num=201,
        changes=changes,
        pytest_summary="860 passed, 0 failed, 0 skipped",
        validate_summary="2 valid, 0 with errors",
        probe_results=probes,
        skills_sha="abc123",
    )
    assert body.startswith("Closes #201\n")
    assert answer_kind(body) == "look"
    top = top_answer(body)
    assert len(top.splitlines()) <= 3
    for forbidden in (".json", ".py", ".yaml", ".md", "test_", "--"):
        assert forbidden not in top
    assert "old1234" in body and "new5678" in body
    assert "860 passed" in body and "2 valid, 0 with errors" in body
    assert "Applied RED first." in body

    junit = parse_junit(
        "<testsuites><testsuite>"
        '<testcase classname="tests.test_skill_update" name="test_exercise_changed_skills_requires_skill_verification_and_fails_on_refusal_or_error"/>'
        "</testsuite></testsuites>"
    )
    assert evidence_reasons(su.TRACKING_ISSUE_BODY, body, junit, {"skills-lock.json"}) == []


def test_render_weekly_plist_produces_valid_launchd_xml(tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    xml_text = su.render_weekly_plist(tmp_path / "repo", tmp_path / "logs")
    plist = plistlib.loads(xml_text.encode("utf-8"))
    assert plist["Label"] == "com.algosiliguri.ibkr-skill-update"
    assert plist["StartCalendarInterval"] == {"Weekday": 1, "Hour": 9, "Minute": 0}
    cmd = " ".join(plist["ProgramArguments"])
    assert "archon workflow run update-skills" in cmd
    assert "--branch skill-update-weekly" in cmd


def test_update_skills_workflow_contract():
    wf = yaml.safe_load(WORKFLOW.read_text())
    assert wf["name"] == "update-skills"
    assert wf["inputs"]["repo"]["default"] == "algoSiliguri/ibkr-trading"
    nodes = {n["id"]: n for n in wf["nodes"]}

    prep = nodes["prepare-and-update"]["bash"]
    assert "main|master|HEAD" in prep
    assert "git show origin/main:skills-lock.json" in prep
    assert "git checkout origin/main -- skills-lock.json" in prep
    assert "npx --yes skills install --frozen-lockfile -a claude-code" in prep
    assert "npx --yes skills update -p -y" in prep
    assert "skill_update.py diff" in prep

    val = nodes["validate"]
    assert val["depends_on"] == ["prepare-and-update"]
    assert "uv run pytest --junitxml=" in val["bash"]
    assert "archon validate workflows" in val["bash"]

    ex = nodes["exercise-skills"]
    assert ex["depends_on"] == ["validate"]
    assert ex["when"] == "$prepare-and-update.output == 'changed'"
    assert "skill_update.py exercise" in ex["bash"]

    rev = nodes["local-review"]
    assert rev["depends_on"] == ["exercise-skills"]
    assert rev["when"] == "$prepare-and-update.output == 'changed'"
    assert "codex review --base origin/main" in rev["bash"]
    assert "[P0]" in rev["bash"] and "[P1]" in rev["bash"]

    pr = nodes["open-pr"]
    assert pr["depends_on"] == ["local-review"]
    assert pr["when"] == "$prepare-and-update.output == 'changed'"
    assert "main|master|HEAD" in pr["bash"]
    assert 'push_branch="${issue_num}-skill-update"' in pr["bash"]
    assert pr["bash"].index("issue_num=") < pr["bash"].index('push_branch="${issue_num}-skill-update"')
    assert "--label ready-for-agent" not in pr["bash"]
    assert "--state open" in pr["bash"]
    assert "verification-change" in pr["bash"]
    assert "@codex review" in pr["bash"]

    noop = nodes["record-noop"]
    assert noop["depends_on"] == ["validate"]
    assert noop["when"] == "$prepare-and-update.output == 'no-changes'"
    assert "noop.json" in noop["bash"]


def test_skill_update_cli_diff_and_pr_body(tmp_path):
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    changes_out = tmp_path / "changes.json"
    before.write_text(json.dumps(_lock({"retro": ("c1", "h1")})))
    after.write_text(json.dumps(_lock({"retro": ("c2", "h2")})))

    r = subprocess.run(
        [sys.executable, str(SCRIPT), "diff", "--before", str(before), "--after", str(after), "--out", str(changes_out)],
        capture_output=True, text=True, check=True,
    )
    assert r.stdout.strip() == "changed"
    doc = json.loads(changes_out.read_text())
    assert doc["changed"] is True and doc["changes"][0]["name"] == "retro"

    probes = tmp_path / "probes.json"
    probes.write_text(json.dumps([{"skill": "retro", "provider": "claude", "status": "passed", "excerpt": "ok"}]))
    pr_out = tmp_path / "pr.md"
    subprocess.run(
        [
            sys.executable, str(SCRIPT), "pr-body",
            "--issue", "201",
            "--changes", str(changes_out),
            "--probes", str(probes),
            "--pytest-summary", "10 passed",
            "--validate-summary", "2 valid",
            "--skills-sha", "deadbeef",
            "--out", str(pr_out),
        ],
        capture_output=True, text=True, check=True,
    )
    rendered = pr_out.read_text()
    assert rendered.startswith("Closes #201\n")
    assert answer_kind(rendered) == "look"
