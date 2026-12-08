"""The shared agent setup must resolve the same way in every tool."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".agents" / "skills"


def test_claude_reads_the_shared_skills():
    link = ROOT / ".claude" / "skills"
    assert link.is_symlink() and link.resolve() == SKILLS.resolve()


def test_every_skill_has_a_skill_file():
    folders = [p for p in SKILLS.iterdir() if p.is_dir()]
    assert folders and all((p / "SKILL.md").is_file() for p in folders)


def test_agents_cannot_merge_or_push_main():
    deny = json.loads((ROOT / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    assert "Bash(gh pr merge:*)" in deny and "Bash(git push origin main:*)" in deny


def test_review_judge_runs_from_main_not_the_pr():
    workflow = (ROOT / ".github" / "workflows" / "merge-gate.yml").read_text()
    assert "ref: ${{ github.event.repository.default_branch }}" in workflow


def test_archon_workflow_pr_script_and_skills_lock_are_valid():
    import ast
    import yaml

    wf = yaml.safe_load((ROOT / ".archon" / "workflows" / "build-ticket.yaml").read_text())
    assert wf["name"] == "build-ticket"
    nodes = {n["id"]: n for n in wf["nodes"]}
    assert "${INPUTS_ISSUE}-" in nodes["fetch-issue"]["bash"] and "main|master|HEAD" in nodes["fetch-issue"]["bash"]
    assert "${INPUTS_ISSUE}-" in nodes["open-pr"]["bash"] and "main|master|HEAD" in nodes["open-pr"]["bash"]
    assert "skills-lock.sha256" in nodes["fetch-issue"]["bash"]

    loop = nodes["build-and-test"]
    assert loop["loop_group"]["max_iterations"] == 4
    test_node = next(n for n in loop["loop_group"]["nodes"] if n["id"] == "test")
    assert "uv run pytest --junitxml=" in test_node["bash"] and "-k " not in test_node["bash"]

    assert nodes["local-review"]["depends_on"] == ["build-and-test"]
    assert "codex review --base origin/main" in nodes["local-review"]["bash"]
    assert nodes["address-local-review"]["depends_on"] == ["local-review"]
    assert nodes["retest-after-review"]["depends_on"] == ["address-local-review"]
    assert "uv run pytest --junitxml=" in nodes["retest-after-review"]["bash"] and "-k " not in nodes["retest-after-review"]["bash"]
    assert nodes["open-pr"]["depends_on"] == ["retest-after-review"]

    ast.parse((ROOT / ".archon" / "scripts" / "make_pr_body.py").read_text())
    lock = json.loads((ROOT / "skills-lock.json").read_text())
    expected = {
        "grill-with-docs", "to-spec", "to-tickets", "retro",
        "test-driven-development", "systematic-debugging", "verification-before-completion",
        "constraint-driven-development", "doubt-driven-development",
    }
    assert lock["version"] == 2 and expected <= set(lock["skills"])


def test_make_pr_body_subprocess_uses_canonical_risk_classifier_and_gate_validation(tmp_path):
    import os
    import subprocess
    import sys

    from scripts.evidence_gate import evidence_reasons, parse_junit, result_proof_reasons

    script = ROOT / ".archon" / "scripts" / "make_pr_body.py"
    issue_body = "## Acceptance criteria\n- [ ] AC1: first\n- [ ] AC2: second\n"
    issue_json = tmp_path / "issue.json"
    issue_json.write_text(json.dumps({"number": 150, "body": issue_body}))
    junit = tmp_path / "junit.xml"
    junit.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.test_a" name="test_one"/>'
        '<testcase classname="tests.test_a" name="test_two"/>'
        '</testsuite></testsuites>'
    )
    summary = tmp_path / "summary.txt"
    summary.write_text("Tightens workflow checks.\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    def run_gen(changed_list, ac_map=None, proof_text=None, demo_text=None, out_name="pr.md"):
        changed_file = tmp_path / f"{out_name}.changed"
        changed_file.write_text("\n".join(changed_list) + "\n")
        ac_file = tmp_path / f"{out_name}.ac.json"
        ac_file.write_text(json.dumps(ac_map or {}))
        out_file = tmp_path / out_name
        cmd = [
            sys.executable, str(script),
            "--issue", "150", "--repo", "algoSiliguri/ibkr-trading",
            "--issue-json", str(issue_json), "--changed-files", str(changed_file),
            "--junit", str(junit), "--summary", str(summary),
            "--ac-evidence", str(ac_file), "--out", str(out_file),
        ]
        if proof_text is not None:
            pf = tmp_path / f"{out_name}.proof.md"
            pf.write_text(proof_text)
            cmd += ["--result-proof", str(pf)]
        if demo_text is not None:
            df = tmp_path / f"{out_name}.demo.txt"
            df.write_text(demo_text)
            cmd += ["--demo", str(df)]
        proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True)
        return proc, out_file.read_text()

    # 1. Subprocess with PYTHONPATH unset picks up scripts.merge_gate.risk_flags for .agents/skills/
    proc, skill_body = run_gen([".agents/skills/foo/SKILL.md"], {"AC1": ["test_one"], "AC2": [".agents/skills/foo/SKILL.md"]}, out_name="skills.md")
    assert proc.returncode == 0
    assert "## What do you need from me?\n**Look at this.**" in skill_body
    assert "changes guardrails" in skill_body

    # 2. Missing result proof on result-changing PR omits '(missing)' placeholder, fails gate AND CLI exits non-zero
    proc, bad_res_body = run_gen(["research/breakout.py"], {"AC1": ["test_one"], "AC2": ["test_two"]}, out_name="bad_res.md")
    assert proc.returncode == 1
    assert "(missing)" not in bad_res_body.split("### Try it")[0]
    junit_parsed = parse_junit(junit.read_text())
    assert result_proof_reasons(bad_res_body, junit_parsed, {"research/breakout.py"})

    # 3. Unmapped AC2 is marked 'not met' (never falls back to tests/test_safety.py) and rejected by evidence_reasons
    proc, partial_body = run_gen(["docs/note.md"], {"AC1": ["test_one"]}, out_name="partial.md")
    assert proc.returncode == 0
    assert "| AC1 | met | `test_one` |" in partial_body
    assert "| AC2 | not met |" in partial_body and "test_safety" not in partial_body
    assert any("AC2" in r for r in evidence_reasons(issue_body, partial_body, junit_parsed, {"docs/note.md"}))

    # 4. Valid AC mapping + valid result proof passes both evidence_reasons and result_proof_reasons
    valid_proof = "Approved rule: PRODUCT.md Strategy #3\nExample: tie -> no signal\nEvidence: `tests/test_a.py::test_two`\n"
    proc, ok_res_body = run_gen(
        ["research/breakout.py"],
        {"AC1": ["test_one"], "AC2": ["tests/test_a.py::test_two"]},
        proof_text=valid_proof,
        out_name="ok_res.md",
    )
    assert proc.returncode == 0
    assert evidence_reasons(issue_body, ok_res_body, junit_parsed, {"research/breakout.py"}) == []
    assert result_proof_reasons(ok_res_body, junit_parsed, {"research/breakout.py"}) == []

    # 5. Docs-only final spec whole-outcome demo preserves "Look at this."
    proc, demo_body = run_gen(
        ["README.md"],
        {"AC1": ["README.md"], "AC2": ["test_two"]},
        demo_text="Run the command and confirm exit 0.",
        out_name="demo.md",
    )
    assert proc.returncode == 0
    assert "## What do you need from me?\n**Look at this.** Run the command and confirm exit 0." in demo_body
