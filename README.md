# ibkr-trading

A personal research and signal tool for US equities, built read-only on Interactive Brokers. Product decisions live in `PRODUCT.md`; agent instructions live in `AGENTS.md`.

## 4-Layer Architecture

Work moves through GitHub and Archon. Agents build and verify; the owner decides and merges.

```mermaid
flowchart LR
    I[Issue + door-check] --> A[Archon build-ticket / run_job.py]
    A -->|pre-push Codex review + PR| C[GitHub check + Codex review]
    C --> G[Independent merge-gate]
    G -->|merge-ready| O[Owner merges]
```

- **Execution:** `archon workflow run build-ticket --branch <issue>-<slug> --input issue=<number>` runs agent tickets in isolated worktrees with bounded test loops, owner attention waits, pre-push local review, and deterministic PR generation. Long IBKR data fetches run via `python3 scripts/run_job.py start --issue <number> --target daily-bars` (`archon workflow attention --json` and `python3 scripts/run_job.py status --json` report status). The owner launches runs explicitly (manual queue).
- **Verification:** `scripts/merge_gate.py` runs from `main`, checking CI JUnit artifacts, Codex head-commit currency, and `Result change & proof`. Locked invariants (`tests/invariants/`), AST safety (`tests/test_safety.py`), no-skips (`tests/test_no_silent_skips.py`), and `skills-lock.json` enforce honesty.
- **Improvement:** `.archon/workflows/update-skills.yaml` runs weekly to validate and probe upstream skill updates; weekly `retro` passes turn recurring issues into executable checks.
- **Product:** Strategy rules and verdicts (`PRODUCT.md`, `docs/strategies/`), free data store, research engine, and self-contained HTML/JSON/Markdown reports (`docs/reports/`).

Every PR opens with `## What do you need from me?`, answered one of three ways:

| Answer | Meaning |
|---|---|
| **Nothing, merge.** | No decision or inspection needed; merge once the PR is labelled `merge-ready`. |
| **A decision.** | The owner picks between options; a recommendation is given. |
| **Look at this.** | The owner inspects something specific. Required for a spec's whole-outcome demo and any PR changing guardrails, results, or verdict reports. |

Where to look: `gh issue list` for the backlog, `gh pr list` for work in progress. This file describes how the system works, never its status.
