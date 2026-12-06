# ibkr-trading

A personal research tool for opening range breakout and retest signals on US equities, built read-only on Interactive Brokers. Product decisions are in `PRODUCT.md`; agent rules are in `AGENTS.md`.

## How this works

Work moves through GitHub. Agents build; the owner only merges.

```mermaid
flowchart LR
    I[Issue] --> D[Dispatcher]
    D --> B[Build run]
    B -->|opens PR| C[Codex review]
    C -->|findings| B
    C --> G[Merge gate]
    G -->|merge-ready| O[Owner merges]
```

- **Issue:** one ticket with acceptance criteria. Issues are the backlog.
- **Dispatcher:** `scripts/dispatch.py` runs every 5 minutes, picks the next ready issue and starts a build run in its own worktree.
- **Build run:** an agent works test-first, then opens a PR that closes the issue. PRs are work in progress.
- **Codex review:** the agent requests it after each push, then fixes blocking findings and pushes again.
- **Merge gate:** labels the PR `merge-ready` and pings the owner only when CI passed and Codex reviewed the latest commit with nothing unresolved.
- **Owner merges:** agents never merge and never push to `main`.

Every PR opens with "What do you need from me?", answered one of three ways:

| Answer | Meaning |
|---|---|
| **Nothing, merge.** | No decision or inspection needed; merge once the PR is labelled `merge-ready`. |
| **A decision.** | The owner picks between options; a recommendation is given. |
| **Look at this.** | The owner inspects something specific. Required for a spec's whole-outcome demo and when a PR changes guardrail files (workflows, merge gate, dispatcher, `AGENTS.md`, `PRODUCT.md`, skills). |

The last ticket of every spec carries a whole-outcome demo: one command, its real output, and what it means for the spec's goal.

Where to look: `gh issue list` for the backlog, `gh pr list` for work in progress. This file describes how the system works, never its status.
