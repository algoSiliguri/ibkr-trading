# Stage 5: Queue Cutover, Cleanup & Spec `#149` Whole-Outcome Demo (`#154`)

## AC1: Queue Decision (`Manual queue`)

- **Owner decision:** **Manual queue** — launch Archon builds (`archon workflow run build-ticket`) and IBKR data jobs (`scripts/run_job.py`) explicitly when ready; no background dispatcher polling.
- Recorded on issue `#154`. Because manual queue was chosen, no unattended polling trigger or `forge-github` auto-claim loop is installed.

## AC2: Drain, Owner Visibility & Cleanup

- **Drained state before deletion:**
  - Stale `stopped` Archon items for already-merged PRs (`issue-144` PR `#148`, `issue-145` PR `#157`, `issue-146` PR `#158`) ended cleanly via `archon workflow end`.
  - `archon workflow status`: `No active workflows.`
  - `archon workflow attention --json`: `"items": []`
  - `python3 scripts/run_job.py status --json`: `"active_jobs": []`, `"jobs": []`, `"supervisor": {"alive": false, "pid": null, "interval": null}`
  - `launchctl list | grep -i algosiliguri`: only `com.algosiliguri.ibkr-skill-update` (weekly Monday 09:00 skill check); dispatcher plist remains disabled.
- **Deleted retired artifacts:**
  - Vendored `.agents/skills/` and `.claude/skills` symlink (ignored in `.gitignore`; restored cleanly on demand from `skills-lock.json` via `npx --yes skills install --frozen-lockfile`).
  - Retired Layer 1 scripts (6): `scripts/dispatch.py`, `scripts/dispatch_prompt.md`, `scripts/hub.py`, `scripts/notify.py`, `scripts/ibkr_status.30s.py`, `scripts/install_dispatcher.sh`.
  - Retired Layer 1 test files (5): `tests/test_dispatch.py`, `tests/test_dispatch_status.py`, `tests/test_dispatcher_install.py`, `tests/test_hub.py`, `tests/test_notify.py`.
- **Updated guardrails & docs:**
  - `scripts/run_job.py` decoupled from `scripts/notify.py` via stdlib `_send_notification`.
  - `scripts/merge_gate.py` (`GUARDRAILS`) and `.archon/scripts/make_pr_body.py` (`FALLBACK_GUARDRAILS`) updated to drop `scripts/dispatch*`, `scripts/install_dispatcher.sh`, and `.agents/skills/*`.
  - `AGENTS.md` and `README.md` rewritten lean around the 4 layers (Execution, Verification, Improvement, Product).

---

## AC3: Whole-Outcome Demo (Spec `#149`)

Demonstrating the three owner experiences across the migrated 4-layer architecture:

### 1. A real PR stating what changed and why it can be trusted
- **Real result-changing PR ([PR #158](https://github.com/algoSiliguri/ibkr-trading/pull/158), `#146` Strategy #3 verdict, merged `2026-12-09`):**
  - Top answer (`**Look at this.**`):
    > Open docs/reports/146-strategy-3-variant1-development.md: the verdict is No verdict (the worst-case -1R fill-in for the 6.62% unservable member-days fails; every-signal average is +0.056R, below the +0.10 bar, and the as-traded run averages -0.047R [CI -0.176, 0.086] and draws down 45R against a 20R limit). The held-out period was not touched.
  - Folded audit proof (`Result change & proof`): cites `PRODUCT.md` Strategy #3 rule, a hand-computed example (`-1.036R` stop-out), and passing CI JUnit test names (`evidence_gate.py` verified every `AC1`–`AC3` row from CI artifacts).
  - Independent `merge-gate` verified CI + Codex (`32d4602`, 0 findings) and pinged `@algoSiliguri #158 is ready to merge.` with **0 owner edits** needed.
- **Real guardrail PR ([PR #159](https://github.com/algoSiliguri/ibkr-trading/pull/159), `#153` Stage 4, merged `2026-12-09`):**
  - Verified AC1/AC2 evidence table, `check` green, Codex `has_unresolved_findings: false` (`1841481`), and `merge-ready` gate ping.

### 2. A blocked run stating the exact decision it needs
- **Live owner-attention pause (`owner-decision` node in `.archon/workflows/build-ticket.yaml`, proved in Stage 2 `docs/agents/151-stage-2-trials.md`):**
  - Run `b0c00391-3f19-43aa-a0ad-0dff513cbf20` wrote `decision.txt`, exited `build-and-test`, and paused at `owner-decision` (`wait.attention`) with **0 PRs** created.
  - `archon workflow attention --json` surfaced the exact decision block:
    `Decision: Choose storage precision for Trial 903. Options: Option A (4 decimals) or Option B (8 decimals). Recommendation: Option B.` (`occurrence: 57361428-ffe2-4513-9d37-5534aeeec8a2`), resolved cleanly via `archon workflow answer`.
- **Live owner status commands post-cutover:**
  - `archon workflow attention --json` -> `{"ok": true, "action": "attention", ..., "items": []}`
  - `python3 scripts/run_job.py status --json` -> `{"state_dir": ".../ibkr-jobs", "supervisor": {"alive": false, ...}, "active_jobs": [], "jobs": []}`

### 3. Weekly retro showing whether the workflow reduced repeated review work
- **Adoption Retro #1 (`docs/agents/153-adoption-retro-1.md`, published on `#153`):**
  - Compared Option B (pre-push local `codex review --base origin/main`) against Option A (GitHub `@codex review` only):
    - **Before Option B / pre-cutover:** PR `#155` hit Codex cloud limits and required multiple retries (`~1h46m`); PR `#156` took **3 GitHub Codex passes** on P2 commit churn.
    - **With Option B (`#145` / PR `#157` & `#146` / PR `#158`):** local Codex ran in **54.7s** and **59.0s**, caught **8 P1s + 3 P2s (11 findings)** before push, and reduced GitHub `@codex review` to **1 pass with 0 findings** on both PRs.
  - Produced 2 concrete improvements: normalized `[...]` parametrized test IDs in `.archon/scripts/make_pr_body.py` (landed in PR `#159`) and tracked P2 churn metrics for Retro #2.
