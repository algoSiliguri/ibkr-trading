# Agent instructions

Read `PRODUCT.md` first. It holds settled product decisions. Don't reopen them without new evidence.

## 4-Layer Architecture

1. **Execution (`Archon` + manual queue):** `.archon/workflows/build-ticket.yaml` runs agent tickets in isolated worktrees with bounded test loops (`max_iterations: 4`), owner attention waits, pre-push local Codex review, and deterministic PR creation (`.archon/scripts/make_pr_body.py`). Long IBKR data fetches run via `scripts/run_job.py` against `scripts/run_allowlist.json` (`archon workflow attention --json` and `python3 scripts/run_job.py status --json` provide live status). The owner launches runs explicitly (manual queue).
2. **Verification (Independent Gate + Invariants + Pinned Skills):** `scripts/merge_gate.py` runs from `main`, verifies CI JUnit artifacts (`scripts/evidence_gate.py`), enforces Codex head-commit currency (`scripts/review_currency.py`), and checks `Result change & proof`. Locked invariants live in `tests/invariants/` (`ADR 0003`), broker AST safety in `tests/test_safety.py`, no-skips in `tests/test_no_silent_skips.py`, and pinned upstream skills in `skills-lock.json` (`npx --yes skills install --frozen-lockfile -a claude-code` restores `.agents/skills/` and `.claude/skills/` cleanly when needed; never commit vendored skills).
3. **Improvement (Weekly Retro + Automated Skill Checks):** `.archon/workflows/update-skills.yaml` checks upstream skill revisions weekly on a dedicated branch, validates `uv run pytest` and `archon validate workflows`, runs read-only provider probes (`claude` and `codex`), reviews locally, and opens a `verification-change` PR only when revisions change. Weekly `retro` passes produce 0–2 concrete improvements.
4. **Product (`ibkr-trading`):** Strategy rules and readiness verdicts (`PRODUCT.md`), free data store (`barstore/`, `membership/`, `earnings/`, `pool/`), research engine (`research/`), and reports (`docs/reports/`).

## Where project state lives

GitHub is the only source of truth for project state. Don't create status, summary, or handoff files.

```bash
gh issue list --state open        # backlog; labels show blocked / needs-owner / stuck
gh pr list                        # work in progress
git log --oneline -15             # what has landed
```

Continue from issue and PR comments. A session that changed something (a push, a PR, a label) ends with one short comment on its issue: what changed, what was observed, and what is next. A review-only run, such as `codex review`, posts nothing to GitHub.

## Ticket types

Every issue is one of four types; `scripts/door_check.py` checks each opened or edited issue (`.github/workflows/door-check.yml`).

- **Agent ticket:** an agent finishes it alone in one run. Numbered criteria `AC1:`, `AC2:`… (at least one), each met by a test or file in the PR.
- **Run ticket:** a long job against live IBKR data via `scripts/run_job.py`, no code changes. Same numbered criteria, a `Run target: <name>` line naming an entry in `scripts/run_allowlist.json`, and the `needs-gateway` label. Code a run needs is a separate agent ticket that blocks it.
- **Spec:** the plan and its tickets; needs neither criteria nor a decision block. Title starts `Spec:`.
- **Decision:** `Decision:` / `Options:` / `Recommendation:` lines, for the owner.

`Blocked by:` lines in the body must match native blocking links both ways. `needs-gateway` appears only on run tickets.

## Safety (non-negotiable)

- Broker access is read-only. Connect to IBKR with `readonly=True`, on the paper account.
- Never write or call order APIs (`placeOrder`, `cancelOrder`, `reqGlobalCancel`, bracket or what-if orders). `tests/test_safety.py` enforces this.
- Never fund the account, buy data subscriptions, or change IBKR account settings or permissions.
- Never handle the owner's IBKR credentials. The owner logs in to IB Gateway.
- Data correctness: keep timestamps timezone-aware (`America/New_York` for sessions). Never fill, interpolate, or drop bars without reporting it.

## Workflow & Agent loop

- Work from an issue on branch `<issue>-<slug>` from `main`, test-first against its acceptance criteria, and open a PR with `Closes #<issue>`.
- Verify locally with `PYTHONDONTWRITEBYTECODE=1 uv run pytest` (zero failures, zero skips).
- If a change changes guardrails or results, review the whole diff once with `codex review --base main` before the first push and fix what it finds.
- Agents never merge and never push to `main`. The owner merges once `merge-gate` labels the PR `merge-ready`.
- For a manually launched PR, the agent that started it owns review follow-through under the 2-round retry limit (fixing P0, P1, and small P2 findings directly, opening follow-up issues with `ready-for-agent`—and `verification-change` when touching checks—for large P2s, replying with the link and resolving the thread, and escalating only for product/safety decisions or exhausted retries).
- After every push, comment `@codex review` on the PR.
- Changes to checks, workflows, review rules, skills, or the Safety section go in their own PR labelled `verification-change`, never mixed with product code.
- If an existing PR conflicts with `main`, merge `origin/main` into it (never rebase or force-push).

### PR top answer & whole-outcome demos

Every PR opens with `## What do you need from me?`, answered in plain words (no file names, flags, or test names, at most 3 lines) with one of:
- **Nothing, merge.** (one sentence on what it's for, plus any gap that matters)
- **A decision.** (one question, 2–3 options, a recommendation)
- **Look at this.** (what to look at and what "good" looks like; required for a spec's whole-outcome demo and any PR touching guardrails, results, or verdict reports)

## Escalate to the owner

Do setup, installs, configuration, and diagnostics yourself. Escalate product decisions, spending, consequential architecture changes, safety boundaries, permissions, and unresolved ambiguity (`needs-owner`, assigned to `algoSiliguri`, with `Decision:` / `Options:` / `Recommendation:` / `Blocked until answered:` lines, or via Archon's `owner-decision` attention wait).

## Code Review Rules

- **Safety (P0):** Flag any order API, any IBKR connection without `readonly=True`, or any change that could reach a live account. Flag timezone-naive timestamps and bars filled, interpolated, deduplicated, or dropped without reporting. Flag any change to `tests/invariants/` that weakens, narrows, or removes a property.
- **Severity:** P0 and P1 block a merge (safety, wrong results, data loss, or unmet acceptance criteria); everything else is P2. Don't re-raise a finding whose thread was resolved with a follow-up issue link.
- **Top answer (P1):** Flag a `What do you need from me?` answer that hides an owner decision or uses file names, flags, or test names.
- **Evidence:** Flag an acceptance criterion with no test that would fail without the change, or tests whose expected values mirror the implementation. Document-only PRs are judged by their text.
