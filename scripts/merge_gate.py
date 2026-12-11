"""Merge gate: a PR is ready when CI passed, Codex reviewed its head commit with nothing unresolved, and it doesn't
conflict with main.

Runs from the default branch (so a PR can't change its judge) when CI finishes or Codex comments. It sets the
`codex-review` commit status, adds or removes the `merge-ready` label, and pings the owner once per head commit.
The ping is the PR's own top answer plus the spec it is part of; the gate adds no card of its own.
"""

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
         workflow_runs=None, ci_errors=(), checks_verified=False, answer_problems=()):
    """Pure decision: (check runs on the head commit, Codex verdict, GitHub's mergeable, the PR's risk flags,
    top answer kind, AC evidence reasons, result proof reasons, top answer token problems) -> reasons it is not ready."""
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
    return list(dict.fromkeys(reasons + list(evidence) + extra + list(answer_problems)))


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
        tok = raw.strip(".,;:\"'*")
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


GUARDRAILS = [".github/*", ".archon/*", "skills-lock.json",
              "scripts/merge_gate.py", "scripts/review_currency.py", "scripts/evidence_gate.py",
              "scripts/door_check.py", "scripts/run_allowlist.json", "scripts/run_executor.py",
              "scripts/run_job.py",
              "barstore/guards.py", "barstore/gateway_probe.py", "barstore/ib_source.py", "discovery/probe_ibkr.py",
              "tests/test_safety.py", "AGENTS.md", "PRODUCT.md", "docs/strategies/*", "docs/adr/*",
              # Verification harness (ADR 0003): invariants and step 1 integrity rules hold across every variant.
              "tests/invariants/*", "tests/conftest.py", "tests/test_no_silent_skips.py", "tests/test_variants.py",
              "tests/test_pool_verdict.py"]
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
    files = [x for page in gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr}/files") for f in page
             for x in (f["filename"], f.get("previous_filename")) if x]
    flags = risk_flags(files)
    proof_reasons = result_proof(repo, p, head, files, checks) if "changes results" in flags else []
    reasons = gate(checks, codex, p["mergeable"], flags, answer_kind(p["body"]),
                   evidence(repo, p, head, files, checks), proof_reasons, ci_errors=ci_errors,
                   checks_verified=True, answer_problems=top_answer_reasons(p["body"]))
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
