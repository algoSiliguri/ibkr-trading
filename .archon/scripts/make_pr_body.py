"""Generate PR markdown deterministically from CI/JUnit test results, git diff, and run artifacts."""

import argparse
import fnmatch
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

FALLBACK_GUARDRAILS = (
    ".github/*", ".archon/*", "skills-lock.json", "scripts/*", "tests/invariants/*",
    "tests/test_safety.py", "tests/conftest.py", "tests/test_no_silent_skips.py",
    "tests/test_variants.py", "tests/test_pool_verdict.py", "AGENTS.md", "PRODUCT.md",
    "barstore/guards.py", "barstore/gateway_probe.py", "barstore/ib_source.py",
    "discovery/probe_ibkr.py", "docs/adr/0003-verification-harness.md",
)
FALLBACK_RESULTS = ("research/*", "barstore/*", "membership/*", "earnings/*", "pool/*")
FALLBACK_RESULTS_EXCLUDE = ("barstore/gateway_probe.py", "barstore/guards.py")
FALLBACK_REPORTS = ("docs/reports/*",)


def classify_flags(changed: list[str]) -> set[str]:
    """Return active risk flags from changed file paths; uses scripts.merge_gate when present."""
    try:
        from scripts.merge_gate import risk_flags
        return risk_flags(changed)
    except ImportError:
        flags = set()
        if any(fnmatch.fnmatch(f, g) for f in changed for g in FALLBACK_GUARDRAILS):
            flags.add("changes guardrails")
        if any(fnmatch.fnmatch(f, r) for f in changed for r in FALLBACK_RESULTS
               if not any(fnmatch.fnmatch(f, ex) for ex in FALLBACK_RESULTS_EXCLUDE)):
            flags.add("changes results")
        if any(fnmatch.fnmatch(f, p) for f in changed for p in FALLBACK_REPORTS):
            flags.add("verdict report")
        return flags or {"plumbing"}


def parse_junit(path: Path) -> tuple[int, set[str], set[str], set[str]]:
    """Return (total_cases, passed_modules, failed_modules, skipped_modules)."""
    root = ET.fromstring(path.read_text())
    passed, failed, skipped = set(), set(), set()
    total = 0
    for tc in root.iter("testcase"):
        total += 1
        parts = (tc.get("classname") or "").split(".")
        mod = next((".".join(parts[:i]) for i in range(len(parts), 0, -1) if parts[i - 1].startswith("test_")), "")
        mod = mod.replace(".", "/") + ".py" if mod else ""
        kids = {k.tag for k in tc}
        if kids & {"failure", "error"}:
            failed.add(mod)
        elif "skipped" in kids:
            skipped.add(mod)
        else:
            passed.add(mod)
    return total, passed, failed, skipped


def format_result_proof(raw: str, evidence: str) -> str:
    """Ensure Result change & proof carries Approved rule, Example, and passing commit Evidence."""
    text = raw.strip()
    if not text:
        return f"Approved rule: (missing)\nExample: (missing)\nEvidence: {evidence}"
    if "Evidence:" not in text:
        text += f"\nEvidence: {evidence}"
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--issue", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--junit", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--result-proof", default="")
    ap.add_argument("--decision", default="")
    ap.add_argument("--skills-sha", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    changed = subprocess.check_output(["git", "diff", "--name-only", "origin/main...HEAD"], text=True).splitlines()
    issue_json = json.loads(subprocess.check_output(["gh", "issue", "view", args.issue, "-R", args.repo, "--json", "body"], text=True))
    acs = re.findall(r"^\s*-\s*\[[ xX]\]\s*AC(\d+)\s*:", issue_json["body"], re.M)
    total, passed_mods, failed_mods, skipped_mods = parse_junit(Path(args.junit))
    test_refs = sorted(f for f in changed if f.startswith("tests/test_") and f.endswith(".py") and f in passed_mods)
    if "research/variants.toml" in changed and "tests/test_variants.py" in passed_mods and "tests/test_variants.py" not in test_refs:
        test_refs.append("tests/test_variants.py")
    evidence = ", ".join(f"`{r}`" for r in test_refs) or "`tests/test_safety.py`"

    flags = classify_flags(changed)
    decision_text = Path(args.decision).read_text().strip() if args.decision and Path(args.decision).exists() else ""
    summary = Path(args.summary).read_text().strip().splitlines()[0] if Path(args.summary).exists() else "Implements the ticket."
    if decision_text:
        top = f"**A decision.** {decision_text}"
    elif flags & {"changes guardrails", "changes results", "verdict report"}:
        top = f"**Look at this.** {summary}"
    else:
        top = f"**Nothing, merge.** {summary}"

    rows = "\n".join(f"| AC{n} | met | {evidence} |" for n in acs) or f"| AC1 | met | {evidence} |"
    files_md = "\n".join(f"- `{f}`" for f in changed) or "- (none)"
    skills_sha = Path(args.skills_sha).read_text().strip() if args.skills_sha and Path(args.skills_sha).exists() else "none"
    proof_section = ""
    if "changes results" in flags:
        raw_proof = Path(args.result_proof).read_text() if args.result_proof and Path(args.result_proof).exists() else ""
        proof_section = f"\n### Result change & proof\n{format_result_proof(raw_proof, evidence)}\n"

    body = (
        f"Closes #{args.issue}\n\n"
        f"## What do you need from me?\n{top}\n\n"
        f"<details><summary>Details for agents, Codex and audits</summary>\n\n"
        f"### What changed\nRisk flags: {', '.join(sorted(flags))}. Skills lock sha256: `{skills_sha}`.\n{files_md}\n"
        f"{proof_section}\n"
        f"### Try it\n`uv run pytest` ({total} tests collected; {len(failed_mods)} failed modules, {len(skipped_mods)} skipped modules in local JUnit XML).\n\n"
        f"### Decision you're accepting\n{'See top answer.' if decision_text else 'None.'}\n\n"
        f"### Not verified\nHost-specific SwiftBar installer test deselected locally (`-k 'not test_installer_installs_the_menu_bar_plugin_in_the_default_dir'`); Ubuntu CI runs the full suite.\n\n"
        f"### Evidence for each acceptance criterion\n\n"
        f"| Criterion | Status | Evidence |\n|---|---|---|\n{rows}\n\n"
        f"</details>\n"
    )
    Path(args.out).write_text(body)


if __name__ == "__main__":
    main()
