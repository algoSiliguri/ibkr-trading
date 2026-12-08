# Stage 2 Proof Trials (`#151`)

Observed evidence for AC1 (clean-checkout skill restoration), AC2 (controlled Archon reliability trials on throwaway fixtures, leaving `#145` and `#146` untouched), and AC3 (standalone managed data-job runner `scripts/run_job.py`).

## AC1: Clean-checkout skill restoration (`skills-lock.json`)

Executed in an isolated clone of `origin/main` (`9d0f369`) at `/tmp/skill-restore-trial`:

```bash
rm -rf .agents/skills .claude/skills
npx --yes skills install --frozen-lockfile
npx --yes skills ls
```

- **Result:** All 9 locked skills restored into `.agents/skills/` and symlinked into `.claude/skills/`, with `git diff skills-lock.json` empty.
- **Content hash verification:** Computed each restored directory hash using the `skills` CLI `hashSkillFiles` algorithm (`sha256` over sorted relative path + NUL + byte length + CRLF-normalized content, excluding `metadata.json`/`.git`/`__pycache__`). All **9/9** matched `skills-lock.json`:

| Skill | Pinned `commit` | Verified `computedHash` |
|---|---|---|
| `constraint-driven-development` | `57d90c8b288b6d87787e6451f24af6e095ef4488` | `c0a86ba67b8de55c2b48a1110f294db90c380db0ad9329fae871eeb43d9b5efb` |
| `doubt-driven-development` | `57d90c8b288b6d87787e6451f24af6e095ef4488` | `3369c97f3c95f4bec25a956d54b86b19241e2dcf93b8f1c83bdc5bd2c07351b6` |
| `grill-with-docs` | `9169c92c5e536f285f006f878095963b4afc675e` | `02e258f41d210f9b2e7cce9faf62b3c59e8fcebe5d2736369c3cd07d471324f8` |
| `retro` | `9169c92c5e536f285f006f878095963b4afc675e` | `b8a9784599cae6ee8fcb214ae02ed857a1b36503ea1bc82bbe9fd8c149a87aaf` |
| `systematic-debugging` | `22f0b463e7a5e579904dd6211a520321035526f7` | `79ff0583175346e39431b0dc713b223edd1bd7a7ea2b6c8b78b2fb9a3fed6782` |
| `test-driven-development` | `22f0b463e7a5e579904dd6211a520321035526f7` | `2782702b2cf69ace085ed30d067b6f8bfd2d777ad51770fc5bdae9cb5c1b5c04` |
| `to-spec` | `9169c92c5e536f285f006f878095963b4afc675e` | `eb934b5eda9523c7853a2741544bd4721ee1bea471f5a04f8397827f67bdbdda` |
| `to-tickets` | `9169c92c5e536f285f006f878095963b4afc675e` | `47fd8213fdeb06518742443d9acee53deeded22572a88d8528dfca523234503b` |
| `verification-before-completion` | `22f0b463e7a5e579904dd6211a520321035526f7` | `09b0e3a4689c1c38a3b8fc6ef57a1d4165aa33c0013d546dbde9dd348941a319` |

- **Provider tasks in clean checkout (read-only TDD design check for `parse_positive_price(s)`):**
  - `codex` (`OpenAI Codex v0.174.0`, `codex exec --ephemeral ...`): read `.agents/skills/test-driven-development/SKILL.md`, reported `commit=22f0b463e7a5e579904dd6211a520321035526f7` and `computedHash=2782702b2cf69ace085ed30d067b6f8bfd2d777ad51770fc5bdae9cb5c1b5c04`, and applied *"Write one minimal test showing what should happen"* (strict lower boundary `parse_positive_price("0")`).
  - `claude` (`2.1.337 (Claude Code)`, `claude -p ...`): read `.claude/skills/test-driven-development/SKILL.md` (symlinked to `.agents/skills/test-driven-development/SKILL.md`), reported `commit=22f0b463e7a5e579904dd6211a520321035526f7` and `computedHash=2782702b2cf69ace085ed30d067b6f8bfd2d777ad51770fc5bdae9cb5c1b5c04`, and applied *"NO PRODUCTION CODE WITHOUT A FAILING TEST FIRST"* / *"Verify RED"* across `Decimal` boundary cases.

## AC2: Controlled Archon reliability trials (`archon` CLI v0.18.0)

Executed against `.archon/workflows/build-ticket.yaml` using an isolated throwaway git repo (`archon-stage2-trials/origin`) with a local bare `origin.git` and fake `gh` shim in `/tmp/archon-stage2-trials` (`#145` and `#146` left untouched).

1. **(a) Unexpected failing test retry & convergence:**
   - Run `2285e78d-93e8-4db6-bda7-e971d3c423b7` on branch `901-debug-retry` (`issue=901`).
   - Iteration 1 wrote `net_total(gross, fee)` returning `gross + fee`; workflow `test` node failed (`assert 105 == 95`, `pytest.rc=1`).
   - Iteration 2 (`fresh_context: true`) read `$ARTIFACTS_DIR/pytest.log`, diagnosed the root cause (`105 != 95` because `app_a.py` added the fee instead of subtracting), fixed `app_a.py`, and converged (`test` passed: `2 passed`, `pytest.rc=0`).
2. **(b) Exhausting `max_iterations` fails without PR and stays capped across fresh invocation:**
   - Run `fe41039c-5df8-47dd-8dd9-5e3992ce1f3d` on branch `902-cap-exhaust` (`issue=902`, unfixable test): ran 4 iterations, failed with `Loop-group node 'build-and-test' exceeded max iterations (4) without a passing 'until_bash' check`, `record-exhausted` recorded `build-cap-902 = {"exhausted_runs": 1}` in `archon state`, and `0` PRs were created.
   - Fresh invocation `1e5e19bf-273a-4a1a-bb60-48f7843ba48b` (`--item trial-902 --input issue=902`) failed immediately in `fetch-issue`: `Refusing to run issue #902: exhausted max_iterations (1/1 capped).` `build-and-test` and `open-pr` were skipped; `0` PRs were created.
3. **(c) Owner blocker pauses via `wait:` / attention queue:**
   - Run `b0c00391-3f19-43aa-a0ad-0dff513cbf20` on branch `903-owner-blocker` (`--detach --item trial-903 --input issue=903`) produced `decision.txt`, exited `build-and-test`, and paused at `owner-decision` (`wait.attention`).
   - `archon workflow attention --json` surfaced the item (`kind: "attention"`, `occurrence: "57361428-ffe2-4513-9d37-5534aeeec8a2"`) with exact message `"Decision: Choose storage precision for Trial 903. Options: Option A (4 decimals) or Option B (8 decimals). Recommendation: Option B."` and `0` PRs created while paused.
   - Answered cleanly via `archon workflow answer ... --text "Approved Option B"`.
4. **(d) Duplicate-claim guard and post-push recovery without duplicate PRs:**
   - While `b0c00391` held `--item trial-903`, a second `archon workflow run build-ticket ... --item trial-903 --no-wait` was refused before start: `Item 'trial-903' is held by run b0c00391-3f19-43aa-a0ad-0dff513cbf20 of workflow 'build-ticket'; the start does not wait.`
   - Run `2285e78d` pushed `901-debug-retry` and created PR `#1` in the fake `gh` shim, then hit a simulated post-push `gh pr comment` failure in `open-pr`.
   - Recovery run `a3814b65-ed7c-4c0d-b8ba-1e9a249c69d1` (`--adopt 2285e78d-93e8-4db6-bda7-e971d3c423b7`) reused the existing worktree, skipped `local-review` (branch already on `origin`), detected PR `#1` via `gh pr view`, updated it with `gh pr edit` (`edits: 1`), posted `@codex review`, and completed with **1** PR total (zero duplicates). Also validated in `904-recover-pr` (`8cc9a5c4-325e-48ea-bff0-a4c96e909cd0`) and hardened `fetch-issue`/`record-exhausted` in `.archon/workflows/build-ticket.yaml` based on trial observations (avoiding literal `$ADOPTED_RUN_DIR` template rejection on non-adopt runs and guarding `record-exhausted` on `pytest.log` existence).

## AC3: Standalone managed data-job runner (`scripts/run_job.py`)

- **Tick driver after `start` (no manual polling):** `start_job` (`run_job.py start`) pins the allowlisted command and `--end` date once, then spawns a detached `supervise` process (`start_new_session=True`, guarded by `.supervisor.lock`) that drives `tick_all` on an interval until all jobs reach a terminal state and live process groups exit, then cleans up `supervisor.json` and exits. A `launchd-plist` subcommand also renders a `LaunchAgent` plist invoking `run_job.py tick` for reboot persistence.
- **Offline end-to-end tests (`tests/test_run_job.py`):** 8 tests verify idempotent pinning and parameter reuse across restarts, detached `supervise` driving completion with zero manual `tick` calls, Gateway down/up pause/resume with zero retries spent, loss-of-eligibility stopping and refusing future resume, `status --json` / text reporting, single idempotent GitHub handoff from saved output even when Gateway is offline, stuck reporting after retry exhaustion, and `launchd-plist` output.
