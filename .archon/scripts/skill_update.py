"""Helpers for the weekly upstream skill-update Archon workflow."""

import argparse
import json
import plistlib
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_LABEL = "com.algosiliguri.ibkr-skill-update"

TRACKING_ISSUE_BODY = """Type: agent

Automated weekly upstream skill update check detected new skill revisions in `skills-lock.json`.

## Acceptance criteria

- [ ] AC1: `skills-lock.json` is updated on the review branch and passes `uv run pytest` and `archon validate workflows`.
- [ ] AC2: Representative read-only skill probes pass on affected Archon providers before opening the PR.
"""


@dataclass(frozen=True)
class SkillChange:
    """One revision change between two skills-lock.json snapshots."""

    name: str
    kind: str  # "added" | "updated" | "removed"
    old_commit: str | None
    new_commit: str | None
    old_hash: str | None
    new_hash: str | None


REPRESENTATIVE_TASKS: dict[str, dict[str, object]] = {
    "constraint-driven-development": {
        "providers": ("claude",),
        "required_tokens": ("constraint",),
        "prompt": (
            "Read `.agents/skills/constraint-driven-development/SKILL.md` in this directory. "
            "Without editing any files, state in 2-3 sentences how hard constraints vs. soft preferences "
            "govern an IBKR read-only rule change, then end with `SKILL_VERIFIED: constraint-driven-development`."
        ),
    },
    "domain-modeling": {
        "providers": ("claude",),
        "required_tokens": ("domain",),
        "prompt": (
            "Read `.agents/skills/domain-modeling/SKILL.md` in this directory. "
            "Without editing any files, state in 2 sentences how glossary terms and ADRs keep domain concepts consistent, "
            "then end with `SKILL_VERIFIED: domain-modeling`."
        ),
    },
    "doubt-driven-development": {
        "providers": ("claude", "codex"),
        "required_tokens": ("doubt",),
        "prompt": (
            "Read `.agents/skills/doubt-driven-development/SKILL.md` in this directory. "
            "Without editing any files, list the top 2 edge-case doubts you would check before modifying "
            "a brokerage read-only guard or backtest fill rule, then end with `SKILL_VERIFIED: doubt-driven-development`."
        ),
    },
    "grill-with-docs": {
        "providers": ("claude",),
        "required_tokens": ("decision",),
        "prompt": (
            "Read `.agents/skills/grill-with-docs/SKILL.md` in this directory. "
            "Without editing any files, name the key principle for when to stop grilling and record settled decisions, "
            "then end with `SKILL_VERIFIED: grill-with-docs`."
        ),
    },
    "grilling": {
        "providers": ("claude",),
        "required_tokens": ("assumption", "question"),
        "prompt": (
            "Read `.agents/skills/grilling/SKILL.md` in this directory. "
            "Without editing any files, state in 2 sentences how grilling surfaces hidden assumptions via targeted questions, "
            "then end with `SKILL_VERIFIED: grilling`."
        ),
    },
    "retro": {
        "providers": ("claude",),
        "required_tokens": ("mechanical",),
        "prompt": (
            "Read `.agents/skills/retro/SKILL.md` in this directory. "
            "Without editing any files, summarize in 2 sentences how mechanical mistakes vs. judgment calls are separated, "
            "then end with `SKILL_VERIFIED: retro`."
        ),
    },
    "systematic-debugging": {
        "providers": ("claude",),
        "required_tokens": ("root cause",),
        "prompt": (
            "Read `.agents/skills/systematic-debugging/SKILL.md` in this directory. "
            "Without editing any files, state the required first phase (root cause investigation) before proposing any fix "
            "for a failing test, then end with `SKILL_VERIFIED: systematic-debugging`."
        ),
    },
    "test-driven-development": {
        "providers": ("claude", "codex"),
        "required_tokens": ("ValueError", "RED", "fail"),
        "prompt": (
            "Read `.agents/skills/test-driven-development/SKILL.md` in this directory. "
            "Without editing any files, design one minimal failing boundary test raising `ValueError` for "
            "`parse_positive_price('0')` and explain why RED must be verified first, "
            "then end with `SKILL_VERIFIED: test-driven-development`."
        ),
    },
    "to-spec": {
        "providers": ("claude",),
        "required_tokens": ("spec",),
        "prompt": (
            "Read `.agents/skills/to-spec/SKILL.md` in this directory. "
            "Without editing any files, state in 2 sentences what a spec defines before ticket splitting, "
            "then end with `SKILL_VERIFIED: to-spec`."
        ),
    },
    "to-tickets": {
        "providers": ("claude",),
        "required_tokens": ("acceptance",),
        "prompt": (
            "Read `.agents/skills/to-tickets/SKILL.md` in this directory. "
            "Without editing any files, describe how vertical-slice tickets and acceptance criteria should be bounded, "
            "then end with `SKILL_VERIFIED: to-tickets`."
        ),
    },
    "verification-before-completion": {
        "providers": ("claude",),
        "required_tokens": ("evidence",),
        "prompt": (
            "Read `.agents/skills/verification-before-completion/SKILL.md` in this directory. "
            "Without editing any files, state what evidence is required before claiming a check passed, "
            "then end with `SKILL_VERIFIED: verification-before-completion`."
        ),
    },
    "writing-for-agents": {
        "providers": ("claude",),
        "required_tokens": ("concise", "agent"),
        "prompt": (
            "Read `.agents/skills/writing-for-agents/SKILL.md` in this directory. "
            "Without editing any files, state in 2 sentences what makes an agent steering file effective and concise, "
            "then end with `SKILL_VERIFIED: writing-for-agents`."
        ),
    },
}


def diff_lockfiles(before: dict, after: dict) -> list[SkillChange]:
    """Return ordered revision diffs between two parsed skills-lock.json objects."""
    b_skills = before.get("skills") or {}
    a_skills = after.get("skills") or {}
    changes: list[SkillChange] = []
    for name in sorted(set(b_skills) | set(a_skills)):
        b = b_skills.get(name)
        a = a_skills.get(name)
        if b is None:
            changes.append(SkillChange(name, "added", None, a.get("commit"), None, a.get("computedHash")))
        elif a is None:
            changes.append(SkillChange(name, "removed", b.get("commit"), None, b.get("computedHash"), None))
        elif (b.get("commit"), b.get("computedHash")) != (a.get("commit"), a.get("computedHash")):
            changes.append(
                SkillChange(
                    name,
                    "updated",
                    b.get("commit"),
                    a.get("commit"),
                    b.get("computedHash"),
                    a.get("computedHash"),
                )
            )
    return changes


def _default_runner(provider: str, prompt: str, cwd: Path) -> tuple[int, str]:
    if provider == "claude":
        cmd = [
            "claude", "-p", prompt, "--model", "sonnet",
            "--permission-mode", "plan", "--tools", "Read,Grep,Glob",
        ]
    elif provider == "codex":
        cmd = [
            "codex", "exec", "--ephemeral", "--skip-git-repo-check",
            "-s", "read-only", prompt,
        ]
    else:
        raise ValueError(f"Unsupported provider: {provider!r}")
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        return proc.returncode, err
    return 0, (proc.stdout or "").strip()


def _as_change(item: SkillChange | dict) -> SkillChange:
    return item if isinstance(item, SkillChange) else SkillChange(**item)


REFUSAL_PHRASES = (
    "could not read",
    "cannot read",
    "unable to read",
    "unable to access",
    "permission denied",
    "skipped the task",
)


def exercise_changed_skills(
    changes: list[SkillChange | dict],
    staging_dir: Path,
    runner=None,
) -> list[dict[str, str]]:
    """Run one representative read-only task per changed skill and affected Archon provider."""
    run_fn = runner or _default_runner
    staging = Path(staging_dir)
    results: list[dict[str, str]] = []
    for raw in changes:
        change = _as_change(raw)
        if change.kind == "removed":
            results.append(
                {
                    "skill": change.name,
                    "provider": "none",
                    "status": "skipped",
                    "excerpt": "removed upstream",
                }
            )
            continue
        spec = REPRESENTATIVE_TASKS.get(change.name)
        if not spec:
            raise RuntimeError(f"No representative task configured for changed skill {change.name!r}")
        marker = f"SKILL_VERIFIED: {change.name}"
        required_tokens = tuple(str(t) for t in spec.get("required_tokens", ()))
        for provider in spec["providers"]:
            rc, output = run_fn(provider, spec["prompt"], staging)
            if rc != 0:
                raise RuntimeError(f"Representative probe failed for {change.name} ({provider}) [exit {rc}]: {output[:200]}")
            if not output or not output.strip():
                raise RuntimeError(f"Representative probe returned empty output for {change.name} ({provider})")
            body = output.replace(marker, "")
            lower = body.lower()
            refused = any(phrase in lower for phrase in REFUSAL_PHRASES)
            has_task_token = bool(body.strip()) and (
                not required_tokens or any(tok.lower() in lower for tok in required_tokens)
            )
            if marker not in output or refused or not has_task_token:
                raise RuntimeError(
                    f"Representative probe did not verify {change.name} ({provider}); "
                    f"missing_marker={marker not in output}, refused={refused}, has_task_token={has_task_token}"
                )
            first_line = output.strip().splitlines()[0][:240]
            results.append(
                {
                    "skill": change.name,
                    "provider": str(provider),
                    "status": "passed",
                    "excerpt": first_line,
                }
            )
    return results


def build_pr_body(
    issue_num: int | str,
    changes: list[SkillChange | dict],
    pytest_summary: str,
    validate_summary: str,
    probe_results: list[dict[str, str]],
    skills_sha: str,
) -> str:
    """Build a merge-gate-compliant PR body for upstream skill lock updates."""
    normalized = [_as_change(c) for c in changes]
    change_rows = "\n".join(
        f"| `{c.name}` | {c.kind} | `{c.old_commit or '-'}` -> `{c.new_commit or '-'}` | "
        f"`{(c.old_hash or '-')[:12]}` -> `{(c.new_hash or '-')[:12]}` |"
        for c in normalized
    ) or "| (none) | - | - | - |"
    probe_rows = "\n".join(
        f"| `{p['skill']}` | `{p['provider']}` | {p['status']} | {p['excerpt'].replace('|', '/')} |"
        for p in probe_results
    ) or "| (none) | - | - | - |"

    return (
        f"Closes #{issue_num}\n\n"
        "## What do you need from me?\n"
        "**Look at this.** Upstream agent skills have new revisions ready to adopt; "
        "automated tests, workflow validation, and representative skill probes all passed before opening this request.\n\n"
        "<details><summary>Details for agents, Codex and audits</summary>\n\n"
        "### What changed\n"
        f"Risk flags: changes guardrails. Skills lock sha256: `{skills_sha}`.\n"
        "- `skills-lock.json`\n\n"
        "| Skill | Change | Commit | Computed hash (prefix) |\n"
        "|---|---|---|---|\n"
        f"{change_rows}\n\n"
        "### Validation\n"
        f"- Test suite (`uv run pytest`): {pytest_summary}\n"
        f"- Workflow check (`archon validate workflows`): {validate_summary}\n\n"
        "### Representative skill probes\n"
        "| Skill | Provider | Status | Output excerpt |\n"
        "|---|---|---|---|\n"
        f"{probe_rows}\n\n"
        "### Decision you're accepting\n"
        "None.\n\n"
        "### Not verified\n"
        "None.\n\n"
        "### Evidence for each acceptance criterion\n\n"
        "| Criterion | Status | Evidence |\n"
        "|---|---|---|\n"
        "| AC1 | met | `skills-lock.json`, `tests/test_skill_update.py` |\n"
        "| AC2 | met | `tests/test_skill_update.py::test_exercise_changed_skills_requires_skill_verification_and_fails_on_refusal_or_error` |\n\n"
        "</details>\n"
    )


def default_repo_root() -> Path:
    dev = Path.home() / "Developer" / "ibkr-trading"
    if dev.is_dir():
        return dev
    return Path(__file__).resolve().parents[2]


def render_weekly_plist(
    repo_root: Path,
    logs_dir: Path,
    weekday: int = 1,
    hour: int = 9,
    minute: int = 0,
) -> str:
    """Render a macOS LaunchAgent plist running the weekly Archon skill update check."""
    home = Path.home()
    path_env = f"/opt/homebrew/bin:{home / '.local' / 'bin'}:{home / '.bun' / 'bin'}:/usr/local/bin:/usr/bin:/bin"
    repo = shlex.quote(str(repo_root))
    # Fast-forward the dedicated clone's main first. Any failed step stops the chain, so Archon starts only from a
    # clean checkout whose HEAD is exactly origin/main (not stale, dirty, ahead, or diverged).
    # After changing this, reinstall: render with `launchd-plist --out ~/Library/LaunchAgents/<label>.plist`, then
    # `launchctl bootout gui/$(id -u)/<label>` and `launchctl bootstrap gui/$(id -u) <plist>`.
    cmd = " && ".join([
        f"git -C {repo} fetch -q origin main",
        f'test -z "$(git -C {repo} status --porcelain)"',
        f"git -C {repo} checkout -q main",
        f"git -C {repo} merge -q --ff-only origin/main",
        f'test "$(git -C {repo} rev-parse HEAD)" = "$(git -C {repo} rev-parse origin/main)"',
        # A new dated branch each week gives a fresh worktree from that just-verified main; nothing is reused or reset.
        f"archon workflow run update-skills --cwd {repo} --branch skill-update-weekly-$(date +%Y%m%d) --no-wait",
    ])
    payload = {
        "Label": DEFAULT_LABEL,
        "ProgramArguments": ["/bin/sh", "-lc", cmd],
        "StartCalendarInterval": {"Weekday": weekday, "Hour": hour, "Minute": minute},
        "EnvironmentVariables": {"PATH": path_env},
        "StandardOutPath": str(Path(logs_dir) / "skill-update.out"),
        "StandardErrorPath": str(Path(logs_dir) / "skill-update.err"),
    }
    return plistlib.dumps(payload).decode("utf-8")


def _cmd_diff(args: argparse.Namespace) -> int:
    before = json.loads(Path(args.before).read_text())
    after = json.loads(Path(args.after).read_text())
    changes = diff_lockfiles(before, after)
    doc = {"changed": bool(changes), "changes": [asdict(c) for c in changes]}
    Path(args.out).write_text(json.dumps(doc, indent=2) + "\n")
    print("changed" if changes else "no-changes")
    return 0


def _cmd_exercise(args: argparse.Namespace) -> int:
    doc = json.loads(Path(args.changes).read_text())
    changes = [SkillChange(**c) for c in doc.get("changes", [])]
    results = exercise_changed_skills(changes, Path(args.staging))
    Path(args.out).write_text(json.dumps(results, indent=2) + "\n")
    print(f"exercised {len(results)} probe(s)")
    return 0


def _cmd_issue_body(args: argparse.Namespace) -> int:
    Path(args.out).write_text(TRACKING_ISSUE_BODY)
    return 0


def _cmd_pr_body(args: argparse.Namespace) -> int:
    doc = json.loads(Path(args.changes).read_text())
    changes = [SkillChange(**c) for c in doc.get("changes", [])]
    probes = json.loads(Path(args.probes).read_text()) if args.probes and Path(args.probes).exists() else []
    body = build_pr_body(
        issue_num=args.issue,
        changes=changes,
        pytest_summary=args.pytest_summary,
        validate_summary=args.validate_summary,
        probe_results=probes,
        skills_sha=args.skills_sha,
    )
    Path(args.out).write_text(body)
    return 0


def _cmd_launchd_plist(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root) if args.repo_root else default_repo_root()
    logs_dir = Path(args.logs_dir) if args.logs_dir else Path.home() / "Library" / "Logs" / "ibkr-archon"
    xml_text = render_weekly_plist(repo_root, logs_dir, weekday=args.weekday, hour=args.hour, minute=args.minute)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(xml_text)
    else:
        sys.stdout.write(xml_text)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_diff = sub.add_parser("diff")
    p_diff.add_argument("--before", required=True)
    p_diff.add_argument("--after", required=True)
    p_diff.add_argument("--out", required=True)
    p_diff.set_defaults(func=_cmd_diff)

    p_ex = sub.add_parser("exercise")
    p_ex.add_argument("--changes", required=True)
    p_ex.add_argument("--staging", required=True)
    p_ex.add_argument("--out", required=True)
    p_ex.set_defaults(func=_cmd_exercise)

    p_ib = sub.add_parser("issue-body")
    p_ib.add_argument("--out", required=True)
    p_ib.set_defaults(func=_cmd_issue_body)

    p_pr = sub.add_parser("pr-body")
    p_pr.add_argument("--issue", required=True)
    p_pr.add_argument("--changes", required=True)
    p_pr.add_argument("--probes", default="")
    p_pr.add_argument("--pytest-summary", required=True)
    p_pr.add_argument("--validate-summary", required=True)
    p_pr.add_argument("--skills-sha", default="none")
    p_pr.add_argument("--out", required=True)
    p_pr.set_defaults(func=_cmd_pr_body)

    p_pl = sub.add_parser("launchd-plist")
    p_pl.add_argument("--repo-root", default="")
    p_pl.add_argument("--logs-dir", default="")
    p_pl.add_argument("--weekday", type=int, default=1)
    p_pl.add_argument("--hour", type=int, default=9)
    p_pl.add_argument("--minute", type=int, default=0)
    p_pl.add_argument("--out", default="")
    p_pl.set_defaults(func=_cmd_launchd_plist)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
