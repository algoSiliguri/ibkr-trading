"""Merge gate: a PR is ready when CI passed, Codex reviewed its head commit with nothing unresolved, and it doesn't
conflict with main.

Runs from the default branch (so a PR can't change its judge) when CI finishes or Codex comments. It sets the
`codex-review` commit status, adds or removes the `merge-ready` label, and pings the owner once per head commit.
The ping is the PR's own top answer plus the spec it is part of; the gate adds no card of its own.
"""

import ast
import base64
from collections import Counter
import fnmatch
import io
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

from scripts.evidence_gate import evidence_reasons, parse_junit, result_proof_reasons, visible
from scripts.review_currency import latest_state, verdict

OWNER = "algoSiliguri"
PING = "<!-- merge-ready-ping {sha} -->"
GATE_STATUS_MARKER = "<!-- merge-gate-status -->"
CHECK_WORKFLOW = ".github/workflows/check.yml"
CI_JOBS = {"test"}
PENDING_RESULTS_REASON = "CI test results for this commit are still running"


def _is_check_workflow(run):
    if "path" in run:
        return run["path"] == CHECK_WORKFLOW
    return run.get("name") == "check"


def ci_checks(checks, workflow_runs=None):
    """Only check runs belonging to `.github/workflows/check.yml`, ignoring `merge-gate` (`gate`, `gate (N)`, `gate-targets`) and other workflows."""
    if workflow_runs is None:
        return [c for c in checks if c.get("name") in CI_JOBS]
    suites = {r["check_suite_id"] for r in workflow_runs
              if _is_check_workflow(r) and r.get("check_suite_id") is not None}
    if not suites and any(_is_check_workflow(r) and "check_suite_id" not in r for r in workflow_runs):
        return [c for c in checks if c.get("name") in CI_JOBS]
    return [c for c in checks if (c.get("check_suite") or {}).get("id") in suites]


def gate(checks, codex, mergeable=True, risk_class=None, answer=None, evidence=(), result_proof=(),
         workflow_runs=None, ci_errors=(), checks_verified=False, test_changes=(), answer_problems=(),
         guardrail_problems=()):
    """Pure decision: (check runs on the head commit, Codex verdict, GitHub's mergeable, the PR's risk flags,
    top answer kind, AC evidence reasons, result proof reasons, undeclared test assertion changes,
    top answer token problems) -> reasons it is not ready."""
    if not checks_verified:
        checks = ci_checks(checks, workflow_runs)
    flags = {risk_class} if isinstance(risk_class, str) else set(risk_class or ())
    reasons = list(ci_errors) if ci_errors else ([] if checks else ["CI has not run on this commit"])
    if mergeable is False:
        reasons.append("conflicts with main")
    elif mergeable is None:
        reasons.append("GitHub has not finished checking for conflicts")
    for c in checks:
        if c["status"] != "completed":
            reasons.append(f"CI `{c['name']}` still running")
        elif c["conclusion"] not in ("success", "skipped", "neutral"):
            reasons.append(f"CI `{c['name']}` {c['conclusion']}")
    if codex[0] != "success":
        reasons.append(codex[1])
    needs_owner_look = bool(flags & {"changes guardrails", "changes results", "verdict report"})
    if needs_owner_look and answer not in ("look", "decision"):
        reasons.append('changes guardrails/results/verdicts; the PR must answer "Look at this" or "A decision"')
    extra = list(result_proof) if "changes results" in flags else []
    return list(dict.fromkeys(reasons + list(evidence) + extra + list(test_changes) + list(answer_problems)
                               + list(guardrail_problems)))


def _is_pending_reason(reason, codex):
    return (reason == "CI has not run on this commit"
            or reason == "GitHub Actions CI status could not be read"
            or reason == "GitHub has not finished checking for conflicts"
            or reason.endswith("still running")
            or (codex[0] == "pending" and reason == codex[1]))


def gate_status(checks, codex, mergeable, reasons):
    """-> (state, description) for the PR-visible `merge-gate` commit status."""
    if not reasons:
        return "success", "Ready to merge"
    actionable = [r for r in reasons if not _is_pending_reason(r, codex)]
    if not actionable:
        return "pending", reasons[0][:140]
    return "failure", actionable[0][:140]


ANSWER_HEADING = re.compile(r"^#+\s*What do you need from me\?\s*$", re.I | re.M)


def _answer_lines(body):
    m = ANSWER_HEADING.search(body or "")
    if not m:
        return []
    lines = []
    for line in re.sub(r"<!--.*?-->", "", body[m.end():], flags=re.S).splitlines():
        if re.match(r"^\s*(?:#{1,6}(?:\s|$)|<details|\|)", line):
            break
        if line.strip():
            lines.append(line.strip())
    return lines


def top_answer(body):
    """The PR's answer to "What do you need from me?": its first three non-empty lines, up to the next heading."""
    return "\n".join(_answer_lines(body)[:3])


_BACKTICK_RE = re.compile(r"`[^`]+`")
_NUMERIC_RATIO_RE = re.compile(r"^\d+(?:\.\d+)?/\d+(?:\.\d+)?(?:/\d+)?$")
_RATE_RE = re.compile(r"^\$?\d+(?:\.\d+)?/[A-Za-z]+$")
_PATH_TOKEN_RE = re.compile(r"^(?:(?:~|\.\.?|[A-Za-z0-9._-]+)/[A-Za-z0-9._/-]*|/[A-Za-z0-9._/-]+)$")
_PATH_PREFIXES = ("scripts", "tests", "docs", "research", "barstore", "membership", "earnings", "pool",
                  "discovery", "src", "tmp", "var", "etc", "usr", "bin", "opt", "home", "users", "library")
_FILENAME_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_.-]+\.(?:py|md|json|html|csv|toml|ya?ml)\b", re.I)
_TEST_ID_RE = re.compile(r"\btest_[A-Za-z0-9_]+\b")
_CLI_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--?[A-Za-z][A-Za-z0-9_-]*\b")


def _is_path_token(tok):
    if "/" not in tok or _NUMERIC_RATIO_RE.match(tok) or _RATE_RE.match(tok) or not _PATH_TOKEN_RE.match(tok):
        return False
    if tok.startswith(("/", "~/", "./", "../", ".")) or tok.endswith("/") or tok.count("/") >= 2:
        return True
    parts = tok.split("/")
    if parts[0].lower() in _PATH_PREFIXES:
        return True
    return any(re.search(r"[._0-9]", p) for p in parts)


def top_answer_forbidden_tokens(body):
    """Backticks, slash paths, code/data filenames, test_ identifiers, and CLI flags in the top answer."""
    text = "\n".join(_answer_lines(body))
    if not text:
        return []
    hits, chars = [], list(text)

    def mask(start, end):
        for i in range(start, end):
            chars[i] = " "

    for m in _BACKTICK_RE.finditer(text):
        hits.append((m.start(), m.group(0)))
        mask(m.start(), m.end())

    masked = "".join(chars)
    for m in re.finditer(r"[^\s()\[\]<>]+", masked):
        raw = m.group(0)
        tok = raw.lstrip(",;:\"'*").rstrip(".,;:!?\"'*")  # keep leading dots: .github/workflows is a path
        if _is_path_token(tok):
            hits.append((m.start(), tok))
            mask(m.start(), m.end())

    for pat in (_FILENAME_RE, _TEST_ID_RE, _CLI_FLAG_RE):
        masked = "".join(chars)
        for m in pat.finditer(masked):
            hits.append((m.start(), m.group(0)))
            mask(m.start(), m.end())

    return list(dict.fromkeys(tok for _, tok in sorted(hits)))


def top_answer_reasons(body):
    """Reasons the owner's top answer contains code/file/flag tokens instead of plain words."""
    tokens = top_answer_forbidden_tokens(body)
    if not tokens:
        return []
    return [f"top answer must be plain words (found: {', '.join(tokens)})"]


def answer_kind(body):
    """nothing / decision / look, from how the top answer starts; None when it is missing or unrecognised."""
    first = re.sub(r"[*_`>\s]+", " ", top_answer(body).split("\n")[0]).strip().lower()
    for kind, start in (("nothing", "nothing"), ("decision", "a decision"), ("look", "look at this")):
        if first.startswith(start):
            return kind
    return None


VERIFICATION_GUARDRAILS = [
    ".github/*", ".archon/*", "skills-lock.json",
    "scripts/merge_gate.py", "scripts/review_currency.py", "scripts/evidence_gate.py",
    "scripts/door_check.py", "scripts/run_allowlist.json", "scripts/run_executor.py",
    "scripts/run_job.py",
    "barstore/guards.py", "barstore/gateway_probe.py", "barstore/ib_source.py", "discovery/probe_ibkr.py",
    "tests/test_safety.py", "AGENTS.md", "docs/adr/0003-verification-harness.md",
    # Verification harness (ADR 0003): invariants and step 1 integrity rules hold across every variant.
    "tests/invariants/*", "tests/conftest.py", "tests/test_no_silent_skips.py", "tests/test_variants.py",
    "tests/test_pool_verdict.py",
]
PRODUCT_DOCS = ["PRODUCT.md", "docs/strategies/*", "docs/adr/*"]
GUARDRAILS = [*VERIFICATION_GUARDRAILS, *PRODUCT_DOCS]
RESULTS = ["research/*", "barstore/*", "membership/*", "earnings/*", "pool/*"]  # fnmatch's * crosses "/"
RESULTS_EXCLUDE = ("barstore/gateway_probe.py", "barstore/guards.py")
REPORTS = ["docs/reports/*"]


def risk_flags(files):
    """Set of active risk categories for the changed file paths."""
    flags = set()
    if any(fnmatch.fnmatch(f, g) for f in files for g in GUARDRAILS):
        flags.add("changes guardrails")
    if any(fnmatch.fnmatch(f, r) for f in files for r in RESULTS
           if not any(fnmatch.fnmatch(f, ex) for ex in RESULTS_EXCLUDE)):
        flags.add("changes results")
    if any(fnmatch.fnmatch(f, p) for f in files for p in REPORTS):
        flags.add("verdict report")
    return flags or {"plumbing"}


def _is_verification_guardrail(f):
    return any(fnmatch.fnmatch(f, g) for g in VERIFICATION_GUARDRAILS)


def _is_product(f):
    return (any(fnmatch.fnmatch(f, r) for r in RESULTS)
            and not any(fnmatch.fnmatch(f, ex) for ex in RESULTS_EXCLUDE))


def guardrail_reasons(files, labels):
    """Reasons a PR touching verification-guardrail paths breaks the rule: labelled `verification-change`, and never mixed with product code."""
    guard = [f for f in files if _is_verification_guardrail(f)]
    if not guard:
        return []
    reasons = []
    if "verification-change" not in set(labels):
        reasons.append(f"changes guardrail files ({guard[0]}) without the `verification-change` label")
    product = [f for f in files if not _is_verification_guardrail(f) and _is_product(f)]
    if product:
        reasons.append(f"mixes guardrail files ({guard[0]}) with product code ({product[0]}); split into separate PRs")
    return reasons


def risk(files):
    """Highest risk class that applies to the changed file paths."""
    flags = risk_flags(files)
    for name in ("changes guardrails", "changes results", "verdict report"):
        if name in flags:
            return name
    return "plumbing"


def closing_issue(body):
    m = re.search(r"\b(?:closes|fixes|resolves)\s+#(\d+)", body or "", re.I)
    return int(m.group(1)) if m else None


def part_of(issue, parent):
    """The spec's title in plain words, or the ticket's own title when there is no spec."""
    title = parent["title"] if parent else issue["title"]
    title = re.sub(r"\s*\(readiness step \d+\)\s*$", "", title)
    return re.sub(r"^spec:\s*", "", title, flags=re.I)


def merge_order(prs):
    """prs: dicts with number, risk, spec (number or None), ticket (position), created. Guardrails first, then
    ticket order within a spec, then oldest (a spec's PRs sit where its oldest PR would)."""
    oldest = {}
    for p in prs:
        if p["spec"] is not None:
            oldest[p["spec"]] = min(oldest.get(p["spec"], p["created"]), p["created"])

    def key(p):
        slot = oldest[p["spec"]] if p["spec"] is not None else p["created"]
        return (p["risk"] != "changes guardrails", slot, p["spec"] or 0, p["ticket"], p["created"])
    return [p["number"] for p in sorted(prs, key=key)]


def ping_body(sha, pr, part, answer, order):
    text = (f"{PING.format(sha=sha)}\n@{OWNER} #{pr} is ready to merge.\n\n{answer}\n\nPart of: {part}")
    if len(order) > 1:
        text += f"\n\nMerge order ({len(order)} merge-ready): " + ", ".join(f"#{n}" for n in order) + f". Merge #{order[0]} first."
    return text


def gh(*args, data=None):
    out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, input=data).stdout
    return json.loads(out) if out.strip() else None


def info(repo, pr):
    """Part-of title and ordering key for one PR, from GitHub links."""
    p = gh("api", f"repos/{repo}/pulls/{pr}")
    files = [x for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr}/files") for f in page
             for x in (f["filename"], f.get("previous_filename")) if x]  # a rename touches both paths
    n = closing_issue(p["body"])
    issue = parent = None
    siblings = []
    if n:
        try:
            issue = gh("api", f"repos/{repo}/issues/{n}")
        except subprocess.CalledProcessError as e:
            if "404" not in (e.stderr or ""):
                raise
        try:
            parent = gh("api", f"repos/{repo}/issues/{n}/parent") if issue else None
        except subprocess.CalledProcessError as e:
            if "404" not in (e.stderr or ""):  # 404 means no parent; anything else is a real failure
                raise
            parent = None
        if parent:
            siblings = [s for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{parent['number']}/sub_issues")
                        for s in page]
    nums = [s["number"] for s in siblings]
    line = part_of(issue, parent) if issue else "the linked issue could not be found"
    return {"number": pr, "risk": risk(files), "line": line, "body": p["body"], "spec": parent["number"] if parent else None,
            "ticket": nums.index(n) if n in nums else 0, "created": p["created_at"]}


def download(repo, artifact):
    """The zip bytes of one workflow artifact."""
    return subprocess.run(["gh", "api", f"repos/{repo}/actions/artifacts/{artifact}/zip"], check=True, capture_output=True).stdout


def published_results(repo, head):
    """Test outcomes CI published for this commit: [(module path, test, outcome)], [] when there are none.
    A commit has a push run and a pull_request run; both must be readable, so a test counts as passed only if every
    published copy passed it."""
    out = []
    for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs?head_sha={head}"):
        for run in page["workflow_runs"]:
            # push runs check out the exact head; pull_request runs test a merge with main, whose extra tests prove nothing here
            if not _is_check_workflow(run) or run["status"] != "completed" or run["event"] != "push":
                continue
            for pg in gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs/{run['id']}/artifacts"):
                for art in pg["artifacts"]:
                    if art["name"] != "test-results" or art["expired"]:
                        continue
                    with zipfile.ZipFile(io.BytesIO(download(repo, art["id"]))) as z:
                        out += [r for n in z.namelist() if n.endswith(".xml") for r in parse_junit(z.read(n))]
    return out


def _results_pending(repo, head, checks=None):
    """True when the push check workflow producing test results has not finished yet."""
    if checks is not None and (not checks or any(c.get("status") != "completed" for c in checks)):
        return True
    pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs?head_sha={head}")
    if pages:
        for page in pages:
            for run in page.get("workflow_runs", []):
                if _is_check_workflow(run) and run.get("event") == "push" and run.get("status") != "completed":
                    return True
    return False


def _head_results(repo, head, checks=None):
    try:
        results = published_results(repo, head)
    except (subprocess.CalledProcessError, zipfile.BadZipFile, ET.ParseError) as e:
        return None, [f"CI test results for this commit could not be read ({type(e).__name__})"]
    if not results:
        if _results_pending(repo, head, checks):
            return None, [PENDING_RESULTS_REASON]
        return None, ["CI has not published test results for this commit"]
    return results, []


def evidence(repo, p, head, files, checks=None):
    """Reasons the PR's evidence table does not show every criterion of its closing issue met."""
    n = closing_issue(visible(p["body"]))
    issue = None
    if n:
        try:
            issue = gh("api", f"repos/{repo}/issues/{n}")
        except subprocess.CalledProcessError as e:
            if "404" not in (e.stderr or ""):
                raise
    if issue is None or "pull_request" in issue:
        return evidence_reasons(None, p["body"], [], set())
    results, errs = _head_results(repo, head, checks)
    if errs:
        return errs
    return evidence_reasons(issue.get("body") or "", p["body"], results, set(files))


def result_proof(repo, p, head, files, checks=None):
    """Reasons a result-changing PR lacks an approved rule, example, and passing commit evidence."""
    results, errs = _head_results(repo, head, checks)
    if errs:
        return errs
    return result_proof_reasons(p["body"], results, set(files))


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@ ?(.*)$")
_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\(")
_TEST_REF_RE = re.compile(r"(tests/[A-Za-z0-9_./-]+\.py(?:::[A-Za-z0-9_]+)*|\btest_\w+\b)")
_REASON_SEP_RE = re.compile(r"\s+[—–-]{1,2}\s+|(?<!:):(?!:)\s*|\s+\(")


def _is_test_py(path):
    return bool(path) and path.startswith("tests/") and path.endswith(".py")


def _is_approx_call(node):
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Name) and node.func.id == "approx")
        or (isinstance(node.func, ast.Attribute) and node.func.attr == "approx")
    )


def _parametrize_spec(dec):
    if not isinstance(dec, ast.Call):
        return None
    is_param = (
        (isinstance(dec.func, ast.Name) and dec.func.id == "parametrize")
        or (isinstance(dec.func, ast.Attribute) and dec.func.attr == "parametrize")
    )
    if not is_param:
        return None
    argnames = dec.args[0] if dec.args else next((kw.value for kw in dec.keywords if kw.arg == "argnames"), None)
    argvalues = dec.args[1] if len(dec.args) > 1 else next((kw.value for kw in dec.keywords if kw.arg == "argvalues"), None)
    ids_kw = next((kw.value for kw in dec.keywords if kw.arg == "ids"), None)
    names_key = ast.dump(argnames, include_attributes=False) if argnames is not None else ""
    if isinstance(argvalues, (ast.List, ast.Tuple)):
        cases = [ast.dump(e, include_attributes=False) for e in argvalues.elts]
        if isinstance(ids_kw, (ast.List, ast.Tuple)) and len(ids_kw.elts) == len(cases):
            items = Counter(zip(cases, (ast.dump(i, include_attributes=False) for i in ids_kw.elts)))
            return (names_key, "seq", items, None)
        ids_dump = ast.dump(ids_kw, include_attributes=False) if ids_kw is not None else None
        return (names_key, "seq", Counter(cases), ids_dump)
    val_dump = ast.dump(argvalues, include_attributes=False) if argvalues is not None else ""
    ids_dump = ast.dump(ids_kw, include_attributes=False) if ids_kw is not None else None
    return (names_key, "expr", val_dump, ids_dump)


def _extract_pytestmarks(expr):
    if isinstance(expr, (ast.List, ast.Tuple)):
        return [spec for elt in expr.elts if (spec := _parametrize_spec(elt)) is not None]
    spec = _parametrize_spec(expr)
    return [spec] if spec is not None else []


def _collect_approx_in_expr(expr, ctx, approxes):
    if expr is None:
        return
    for sub in ast.walk(expr):
        if _is_approx_call(sub):
            approxes[(ctx, ast.dump(sub, include_attributes=False))] += 1


def _collect_stmt_checks(stmts, ctx, asserts, approxes):
    """Collect Assert and approx() calls with enclosing control-flow context."""
    for stmt in stmts:
        if isinstance(stmt, ast.Assert):
            asserts[(ctx, ast.dump(stmt, include_attributes=False))] += 1
            _collect_approx_in_expr(stmt.test, ctx, approxes)
            _collect_approx_in_expr(stmt.msg, ctx, approxes)
        elif isinstance(stmt, ast.If):
            _collect_approx_in_expr(stmt.test, ctx, approxes)
            tag = ast.dump(stmt.test, include_attributes=False)
            _collect_stmt_checks(stmt.body, ctx + (("If", tag),), asserts, approxes)
            _collect_stmt_checks(stmt.orelse, ctx + (("IfElse", tag),), asserts, approxes)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            _collect_approx_in_expr(stmt.iter, ctx, approxes)
            tag = (ast.dump(stmt.target, include_attributes=False), ast.dump(stmt.iter, include_attributes=False))
            _collect_stmt_checks(stmt.body, ctx + (("For", tag),), asserts, approxes)
            _collect_stmt_checks(stmt.orelse, ctx + (("ForElse", tag),), asserts, approxes)
        elif isinstance(stmt, ast.While):
            _collect_approx_in_expr(stmt.test, ctx, approxes)
            tag = ast.dump(stmt.test, include_attributes=False)
            _collect_stmt_checks(stmt.body, ctx + (("While", tag),), asserts, approxes)
            _collect_stmt_checks(stmt.orelse, ctx + (("WhileElse", tag),), asserts, approxes)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            items_tag = tuple(ast.dump(i, include_attributes=False) for i in stmt.items)
            for item in stmt.items:
                _collect_approx_in_expr(item.context_expr, ctx, approxes)
            _collect_stmt_checks(stmt.body, ctx + (("With", items_tag),), asserts, approxes)
        elif isinstance(stmt, ast.Try) or (hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)):
            _collect_stmt_checks(stmt.body, ctx + (("Try",),), asserts, approxes)
            for h in stmt.handlers:
                htag = ast.dump(h.type, include_attributes=False) if h.type is not None else ""
                _collect_stmt_checks(h.body, ctx + (("Except", htag),), asserts, approxes)
            _collect_stmt_checks(stmt.orelse, ctx + (("TryElse",),), asserts, approxes)
            _collect_stmt_checks(stmt.finalbody, ctx + (("Finally",),), asserts, approxes)
        elif hasattr(ast, "Match") and isinstance(stmt, ast.Match):
            _collect_approx_in_expr(stmt.subject, ctx, approxes)
            subj = ast.dump(stmt.subject, include_attributes=False)
            for case in stmt.cases:
                _collect_approx_in_expr(case.guard, ctx, approxes)
                pat = ast.dump(case.pattern, include_attributes=False)
                guard = ast.dump(case.guard, include_attributes=False) if case.guard is not None else ""
                _collect_stmt_checks(case.body, ctx + (("Match", subj, pat, guard),), asserts, approxes)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_stmt_checks(stmt.body, ctx + (("NestedDef", stmt.name),), asserts, approxes)
        elif isinstance(stmt, ast.ClassDef):
            _collect_stmt_checks(stmt.body, ctx + (("NestedClass", stmt.name),), asserts, approxes)
        else:
            _collect_approx_in_expr(stmt, ctx, approxes)


def _collect_test_units(source):
    """Return (units map {(scope, func_name): (asserts, approx, params)}, module pytestmark params, class params)."""
    tree = ast.parse(source)
    units, mod_params, cls_params = {}, [], {}

    def collect_func(node):
        asserts, approxes = Counter(), Counter()
        _collect_stmt_checks(node.body, (), asserts, approxes)
        params = [spec for dec in getattr(node, "decorator_list", ()) if (spec := _parametrize_spec(dec)) is not None]
        return asserts, approxes, params

    def collect_class(cls_node, prefix=""):
        scope = f"{prefix}::{cls_node.name}" if prefix else cls_node.name
        cparams = [spec for dec in getattr(cls_node, "decorator_list", ()) if (spec := _parametrize_spec(dec)) is not None]
        for item in cls_node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                units[(scope, item.name)] = collect_func(item)
            elif isinstance(item, ast.ClassDef):
                collect_class(item, scope)
            elif isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in item.targets):
                cparams.extend(_extract_pytestmarks(item.value))
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.target.id == "pytestmark" and item.value:
                cparams.extend(_extract_pytestmarks(item.value))
        if cparams:
            cls_params[scope] = cparams

    mod_asserts, mod_approx = Counter(), Counter()
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            units[("", stmt.name)] = collect_func(stmt)
        elif isinstance(stmt, ast.ClassDef):
            collect_class(stmt)
        else:
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets):
                mod_params.extend(_extract_pytestmarks(stmt.value))
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark" and stmt.value:
                mod_params.extend(_extract_pytestmarks(stmt.value))
            _collect_stmt_checks([stmt], (), mod_asserts, mod_approx)
    units[("", "")] = (mod_asserts, mod_approx, [])
    return units, mod_params, cls_params


def _parametrize_changed(old_params, new_params):
    if not old_params:
        return False
    used = set()
    for names_key, kind, old_val, old_ids in old_params:
        matched = False
        for idx, (n_names, n_kind, new_val, new_ids) in enumerate(new_params):
            if idx in used or n_names != names_key or n_kind != kind or new_ids != old_ids:
                continue
            if kind == "seq":
                if not (old_val - new_val):
                    used.add(idx)
                    matched = True
                    break
            elif old_val == new_val:
                used.add(idx)
                matched = True
                break
        if not matched:
            return True
    return False


def _node_id(filename, scope, func_name):
    if not func_name:
        return filename
    if scope:
        return f"{filename}::{scope}::{func_name}"
    return f"{filename}::{func_name}"


def _ast_changed_assertions(filename, old_source, new_source):
    try:
        old_units, old_mod_params, old_cls_params = _collect_test_units(old_source)
        new_units, new_mod_params, new_cls_params = _collect_test_units(new_source)
    except SyntaxError:
        return [filename]
    flagged = set()
    for (scope, func_name), (old_asserts, old_approx, old_params) in old_units.items():
        new_asserts, new_approx, new_params = new_units.get((scope, func_name), (Counter(), Counter(), []))
        if (old_asserts - new_asserts) or (old_approx - new_approx) or _parametrize_changed(old_params, new_params):
            flagged.add(_node_id(filename, scope, func_name))
    for cls_scope, old_cparams in old_cls_params.items():
        if _parametrize_changed(old_cparams, new_cls_params.get(cls_scope, [])):
            method_ids = [_node_id(filename, scope, fn) for scope, fn in old_units
                          if (scope == cls_scope or scope.startswith(cls_scope + "::")) and fn.startswith("test_")]
            flagged.update(method_ids or [f"{filename}::{cls_scope}"])
    if _parametrize_changed(old_mod_params, new_mod_params):
        test_ids = [_node_id(filename, scope, fn) for scope, fn in old_units if fn.startswith("test_")]
        flagged.update(test_ids or [filename])
    return sorted(flagged)


def _scan_brackets(line):
    """Return (net bracket delta, ends with line-continuation backslash), ignoring quotes and comments."""
    depth, quote, esc = 0, None, False
    for ch in line:
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "#":
            break
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
    return depth, line.rstrip().endswith("\\") and not quote


def _next_test_def(hunk_lines, start_idx):
    for raw in hunk_lines[start_idx + 1:]:
        if not raw or raw[0] not in (" ", "+", "-"):
            continue
        m = _DEF_RE.match(raw[1:])
        if m:
            return m.group(1) if m.group(1).startswith("test_") else None
    return None


def _block_added_lines(hunk_lines):
    """Map each '-' line index in `hunk_lines` to the set of stripped '+' lines in its contiguous edit block."""
    added_by_idx, idx = {}, 0
    while idx < len(hunk_lines):
        if hunk_lines[idx].startswith(("-", "+")):
            start = idx
            added = set()
            while idx < len(hunk_lines) and hunk_lines[idx].startswith(("-", "+")):
                if hunk_lines[idx].startswith("+"):
                    added.add(hunk_lines[idx][1:].strip())
                idx += 1
            for k in range(start, idx):
                if hunk_lines[k].startswith("-"):
                    added_by_idx[k] = added
        else:
            idx += 1
    return added_by_idx


def _patch_changed_assertions(filename, patch):
    flagged = set()
    lines = patch.splitlines()
    hunk_starts = [i for i, ln in enumerate(lines) if _HUNK_RE.match(ln)]
    for pos, start in enumerate(hunk_starts):
        end = hunk_starts[pos + 1] if pos + 1 < len(hunk_starts) else len(lines)
        header = _HUNK_RE.match(lines[start]).group(1)
        hm = _DEF_RE.search(header)
        current_func = hm.group(1) if hm else None
        hunk_lines = lines[start + 1:end]
        added_map = _block_added_lines(hunk_lines)
        in_assert, assert_depth, assert_cont = False, 0, False
        in_param, param_depth = False, 0
        in_approx, approx_depth = False, 0
        for idx, raw in enumerate(hunk_lines):
            if not raw or raw[0] not in (" ", "-"):
                continue
            stripped = raw[1:].strip()
            if raw[0] == "-" and stripped and not stripped.startswith("#"):
                is_assert = bool(re.match(r"^assert\b", stripped)) or in_assert
                is_approx = bool(re.search(r"\bapprox\s*\(", stripped)) or in_approx
                is_param = bool(re.search(r"\bparametrize\b", stripped)) or in_param
                if (is_param and not is_assert and not is_approx
                        and not re.search(r"\bparametrize\b", stripped)
                        and not stripped.endswith(",")
                        and (stripped + ",") in added_map.get(idx, ())):
                    is_param = False
                if is_assert or is_approx or is_param:
                    target = _next_test_def(hunk_lines, idx) if (is_param and not is_assert) else None
                    target = target or current_func
                    flagged.add(f"{filename}::{target}" if target else filename)
            if dm := _DEF_RE.match(raw[1:]):
                current_func = dm.group(1)
                in_assert = in_param = in_approx = False
                assert_depth = param_depth = approx_depth = 0
                assert_cont = False
                continue
            if not stripped or stripped.startswith("#"):
                continue
            d, cont = _scan_brackets(stripped)
            if not in_assert and re.match(r"^assert\b", stripped):
                if d > 0 or cont:
                    in_assert, assert_depth, assert_cont = True, max(d, 0), cont
            elif in_assert:
                assert_depth += d
                assert_cont = cont
                if assert_depth <= 0 and not assert_cont:
                    in_assert, assert_depth = False, 0
            if not in_param and re.search(r"\bparametrize\s*\(", stripped):
                if d > 0:
                    in_param, param_depth = True, d
            elif in_param:
                param_depth += d
                if param_depth <= 0:
                    in_param, param_depth = False, 0
            if not in_approx and re.search(r"\bapprox\s*\(", stripped):
                if d > 0:
                    in_approx, approx_depth = True, d
            elif in_approx:
                approx_depth += d
                if approx_depth <= 0:
                    in_approx, approx_depth = False, 0
    return sorted(flagged)


def _uninspectable_test_files(file_entries):
    """Test files whose changes could not be retrieved or parsed for assertion checking."""
    uninspectable = set()
    for entry in file_entries:
        filename = entry.get("filename") or ""
        prev = entry.get("previous_filename") or ""
        if not (_is_test_py(filename) or _is_test_py(prev)) or entry.get("status") == "added":
            continue
        if entry.get("_source_error"):
            uninspectable.add(filename or prev)
        elif "old_source" not in entry and "new_source" not in entry and not entry.get("patch"):
            if entry.get("status") == "removed" or entry.get("deletions", 1) > 0:
                uninspectable.add(filename or prev)
    return sorted(uninspectable)


def changed_test_assertions(file_entries):
    """Tests in `tests/*.py` whose diff removes or edits an existing assert, approx tolerance, or parametrize case."""
    flagged = set()
    for entry in file_entries:
        filename = entry.get("filename") or ""
        prev = entry.get("previous_filename") or ""
        if _is_test_py(prev) and not _is_test_py(filename):
            if "old_source" in entry:
                flagged.update(_ast_changed_assertions(prev, entry["old_source"], ""))
            else:
                flagged.add(prev)
        if not _is_test_py(filename) or entry.get("status") == "added":
            continue
        if entry.get("_source_error"):
            continue
        if "old_source" in entry and "new_source" in entry:
            flagged.update(_ast_changed_assertions(filename, entry["old_source"], entry["new_source"]))
            continue
        patch = entry.get("patch")
        if not patch:
            continue
        flagged.update(_patch_changed_assertions(filename, patch))
    return sorted(flagged)


def declared_test_changes(pr_body):
    """Test references explicitly declared with a reason under `Tests changed:` in the visible PR body."""
    lines = visible(pr_body).splitlines()
    items, in_list = [], False
    for line in lines:
        m = re.match(r"^\s*(?:[-*]\s*)?\*{0,2}Tests changed\*{0,2}\s*:\s*\*{0,2}\s*(.*)$", line, re.I)
        if m:
            tail = m.group(1).strip()
            if tail:
                items.extend(part.strip() for part in tail.split(";") if part.strip())
                in_list = False
            else:
                in_list = True
            continue
        if in_list:
            bm = re.match(r"^\s*[-*]\s+(.+)$", line)
            if bm:
                items.append(bm.group(1).strip())
            else:
                in_list = False
    declared = set()
    for item in items:
        sep = _REASON_SEP_RE.search(item)
        if not sep:
            continue
        targets_part, reason_part = item[:sep.start()], item[sep.end():]
        refs = _TEST_REF_RE.findall(targets_part)
        if not refs:
            continue
        target_leftover = _TEST_REF_RE.sub("", targets_part)
        target_leftover = re.sub(r"\band\b", "", target_leftover, flags=re.I)
        if re.search(r"[A-Za-z0-9_]", re.sub(r"[`*_,\s]+", "", target_leftover)):
            continue
        reason_words = re.sub(r"[`*_:\-—–,;().\s]+", "", reason_part)
        if re.search(r"[A-Za-z0-9]{2,}", reason_words):
            declared.update(refs)
    return declared


def undeclared_test_assertion_reasons(file_entries, pr_body):
    """Reasons existing test assertion changes lack a `Tests changed:` entry with a reason."""
    reasons = []
    uninspectable = _uninspectable_test_files(file_entries)
    if uninspectable:
        reasons.append("could not inspect test changes for: " + ", ".join(uninspectable))
    changed = changed_test_assertions(file_entries)
    if not changed:
        return reasons
    declared = declared_test_changes(pr_body)
    bare_counts = Counter(item.rsplit("::", 1)[1] for item in changed if "::" in item)
    undeclared = []
    for item in changed:
        if item in declared:
            continue
        if "::" in item:
            filename = item.split("::", 1)[0]
            bare = item.rsplit("::", 1)[1]
            if bare_counts[bare] == 1 and (bare in declared or f"{filename}::{bare}" in declared):
                continue
        undeclared.append(item)
    if undeclared:
        reasons.append("existing test assertions changed or removed without a `Tests changed:` reason: " + ", ".join(undeclared))
    return reasons


def sync_status_comment(repo, pr, head, comments, state, reasons):
    """Maintain one sticky `<!-- merge-gate-status -->` comment when actionable failures exist, pend, or clear."""
    existing = next(
        (c for c in reversed(comments)
         if (c.get("user") or {}).get("login") == "github-actions[bot]" and GATE_STATUS_MARKER in (c.get("body") or "")),
        None,
    )
    if state == "failure":
        bullets = "\n".join(f"- {r}" for r in reasons)
        body = f"{GATE_STATUS_MARKER}\nMerge gate failed for `{head[:7]}`:\n{bullets}"
    elif state == "pending" and existing:
        bullets = "\n".join(f"- {r}" for r in reasons)
        body = f"{GATE_STATUS_MARKER}\nMerge gate pending for `{head[:7]}`:\n{bullets}"
    elif state == "success" and existing:
        body = f"{GATE_STATUS_MARKER}\nMerge gate passed for `{head[:7]}`."
    else:
        return
    if existing and existing.get("id"):
        gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{existing['id']}", "--input", "-", data=json.dumps({"body": body}))
    elif state == "failure":
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))


def _fetch_file_at_ref(repo, path, ref):
    """Decode text file at `ref`, or None when unmocked in unit tests."""
    doc = gh("api", f"repos/{repo}/contents/{path}?ref={ref}")
    if not isinstance(doc, dict) or "content" not in doc:
        return None
    return base64.b64decode(doc["content"]).decode("utf-8")


def _merge_base_sha(repo, base_sha, head_sha):
    """Merge-base commit between `base_sha` and `head_sha`, falling back to `base_sha` when unmocked."""
    comp = gh("api", f"repos/{repo}/compare/{base_sha}...{head_sha}")
    if isinstance(comp, dict):
        mb = (comp.get("merge_base_commit") or {}).get("sha")
        if mb:
            return mb
    return base_sha


def _enrich_test_sources(repo, p, file_entries):
    """Attach full old/new source for modified/removed `tests/*.py` files so AST inspection sees full context."""
    base_sha = (p.get("base") or {}).get("sha")
    head_sha = (p.get("head") or {}).get("sha")
    if not base_sha or not head_sha:
        return file_entries
    test_entries = [e for e in file_entries
                    if (_is_test_py(e.get("filename") or "") or _is_test_py(e.get("previous_filename") or ""))
                    and e.get("status") != "added"]
    if not test_entries:
        return file_entries
    try:
        old_ref = _merge_base_sha(repo, base_sha, head_sha)
    except subprocess.CalledProcessError:
        old_ref = None
    out = []
    for entry in file_entries:
        filename = entry.get("filename") or ""
        prev = entry.get("previous_filename") or ""
        if (not _is_test_py(filename) and not _is_test_py(prev)) or entry.get("status") == "added":
            out.append(entry)
            continue
        enriched = dict(entry)
        if old_ref is None:
            enriched["_source_error"] = True
            out.append(enriched)
            continue
        try:
            old_src = _fetch_file_at_ref(repo, prev or filename, old_ref)
            new_src = "" if (entry.get("status") == "removed" or not _is_test_py(filename)) else _fetch_file_at_ref(repo, filename, head_sha)
        except (subprocess.CalledProcessError, UnicodeDecodeError, ValueError):
            enriched["_source_error"] = True
            out.append(enriched)
            continue
        if old_src is not None and new_src is not None:
            enriched["old_source"] = old_src
            enriched["new_source"] = new_src
        out.append(enriched)
    return out


def _head_checks(repo, head):
    """-> (CI runs from `.github/workflows/check.yml` for `head`, API error reasons)."""
    try:
        runs_pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs?head_sha={head}")
    except subprocess.CalledProcessError:
        return [], ["GitHub Actions CI status could not be read"]
    if runs_pages is not None:
        workflow_runs = [r for page in runs_pages for r in page.get("workflow_runs", [])]
        check_runs = [r for r in workflow_runs if _is_check_workflow(r)]
        if not check_runs:
            return [], []
        jobs, fallback_to_suites = [], False
        for r in check_runs:
            try:
                job_pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs/{r['id']}/jobs")
            except subprocess.CalledProcessError:
                fallback_to_suites = True
                break
            if job_pages is None:
                fallback_to_suites = True
                break
            run_jobs = [j for page in job_pages for j in page.get("jobs", [])]
            if run_jobs:
                jobs.extend(run_jobs)
            elif r.get("status") != "completed":
                jobs.append({"name": "test", "status": r.get("status"), "conclusion": r.get("conclusion")})
        if not fallback_to_suites:
            return jobs, []
        try:
            raw = [r for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/check-runs")
                   for r in page["check_runs"]]
        except subprocess.CalledProcessError:
            return [], ["GitHub Actions CI status could not be read"]
        return ci_checks(raw, workflow_runs), []
    try:
        raw = [r for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/check-runs")
               for r in page["check_runs"]]
    except subprocess.CalledProcessError:
        return [], ["GitHub Actions CI status could not be read"]
    return ci_checks(raw), []


def main(repo, pr):
    p = gh("api", f"repos/{repo}/pulls/{pr}")
    for _ in range(6):  # GitHub computes mergeability lazily after main or the PR moves
        if p["mergeable"] is not None:
            break
        time.sleep(5)
        p = gh("api", f"repos/{repo}/pulls/{pr}")
    if p["state"] != "open" or p["draft"]:
        return
    head = p["head"]["sha"]
    # Both the push run and the pull_request run (which tests the merge commit) report on the head SHA.
    checks, ci_errors = _head_checks(repo, head)
    comments = [c for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments") for c in page]
    codex = verdict(head, latest_state(comments))
    file_entries = _enrich_test_sources(
        repo, p, [f for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr}/files") for f in page]
    )
    files = [x for f in file_entries for x in (f["filename"], f.get("previous_filename")) if x]
    flags = risk_flags(files)
    proof_reasons = result_proof(repo, p, head, files, checks) if "changes results" in flags else []
    reasons = gate(checks, codex, p["mergeable"], flags, answer_kind(p["body"]),
                   evidence(repo, p, head, files, checks), proof_reasons, ci_errors=ci_errors,
                   checks_verified=True, test_changes=undeclared_test_assertion_reasons(file_entries, p["body"]),
                   answer_problems=top_answer_reasons(p["body"]),
                   guardrail_problems=guardrail_reasons(files, [l["name"] for l in p["labels"]]))
    state, desc = gate_status(checks, codex, p["mergeable"], reasons)
    gh("api", f"repos/{repo}/statuses/{head}", "-f", f"state={codex[0]}",
       "-f", "context=codex-review", "-f", f"description={codex[1][:140]}")
    gh("api", f"repos/{repo}/statuses/{head}", "-f", f"state={state}",
       "-f", "context=merge-gate", "-f", f"description={desc}")
    sync_status_comment(repo, pr, head, comments, state, reasons)
    labelled = any(l["name"] == "merge-ready" for l in p["labels"])
    if not reasons and not labelled:
        gh("api", f"repos/{repo}/issues/{pr}/labels", "-f", "labels[]=merge-ready")
    if reasons and labelled:
        gh("api", "-X", "DELETE", f"repos/{repo}/issues/{pr}/labels/merge-ready")
    ping = PING.format(sha=head)
    if not reasons and not any(ping in c["body"] and c["user"]["login"] == "github-actions[bot]" for c in comments):
        mine = info(repo, pr)
        if gh("api", f"repos/{repo}/pulls/{pr}")["head"]["sha"] != head:
            return  # pushed while we looked: the next gate run judges the new head
        others = [info(repo, o["number"]) for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/issues?labels=merge-ready&state=open")
                  for o in page if o["number"] != pr and "pull_request" in o
                  and gh("api", f"repos/{repo}/pulls/{o['number']}")["mergeable"] is True]  # not a stale label
        body = ping_body(head, pr, mine["line"], top_answer(mine["body"]) or "(the PR has no answer to \"What do you need from me?\")", merge_order([mine, *others]))
        gh("api", f"repos/{repo}/issues/{pr}/comments", "--input", "-", data=json.dumps({"body": body}))
    print(f"#{pr} {head[:7]} ready={not reasons} {reasons}")


if __name__ == "__main__":
    main(os.environ["REPO"], int(sys.argv[1]))
