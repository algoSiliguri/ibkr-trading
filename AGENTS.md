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

Escalate product decisions, spending, consequential architecture changes, safety boundaries, permissions and unresolved ambiguity. Use the `needs-owner` label and a one-line question. Decide everything else yourself.

## When a correction repeats

Fix it in code first: structure, types, a test or a check. Add a line here only when nothing executable can enforce it.
