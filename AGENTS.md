# Agent instructions

Read `PRODUCT.md` first. It holds settled product decisions. Don't reopen them without new evidence.

## Where project state lives

GitHub is the only source of truth for project state. Don't create status, summary or handoff files.

```bash
gh issue list --state open        # backlog; labels show blocked / needs-owner / stuck
gh pr list                        # work in progress
git log --oneline -15             # what has landed
```

Continue from the issue and PR comments. A session that changed something (a push, a PR, a label) ends with one short comment on its issue: what changed, what was observed and what is next. A review-only run, such as `codex review`, posts nothing to GitHub; its findings go back to the agent that ran it.

## Ticket types

Every issue is one of four types; `scripts/door_check.py` checks each opened or edited issue (GitHub Action `door-check`).

- **Agent ticket:** an agent finishes it alone in one run. Numbered criteria `AC1:`, `AC2:`… (at least one), each met by a test or file in the PR.
- **Run ticket:** a long job against live IBKR data, no code changes. Same numbered criteria, a `Run target: <name>` line naming an entry in `scripts/run_allowlist.json`, and the `needs-gateway` label. Code a run needs is a separate agent ticket that blocks it: build and run are split.
- **Spec:** the plan and its tickets; needs neither criteria nor a decision block. Title starts `Spec:`.
- **Decision:** `Decision:` / `Options:` / `Recommendation:` lines, for the owner.

`Blocked by:` lines in the body must match the native blocking links, both ways. `needs-gateway` appears only on run tickets. A failing issue gets a comment listing the problems, `needs-triage`, and loses `ready-for-agent`; fix the metadata (labels, links, criterion numbers; never criterion text or scope) and the next check clears `needs-triage`. `needs-split` marks a ticket too big for one run, to split interactively: a split maps every original criterion to exactly one child. `stuck` marks exhausted retries.

## Safety (non-negotiable)

- Broker access is read-only. Connect to IBKR with `readonly=True`, on the paper account.
- Never write or call order APIs (`placeOrder`, `cancelOrder`, `reqGlobalCancel`, bracket or what-if orders). `tests/test_safety.py` enforces this.
- Never fund the account, buy data subscriptions, or change IBKR account settings or permissions.
- Never handle the owner's IBKR credentials. The owner logs in to IB Gateway.
- Data correctness: keep timestamps timezone-aware (America/New_York for sessions). Never fill, interpolate or drop bars without reporting it.

## Workflow

- Work from an issue. Use branch `<issue>-<slug>` and open a PR with `Closes #<issue>`.
- The PR shows evidence for each acceptance criterion: test names, command output, observed data.
- The last ticket of every spec includes a whole-outcome demo: one command, its real output, and what it means against the spec's goal. That PR answers "Look at this".
- Agents never merge and never push to `main`. The owner merges.
- Trivial changes don't need a separate review.

## Verify

```bash
uv run pytest
```

## Do it yourself

Do setup, installs, configuration and diagnostics yourself. Don't hand the owner instructions you could carry out. Involve the owner only at a genuine human boundary: logins, 2FA, macOS permission prompts, or confirming a brokerage safety setting. Ask for that one specific action, after you have done everything else.

## Escalate to the owner

Escalate product decisions, spending, consequential architecture changes, safety boundaries, permissions and unresolved ambiguity. Decide everything else yourself, including how to split work into tickets and which seams to test (skills that say "confirm with the user" mean: record it in the ticket and proceed).

A work item needs the owner when it would answer a question in `PRODUCT.md` "Open questions", change `PRODUCT.md`, spend money, or touch the Safety section, broker settings or permissions. Then open (or label) an issue `needs-owner`, assign `algoSiliguri`, and write:

```
Decision: <one line>
Options: <2–3, with the evidence for each>
Recommendation: <one, and why>
Blocked until answered: <issues>
```

## When a correction repeats

Fix it in code first: structure, types, a test or a check. Add a line here only when nothing executable can enforce it.

## Agent loop

Any tool runs the same loop. GitHub is the only hand-off; nothing is relayed through the owner.

1. **Pick.** If you already have an open PR, finish it first: fix red CI, merge `main` into it if it conflicts (never rebase or force-push), answer every unresolved review thread, push. A PR that conflicts with `main` is not `merge-ready`. After 2 fix rounds on one PR, or a fix run that left its head unchanged, stop: label it `stuck`. Otherwise take the open issue labelled `ready-for-agent` with no open blockers, no `needs-owner` label and no open PR that has the longest chain of open issues behind it (then the oldest); a `needs-gateway` issue only while IB Gateway listens on 4002. At most 2 tickets in flight (open agent PRs plus running builds), each in its own worktree. If none, stop. On the owner's Mac, `scripts/dispatch.py` applies these rules every 5 minutes (launchd; `scripts/install_dispatcher.sh`) and starts a run only when there is work.
2. **Build.** Branch `<issue>-<slug>` from `main`. Work test-first (`tdd` skill) against the ticket's acceptance criteria. Run `uv run pytest`. Before the first push of a PR that changes guardrails or results, review the whole diff once with `codex review --base main` and fix what it finds, so review findings arrive as one batch, not one per round. A ticket whose 2 dispatched build runs end without a PR (counted since it was last labelled `ready-for-agent`) gets `stuck`. A ticket that needs live IBKR data and finds IB Gateway down on 4002: comment on the issue ("Gateway login needed"), keep `ready-for-agent`, stop; the dispatcher holds `needs-gateway` tickets while the Gateway is down. A build that stops without a PR swaps `ready-for-agent` for `blocked` (native link set), or `needs-split`.
3. **Hand off.** Open the PR with `Closes #<issue>` and fill every template section. The PR opens with "What do you need from me?", answered in plain words (no file names, flags or test names, at most 3 lines) with exactly one of: **Nothing, merge.** (one sentence on what it's for, plus any gap that matters); **A decision.** (one question, 2–3 options, a recommendation, as in a `needs-owner` issue); or **Look at this.** (what to look at and what "good" looks like; required for a spec's whole-outcome demo and for any PR that touches guardrail files, where the merge gate refuses "Nothing, merge"). Everything else (what changed, the command and its output, what is not verified, evidence per criterion) goes in the folded section below, for agents, Codex and audits. The merge-ready ping repeats your answer, so write it for the owner. After every push, comment `@codex review` on the PR (Codex ignores requests from bots and doesn't review this owner's pushes on its own). For a manually launched PR, the agent that started it owns review follow-through under the 2-round retry limit (fixing P0, P1, and small P2 findings directly, opening follow-up issues for large P2s, and escalating only for product/safety decisions or exhausted retries). The verdict is Codex's; you only ask. Fix every P0 and P1. Fix a P2 only when the fix is small; otherwise open an issue for it, reply on the thread with the link, and resolve the thread. Don't let a PR loop on P2s. A follow-up issue opened for a P2 gets `ready-for-agent` (and `verification-change` when it touches checks), or the dispatcher flags it `needs-triage`.
4. **Done** when the merge gate labels the PR `merge-ready` and pings the owner. The gate does this only when CI passed and Codex reviewed the head commit with nothing unresolved. Don't request reviews or write your own status summary. The owner merges.

Changes to checks, workflows, review rules, skills or the Safety section go in their own PR labelled `verification-change`, never mixed with product code.

## Agent skills

### Issue tracker

GitHub Issues via `gh`. See `docs/agents/issue-tracker.md`. Installed `gh` is 2.91: use the `gh api` fallbacks for blocking links.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the root, created when first needed. See `docs/agents/domain.md`.

Skills live in `.agents/skills/` (pinned copy of mattpocock/skills, see `.agents/skills/SOURCE.md`); `.claude/skills` links to it. Use `to-spec` and `to-tickets` to turn an outcome into tickets, `tdd` to build, `grill-with-docs` only when an outcome is ambiguous, and `retro` for the weekly improvement pass.

## Code Review Rules

### Safety
- Flag any order API, any IBKR connection without `readonly=True`, or any change that could reach a live account. P0.
- Flag timezone-naive timestamps, and bars that are filled, interpolated, deduplicated or dropped without being reported. P0.
- Flag any change to `tests/invariants/` that weakens, narrows or removes a property. P0.

### Severity
- P0 and P1 block a merge: safety, wrong results, data loss, or an acceptance criterion not met. Everything else is P2.
- Don't raise again a finding whose thread was resolved with a link to a follow-up issue.

### Top answer
- Flag (P1) a "What do you need from me?" answer that hides a decision the owner should make, or uses file names, flags or test names.

### Evidence
- Flag an acceptance criterion with no test that would fail without the change, and tests whose expected values are computed the same way as the code.
- A change to documents only (PRODUCT.md, `docs/`, GLOSSARY.md) is judged by its text: flag missing, wrong or contradictory wording, not missing tests. Rules it adds are tested in the ticket that implements them.
