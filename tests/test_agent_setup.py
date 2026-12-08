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
    loop = next(n for n in wf["nodes"] if n["id"] == "build-and-test")
    assert loop["loop_group"]["max_iterations"] == 4
    assert "skills-lock.sha256" in wf["nodes"][0]["bash"]

    ast.parse((ROOT / ".archon" / "scripts" / "make_pr_body.py").read_text())
    lock = json.loads((ROOT / "skills-lock.json").read_text())
    expected = {
        "grill-with-docs", "to-spec", "to-tickets", "retro",
        "test-driven-development", "systematic-debugging", "verification-before-completion",
        "constraint-driven-development", "doubt-driven-development",
    }
    assert lock["version"] == 2 and expected <= set(lock["skills"])
