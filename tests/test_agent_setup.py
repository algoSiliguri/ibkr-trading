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
    workflow = (ROOT / ".github" / "workflows" / "review-currency.yml").read_text()
    assert "ref: ${{ github.event.repository.default_branch }}" in workflow
