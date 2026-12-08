"""Evidence check for the merge gate: every acceptance criterion of the closing issue is met, with evidence a machine
can verify. Pure functions; `scripts/merge_gate.py` fetches the inputs.

Evidence cell: backticked names. `test_x`, `tests/test_f.py::test_x` or `tests/test_f.py` must be in this commit's CI
results and passed (not skipped). A path to a non-code file must be changed in the PR. Anything else is not evidence.
"""

import re
import xml.etree.ElementTree as ET

from scripts.door_check import criteria

NONCODE_SUFFIXES = (".md", ".json", ".csv", ".txt", ".html", ".parquet", ".rst")
CODE_DIRS = (".github/", "scripts/", "tests/")  # a manifest-looking file here is still machinery, not a result
NUMBER = re.compile(r"^AC(\d+)\s*:")
TICK = re.compile(r"`([^`]+)`")
TEST_NAME = re.compile(r"^test_\w+$")


def criterion_numbers(issue_body):
    """AC numbers of the issue's criteria, in order (door_check guarantees the `ACn:` form)."""
    return [int(m.group(1)) for c in criteria(issue_body or "") if (m := NUMBER.match(c))]


def visible(text):
    """Markdown as rendered: without HTML comments and fenced code blocks."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    return re.sub(r"^(```|~~~).*?^\1.*?$", "", text, flags=re.S | re.M)


def evidence_rows(pr_body):
    """(rows, duplicates): rows maps number -> (status, evidence) from the table rows whose first cell is ACn."""
    rows, dups = {}, []
    for line in visible(pr_body).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        m = re.fullmatch(r"AC(\d+)", cells[0].strip("*_` "))
        if not m or len(cells) < 3:
            continue
        n = int(m.group(1))
        if n in rows:
            dups.append(n)
        rows[n] = (cells[1].strip("*_` ").lower(), "|".join(cells[2:]))
    return rows, dups


def parse_junit(xml_text):
    """[(module path, test name without parameters, 'passed'|'skipped'|'failed')] from a pytest junit file."""
    out = []
    for tc in ET.fromstring(xml_text).iter("testcase"):
        parts = (tc.get("classname") or "").split(".")
        mod = next((".".join(parts[:i]) for i in range(len(parts), 0, -1) if parts[i - 1].startswith("test_")), "")
        kids = {k.tag for k in tc}
        outcome = "failed" if kids & {"failure", "error"} else "skipped" if "skipped" in kids else "passed"
        out.append((mod.replace(".", "/") + ".py", tc.get("name", "").split("[")[0], outcome))
    return out


def _test_problem(ref, results):
    path, sep, name = ref.partition("::")
    if sep and not (path.endswith(".py") and TEST_NAME.match(name)):
        return f"`{ref}` does not name a test (use `tests/file.py::test_name`)"
    if not sep and not path.endswith(".py"):
        path, name = "", path  # a bare test name
    hits = [r for r in results if (not path or r[0] == path) and (not name or r[1] == name)]
    if not hits:
        return f"`{ref}` is not in this commit's test results"
    bad = sorted({o for _, _, o in hits if o != "passed"})
    return f"`{ref}` did not pass ({', '.join(bad)})" if bad else None


def _file_problem(path, changed):
    if path not in changed:
        return f"`{path}` is not changed in this PR"
    if not path.endswith(NONCODE_SUFFIXES) or path.startswith(CODE_DIRS):
        return f"`{path}` is code, not a result or document; cite the test that covers it"
    return None


def row_problems(evidence, results, changed, require_test=False):
    """Why the evidence cell proves nothing; empty when every cited item checks out and at least one exists."""
    problems, cited, tests_cited = [], 0, 0
    for ref in TICK.findall(evidence):
        ref = ref.strip()
        if TEST_NAME.match(ref) or "::" in ref or (ref.endswith(".py") and ref.startswith("tests/")):
            cited += 1
            tests_cited += 1
            problems.append(_test_problem(ref, results))
        elif " " not in ref and ("/" in ref or ref.endswith(NONCODE_SUFFIXES + (".py",))):
            cited += 1
            problems.append(_file_problem(ref, changed))
    errs = [p for p in problems if p]
    if require_test and tests_cited == 0:
        msg = "cites no passing test from this commit"
        if msg not in errs:
            errs.append(msg)
    return errs or ([] if cited else ["cites no test or changed file"])


def evidence_reasons(issue_body, pr_body, results, changed):
    """Reasons the PR's evidence does not show every criterion met. `issue_body` None means no closing issue."""
    if issue_body is None:
        return ["no closing issue (`Closes #n`)"]
    wanted = criterion_numbers(issue_body)
    if not wanted:
        return ["the closing issue has no numbered criteria (AC1:, AC2:, ...)"]
    rows, dups = evidence_rows(pr_body)
    reasons = [f"evidence table has AC{n} twice" for n in dups]
    reasons += [f"evidence table is missing AC{n}" for n in wanted if n not in rows]
    reasons += [f"evidence table has AC{n}, which the issue does not" for n in sorted(rows) if n not in wanted]
    for n in wanted:
        if n not in rows:
            continue
        status, evidence = rows[n]
        if status != "met":
            reasons.append(f"AC{n} is \"{status or 'blank'}\", not met")
            continue
        reasons += [f"AC{n}: {p}" for p in row_problems(evidence, results, changed)]
    return reasons


PROOF_HEADING = re.compile(r"^#+\s*Result change & proof\s*$", re.I | re.M)
PROOF_FIELDS = ("Approved rule", "Example", "Evidence")


def result_proof_reasons(pr_body, results, changed):
    """Reasons a result-changing PR lacks an approved rule, concrete example, and passing commit evidence."""
    text = visible(pr_body)
    m = PROOF_HEADING.search(text)
    if not m:
        return ["missing `### Result change & proof` section"]
    rest = text[m.end():]
    stop = re.search(r"^(?:#+\s|</details>)", rest, re.M)
    section = rest[:stop.start()] if stop else rest
    names = "|".join(PROOF_FIELDS)
    reasons, evidence_val = [], ""
    for field in PROOF_FIELDS:
        fm = re.search(
            rf"^\s*[-*]*\s*\**{field}\**\s*:(.*?)(?=^\s*[-*]*\s*\**(?:{names})\**\s*:|\Z)",
            section, re.M | re.S | re.I,
        )
        val = fm.group(1).strip() if fm else ""
        if not val:
            reasons.append(f"Result change & proof is missing `{field}:`")
        elif field == "Evidence":
            evidence_val = val
    if evidence_val:
        reasons += [f"Result proof: {p}" for p in row_problems(evidence_val, results, changed, require_test=True)]
    return reasons
