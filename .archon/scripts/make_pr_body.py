"""Generate PR markdown deterministically from CI/JUnit test results, git diff, and run artifacts."""

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if (REPO_ROOT / "scripts" / "merge_gate.py").is_file() and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FALLBACK_GUARDRAILS = (
    ".github/*", ".archon/*", "skills-lock.json", "scripts/*", "tests/invariants/*",
    "tests/test_safety.py", "tests/conftest.py", "tests/test_no_silent_skips.py",
    "tests/test_variants.py", "tests/test_pool_verdict.py", "AGENTS.md", "PRODUCT.md",
    ".agents/skills/*", "barstore/guards.py", "barstore/gateway_probe.py",
    "barstore/ib_source.py", "discovery/probe_ibkr.py", "docs/adr/0003-verification-harness.md",
)
FALLBACK_RESULTS = ("research/*", "barstore/*", "membership/*", "earnings/*", "pool/*")
FALLBACK_RESULTS_EXCLUDE = ("barstore/gateway_probe.py", "barstore/guards.py")
FALLBACK_REPORTS = ("docs/reports/*",)
PROOF_FIELDS = ("Approved rule", "Example", "Evidence")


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


def _parse_junit_fallback(xml_text: str) -> list[tuple[str, str, str]]:
    out = []
    for tc in ET.fromstring(xml_text).iter("testcase"):
        parts = (tc.get("classname") or "").split(".")
        mod = next((".".join(parts[:i]) for i in range(len(parts), 0, -1) if parts[i - 1].startswith("test_")), "")
        kids = {k.tag for k in tc}
        outcome = "failed" if kids & {"failure", "error"} else "skipped" if "skipped" in kids else "passed"
        out.append((mod.replace(".", "/") + ".py" if mod else "", (tc.get("name") or "").split("[")[0], outcome))
    return out


def load_junit_results(path: Path) -> list[tuple[str, str, str]]:
    """Return [(module_path, test_name, outcome)] using scripts.evidence_gate when present."""
    xml_text = path.read_text()
    try:
        from scripts.evidence_gate import parse_junit
        return parse_junit(xml_text)
    except ImportError:
        return _parse_junit_fallback(xml_text)


def _check_row(cell: str, results: list[tuple[str, str, str]], changed: set[str], require_test: bool = False) -> list[str]:
    try:
        from scripts.evidence_gate import row_problems
        return row_problems(cell, results, changed, require_test=require_test)
    except ImportError:
        passed = {m for m, _, o in results if o == "passed"} | {t for _, t, o in results if o == "passed"}
        refs = re.findall(r"`([^`]+)`", cell)
        if not refs:
            return ["cites no test or changed file"]
        test_hits = [r for r in refs if r in passed or r.startswith("tests/")]
        if require_test and not test_hits:
            return ["cites no passing test from this commit"]
        return []


def _issue_ac_numbers(issue_body: str) -> list[int]:
    try:
        from scripts.evidence_gate import criterion_numbers
        return criterion_numbers(issue_body)
    except ImportError:
        return [int(n) for n in re.findall(r"^\s*(?:-\s*\[[ xX]\]\s*)?AC(\d+)\s*:", issue_body or "", re.M)]


_PARAM_TEST_REF = re.compile(r"^((?:[^\s:]+\.py::)?test_\w+)\[.*\]$")


def _normalize_test_ref(ref: str) -> str:
    """Strip pytest parametrize suffixes (`[variant3]`) from test references; keep file paths intact."""
    m = _PARAM_TEST_REF.match(ref)
    return m.group(1) if m else ref


def _normalize_refs(raw_refs) -> list[str]:
    if isinstance(raw_refs, str):
        items = [raw_refs]
    elif isinstance(raw_refs, list):
        items = [x for x in raw_refs if isinstance(x, str)]
    else:
        return []
    normalized = (_normalize_test_ref(r.strip().strip("`")) for r in items)
    return list(dict.fromkeys(r for r in normalized if r))


def _passing_test_refs(ac_evidence: dict[str, object], junit_results: list[tuple[str, str, str]], changed: set[str]) -> str:
    """Collect passing test refs already cited in AC evidence (never fabricates fallback tests)."""
    refs: list[str] = []
    for raw in ac_evidence.values():
        for ref in _normalize_refs(raw):
            if ref in refs:
                continue
            if not _check_row(f"`{ref}`", junit_results, changed, require_test=True):
                refs.append(ref)
    return ", ".join(f"`{r}`" for r in refs)


def format_result_proof(raw: str, default_evidence: str = "") -> str:
    """Render Result change & proof preserving empty fields instead of fabricating placeholders."""
    text = raw.strip()
    names = "|".join(PROOF_FIELDS)
    parsed: dict[str, str] = {}
    for field in PROOF_FIELDS:
        m = re.search(
            rf"^\s*[-*]*\s*\**{field}\**\s*:(.*?)(?=^\s*[-*]*\s*\**(?:{names})\**\s*:|\Z)",
            text, re.M | re.S | re.I,
        )
        parsed[field] = m.group(1).strip() if m else ""
    if not parsed["Evidence"] and default_evidence:
        parsed["Evidence"] = default_evidence
    return "\n".join(
        f"{field}: {parsed[field]}".rstrip() if parsed[field] else f"{field}:"
        for field in PROOF_FIELDS
    )


def build_pr_body(
    issue_num: str,
    issue_body: str,
    changed: list[str],
    junit_results: list[tuple[str, str, str]],
    summary: str,
    ac_evidence: dict[str, object] | None = None,
    raw_proof: str = "",
    decision_text: str = "",
    demo_text: str = "",
    skills_sha: str = "none",
    not_verified: str = "None.",
) -> str:
    """Assemble PR markdown body deterministically from issue metadata, diff paths, JUnit results, and artifacts."""
    changed_set = set(changed)
    ac_map = ac_evidence or {}
    flags = classify_flags(changed)

    if decision_text:
        top = f"**A decision.** {decision_text}"
    elif demo_text:
        top = f"**Look at this.** {demo_text}"
    elif flags & {"changes guardrails", "changes results", "verdict report"}:
        top = f"**Look at this.** {summary}"
    else:
        top = f"**Nothing, merge.** {summary}"

    wanted = _issue_ac_numbers(issue_body)
    row_lines = []
    for n in wanted:
        raw_refs = ac_map.get(f"AC{n}")
        if raw_refs is None:
            raw_refs = ac_map.get(str(n))
        refs = _normalize_refs(raw_refs)
        cell = ", ".join(f"`{r}`" for r in refs)
        problems = _check_row(cell, junit_results, changed_set) if refs else ["missing"]
        if refs and not problems:
            row_lines.append(f"| AC{n} | met | {cell} |")
        else:
            row_lines.append(f"| AC{n} | not met | {cell or '(missing)'} |")
    rows = "\n".join(row_lines) if row_lines else "| AC1 | not met | (missing) |"

    proof_section = ""
    if "changes results" in flags:
        default_ev = _passing_test_refs(ac_map, junit_results, changed_set)
        proof_section = f"\n### Result change & proof\n{format_result_proof(raw_proof, default_ev)}\n"

    total = len(junit_results)
    failed_cnt = sum(1 for _, _, o in junit_results if o == "failed")
    skipped_cnt = sum(1 for _, _, o in junit_results if o == "skipped")
    files_md = "\n".join(f"- `{f}`" for f in changed) or "- (none)"

    return (
        f"Closes #{issue_num}\n\n"
        f"## What do you need from me?\n{top}\n\n"
        f"<details><summary>Details for agents, Codex and audits</summary>\n\n"
        f"### What changed\nRisk flags: {', '.join(sorted(flags))}. Skills lock sha256: `{skills_sha}`.\n{files_md}\n"
        f"{proof_section}\n"
        f"### Try it\n`uv run pytest` ({total} tests collected; {failed_cnt} failed, {skipped_cnt} skipped in local JUnit XML).\n\n"
        f"### Decision you're accepting\n{'See top answer.' if decision_text else 'None.'}\n\n"
        f"### Not verified\n{not_verified}\n\n"
        f"### Evidence for each acceptance criterion\n\n"
        f"| Criterion | Status | Evidence |\n|---|---|---|\n{rows}\n\n"
        f"</details>\n"
    )


def parse_name_status(raw: bytes | str) -> list[str]:
    """Extract both old and new paths from `git diff --name-status -z` output."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    tokens = text.split("\x00")
    paths: list[str] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if not status:
            i += 1
            continue
        if status[0] in ("R", "C") and i + 2 < len(tokens):
            paths.extend((tokens[i + 1], tokens[i + 2]))
            i += 3
        elif i + 1 < len(tokens):
            paths.append(tokens[i + 1])
            i += 2
        else:
            i += 1
    return list(dict.fromkeys(p for p in paths if p))


def changed_paths_from_git(base_ref: str = "origin/main") -> list[str]:
    """Return changed file paths against base_ref, including original rename/copy paths."""
    raw = subprocess.check_output(["git", "diff", "--name-status", "-z", f"{base_ref}...HEAD"])
    return parse_name_status(raw)


def _read_optional(path_str: str, default: str = "") -> str:
    if path_str and Path(path_str).exists():
        return Path(path_str).read_text().strip()
    return default


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--issue", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--issue-json", default="")
    ap.add_argument("--changed-files", default="")
    ap.add_argument("--junit", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--ac-evidence", default="")
    ap.add_argument("--result-proof", default="")
    ap.add_argument("--decision", default="")
    ap.add_argument("--demo", default="")
    ap.add_argument("--not-verified", default="")
    ap.add_argument("--skills-sha", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if args.changed_files:
        changed = [line.strip() for line in Path(args.changed_files).read_text().splitlines() if line.strip()]
    else:
        changed = changed_paths_from_git("origin/main")

    if args.issue_json and Path(args.issue_json).exists():
        issue_data = json.loads(Path(args.issue_json).read_text())
    else:
        issue_data = json.loads(
            subprocess.check_output(["gh", "issue", "view", args.issue, "-R", args.repo, "--json", "body"], text=True)
        )

    junit_results = load_junit_results(Path(args.junit))
    ac_evidence = json.loads(Path(args.ac_evidence).read_text()) if args.ac_evidence and Path(args.ac_evidence).exists() else {}
    summary_raw = _read_optional(args.summary)
    summary = summary_raw.splitlines()[0] if summary_raw else "Implements the ticket."
    raw_proof = _read_optional(args.result_proof)
    decision_text = _read_optional(args.decision)
    demo_text = _read_optional(args.demo)
    not_verified = _read_optional(args.not_verified, "None.") or "None."
    skills_sha = _read_optional(args.skills_sha, "none") or "none"

    body = build_pr_body(
        issue_num=args.issue,
        issue_body=issue_data.get("body") or "",
        changed=changed,
        junit_results=junit_results,
        summary=summary,
        ac_evidence=ac_evidence,
        raw_proof=raw_proof,
        decision_text=decision_text,
        demo_text=demo_text,
        skills_sha=skills_sha,
        not_verified=not_verified,
    )
    Path(args.out).write_text(body)

    if "changes results" in classify_flags(changed):
        from scripts.evidence_gate import result_proof_reasons
        reasons = result_proof_reasons(body, junit_results, set(changed))
        if reasons:
            for r in reasons:
                print(f"result-proof error: {r}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
