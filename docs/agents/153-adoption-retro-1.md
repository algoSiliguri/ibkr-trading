# Stage 4: Weekly Skill-Update Proof & Adoption Retro #1 (`#153`)

## AC1: First Live Weekly Skill-Update Check

- **Archon workflow run:** `eded8179-4551-4bf9-b4ea-25cb147cf7e8` (`update-skills`, temporary branch `skill-update-check-20261209`, `--no-worktree`, duration `1m32s`).
- **`npx skills update` check (`prepare-and-update`, 8.1s):** Restored all 9 skills from `skills-lock.json` into `$ARTIFACTS_DIR/skill-staging/.agents/skills/` and ran `npx --yes skills update -p -y` inside the staging directory. Output: `✓ All project skills are up to date` (`changes.json`: `"changed": false`, `"changes": []`). Repository files were untouched.
- **Validation (`validate`, 1m22s):**
  - `uv run pytest`: `863 passed in 80.88s` (`0` failed, `0` skipped).
  - `archon validate workflows build-ticket`: `ok` (`Results: 1 valid, 0 with errors`).
  - `archon validate workflows update-skills`: `ok` (`Results: 1 valid, 0 with errors`).
- **PR gating (`record-noop`, 30ms):** `exercise-skills` and `open-pr` were skipped because no upstream revisions changed; `noop.json` recorded `{"status": "up-to-date", "changed_skills": [], "pr_opened": false}`.
- **Live provider probe check (`skill_update.py exercise`):** Exercised simulated update of `test-driven-development` against `eded8179`'s staging directory across both affected Archon providers (`claude` and `codex`). First live run uncovered that `codex exec --ephemeral` needed `--skip-git-repo-check` inside the non-git staging directory; after adding it, `skill_update.py exercise` passed both probes (`exercised 2 probe(s)` in 35s).
- **Weekly schedule:** Rendered `~/Library/LaunchAgents/com.algosiliguri.ibkr-skill-update.plist` (Mondays 09:00 local, pointing at `~/Developer/ibkr-trading`), `plutil -lint` `OK`, loaded into `launchd` (`gui/501/com.algosiliguri.ibkr-skill-update`).

---

## AC2: Adoption Retro #1

### 1. Archon Transcripts, Retries, Cost & Timing

| Run / PR | Issue | Provider / Model | Iterations | Duration | Tokens (In / Out) | Cost (USD) | Outcome |
|---|---|---|---|---|---|---|---|
| `5216cf77` | `#144` (pre-Stage-1 spike) | `codex` (`gpt-6.1-terra`/`sol`) | 1 (failed `open-pr`) | 14m45s | 4,354,172 / 23,841 | n/a | Failed: uncommitted changes in worktree |
| `8a08509a` | `#144` (pre-Stage-1 spike) | `codex` | 4 (cap exhausted) | 38m04s | 11,728,181 / 43,283 | n/a | Failed: `build-and-test` exhausted retries |
| `6c5a69bb` | `#144` (recovery -> PR `#148`) | `codex` | 1 | 1m45s | 147,647 / 925 | n/a | Completed -> merged PR `#148` |
| `f07d529f` | `#145` (Stage 3 guardrails pilot -> PR `#157`) | `claude` (`sonnet`) | 1 / 4 | 10m44s | 713,742 / 22,052 | `$0.6020` | Completed -> merged PR `#157` |
| `4554c177` | `#146` (Stage 3 verdict pilot -> PR `#158`) | `claude` (`sonnet`) | 1 / 4 | 14m24s | 1,625,742 / 30,782 | `$0.9135` | Completed -> merged PR `#158` |

Both Stage 3 pilots under `build-ticket` (`claude` `sonnet`) converged in **1 iteration** of `build-and-test` (`#145`: `implement` 3m49s + `test` 1m24s; `#146`: `implement` 7m10s + `test` 1m27s), skipped `owner-decision`, fixed local Codex review findings cleanly, and opened 1 PR on the first attempt.

### 2. Option B (Pre-Push Local Codex) vs. Option A (GitHub `@codex review` Only)

| PR | Local `codex review --base origin/main` | Local Findings Caught & Fixed | GitHub `@codex review` Passes | GitHub Findings / Notes |
|---|---|---|---|---|
| PR `#155` (`#150` Stage 1) | Did not run (before Option B landed) | — | Multiple requests (`15:02Z`–`16:48Z`) | Hit Codex cloud usage limits twice; follow-up commit `e64fe54` fixed P2 rename classification |
| PR `#156` (`#151` Stage 2) | Ran pre-push (Stage 2) | Fixed pre-push (`d64e28c`) | **3 GitHub passes** (`d64e28c`, `52a561d`, `48bb59b`) | Each small P2 fix pushed a new SHA, invalidating prior review and surfacing a new P2 |
| PR `#157` (`#145` Stage 3) | **54.7s** (`local-review`) + 3m6s fix | **4 P1s + 1 P2** (5 findings in `test_s3_invariants.py`) | **1 pass** (`bb388a8`, 1m40s) | **0 findings** ("Didn't find any major issues") |
| PR `#158` (`#146` Stage 3) | **59.0s** (`local-review`) + 3m14s fix | **4 P1s + 2 P2s** (6 findings in `s3_verdict.py` & tests) | **1 pass** (`32d4602`, 1m43s) | **0 findings** ("Didn't find any major issues") |

**Verdict: Keep Option B.** Under 60 seconds of local `codex review --base origin/main` caught **8 P1s and 3 P2s (11 total findings)** before push across PR `#157` and PR `#158`, eliminating multi-round GitHub review loops and keeping GitHub Codex usage to **1 pass per PR**.

### 3. Escaped Defects, PR Findings & Owner Effort

- **Escaped defect on PR `#157`:** The `build-ticket` worker emitted pytest parametrize suffixes (`[variant3]`) in `ac-evidence.json`. Because `.archon/scripts/make_pr_body.py` forwarded them verbatim and `scripts/evidence_gate.py` matches JUnit XML base test names, AC1 was flagged `not met`, requiring **1 manual PR-body edit** by the owner before merging.
- **P2 churn on PR `#156`:** Fixing small P2s directly on an open PR pushed a new head SHA each time, causing `scripts/review_currency.py` to treat the prior review as stale and trigger another full-diff Codex review (3 passes total).
- **Owner effort:** Dropped from multi-round Codex re-reviews (`#155`, `#156`) to 1 PR-body edit + merge (`#157`), and **0 edits — read `"Look at this."` summary + merge** (`#158`).

### 4. Skill ROI (Both Ways)

- **Positive ROI:** `test-driven-development` + `systematic-debugging` kept both Stage 3 builds to 1/4 iterations with zero test weakening; `verification-before-completion` + `make_pr_body.py` forced exact rule/example/test citations (`Result change & proof`); `to-spec` / `to-tickets` kept `#149` cleanly staged.
- **Friction / Neutral ROI:** Vendored `.agents/skills/` (older `mattpocock/skills` copy) still sits in the working tree alongside `skills-lock.json` until Stage 5 deletes it, meaning fresh local checkouts don't mirror the 5 newly locked skills (`constraint-driven-development`, `doubt-driven-development`, `systematic-debugging`, `test-driven-development`, `verification-before-completion`) unless restored from `skills-lock.json`. Additionally, `build-ticket` prompting for `ac-evidence.json` + `result-proof.md` adds a small artifact burden when test node ID formatting mismatches `evidence_gate.py`.

### 5. Concrete Improvements (2 Items)

1. **Normalize parameterized pytest test IDs in `.archon/scripts/make_pr_body.py`** *(implemented in `#153`)*
   - **Observed problem:** Archon emitted `tests/invariants/test_s3_invariants.py::test_... [variant3]` in `ac-evidence.json`, causing `evidence_gate.py` to mark AC1 `not met` on PR `#157` and forcing a manual owner edit.
   - **Fix:** `_normalize_refs` strips trailing `[...]` parametrize suffixes from test references while preserving non-test file paths and deduplicating order.
   - **What Retro #2 will check:** `0` PRs blocked or manually edited due to parameterized `[...]` test IDs in `ac-evidence.json`.
2. **Reduce post-PR P2 review churn while keeping Option B pre-push checks**
   - **Observed problem:** Pushing commits solely to address small P2s on an open PR (`#156`) invalidates the reviewed head SHA in `scripts/review_currency.py`, triggering full-diff GitHub Codex re-reviews across 3 rounds. Under current `AGENTS.md`, small P2s are fixed directly while large P2s are deferred to follow-up issues and resolved on the thread.
   - **Action / Candidate rule change:** Keep Option B pre-push review so P2s are caught locally in `<60s` before push. On open PRs, continue following `AGENTS.md` (fix small P2s, defer large P2s to follow-up issues) while testing on the next P2-only GitHub Codex thread whether resolving a P2 thread clears `has_unresolved_findings` on the same SHA; evaluate in Retro #2 whether `AGENTS.md` / `review_currency.py` should explicitly adopt broader P2 deferral or scoped re-reviews.
   - **What Retro #2 will check:** Median `1` GitHub `@codex review` pass per PR after Stage 4, and concrete evidence from the next P2-only thread on whether resolving clears `has_unresolved_findings` without changing `review_currency.py`.
