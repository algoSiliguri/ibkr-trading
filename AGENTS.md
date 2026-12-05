# Agent instructions

Read `PRODUCT.md` first. It holds settled product decisions. Don't reopen them without new evidence.

## Where project state lives

GitHub is the only source of truth for project state. Don't create status, summary or handoff files.

```bash
gh issue list --state open        # backlog; labels show blocked / needs-owner
gh pr list                        # work in progress
git log --oneline -15             # what has landed
```

Continue from the issue and PR comments. At the end of a session, leave a short comment on the issue saying what changed, what was observed and what is next.

## Safety (non-negotiable)

- Broker access is read-only. Connect to IBKR with `readonly=True`, on the paper account.
- Never write or call order APIs (`placeOrder`, `cancelOrder`, `reqGlobalCancel`, bracket or what-if orders). `tests/test_safety.py` enforces this.
- Never fund the account, buy data subscriptions, or change IBKR account settings or permissions.
- Never handle the owner's IBKR credentials. The owner logs in to IB Gateway.
- Data correctness: keep timestamps timezone-aware (America/New_York for sessions). Never fill, interpolate or drop bars without reporting it.

## Workflow

- Work from an issue. Use branch `<issue>-<slug>` and open a PR with `Closes #<issue>`.
- The PR shows evidence for each acceptance criterion: test names, command output, observed data.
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

1. **Pick.** If you already have an open PR, finish it first: fix red CI, answer every unresolved review thread, push. Otherwise take the oldest open issue labelled `ready-for-agent` with no open blockers, no `needs-owner` label and no open PR. One ticket at a time. If none, stop.
2. **Build.** Branch `<issue>-<slug>` from `main`. Work test-first (`tdd` skill) against the ticket's acceptance criteria. Run `uv run pytest`. A ticket that needs live IBKR data and finds IB Gateway down on 4002: comment on the issue, add `needs-owner` ("Gateway login needed"), stop.
3. **Hand off.** Open the PR with `Closes #<issue>` and fill every template section; the owner reads "What changed", "Not verified" and "Decision you're accepting" on the merge card. After every push, comment `@codex review` on the PR (Codex ignores requests from bots and doesn't review this owner's pushes on its own). The verdict is Codex's; you only ask. After resolving review threads, refresh the gate: `gh workflow run merge-gate.yml -f pr=<n>`.
4. **Done** when the merge gate labels the PR `merge-ready` and pings the owner. The gate does this only when CI and Codex are green on the head commit, no review thread is open and no blocking issue is open. Don't request reviews or write your own status summary. The owner merges.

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

### Evidence
- Flag an acceptance criterion with no test that would fail without the change, and tests whose expected values are computed the same way as the code.
