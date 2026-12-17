# Agent instructions

Read `PRODUCT.md` first. It holds settled product decisions. Don't reopen them without new evidence.

Read the strategy file your ticket names; keep strategy terms there (and shared terms in `PRODUCT.md`), not in a separate root glossary. See `README.md` for the 4-layer architecture overview.

Restore pinned upstream skills from `skills-lock.json` via `npx --yes skills install --frozen-lockfile -a claude-code` (populates `.agents/skills/` and `.claude/skills/`); never commit vendored skills.

## Working model

- Discovery (questions, open prompts): challenge assumptions and consider stopping. A positive result alone doesn't justify more work.
- Execution (tickets): follow settled decisions and finish authorised work.
- Evaluation (reviews, retros, summaries): check claims against the original files; recheck counts and denominators. Agent summaries and traces are secondary evidence.
Background: #196 (comment 7798062842).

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
- Verify locally with `CI=1 PYTHONDONTWRITEBYTECODE=1 uv run pytest` (zero failures, zero skips; `CI=1` makes a skip fail the run).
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

Fill every section of `.github/pull_request_template.md`. Besides the top answer, the merge gate checks the body for one `ACn | met | evidence` row per criterion of the closing issue, citing passing tests or changed docs and reports, and for a `Tests changed:` line giving a reason for every existing test assertion the PR changes or removes.

## Escalate to the owner

Do setup, installs, configuration, and diagnostics yourself. Escalate product decisions, spending, consequential architecture changes, safety boundaries, permissions, and unresolved ambiguity (`needs-owner`, assigned to `algoSiliguri`, with `Decision:` / `Options:` / `Recommendation:` / `Blocked until answered:` lines, or via Archon's `owner-decision` attention wait).

## Code Review Rules

- **Safety (P0):** Flag any order API, any IBKR connection without `readonly=True`, or any change that could reach a live account. Flag timezone-naive timestamps and bars filled, interpolated, deduplicated, or dropped without reporting. Flag any change to `tests/invariants/` that weakens, narrows, or removes a property.
- **Severity:** P0 and P1 block a merge (safety, wrong results, data loss, or unmet acceptance criteria); everything else is P2. Don't re-raise a finding whose thread was resolved with a follow-up issue link.
- **Top answer (P1):** Flag a `What do you need from me?` answer that hides an owner decision or uses file names, flags, or test names.
- **Evidence:** Flag an acceptance criterion with no test that would fail without the change, or tests whose expected values mirror the implementation. Document-only PRs are judged by their text.
