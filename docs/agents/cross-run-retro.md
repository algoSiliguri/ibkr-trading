# Cross-run retro

A procedure, not a status file. Run it once per completed spec, or every 5–10 merged PRs. Never run it weekly on a week with no runs. Do not touch the harness between retros unless it blocks a merge.

A retro has two inputs. Traces show failures that something caught. The planted-bug drill shows what everything would miss. That second class matters most here: a silently wrong result looks exactly like a perfect ticket, with one iteration, no findings and a green gate.

Set `SINCE` to the date the previous retro ended (`YYYY-MM-DD`) and `R=algoSiliguri/ibkr-trading`.

## 1. Did the last retro's fixes work?

For each fix the previous retro chose, check the failure class it targeted. Did it recur since `SINCE`? Record each fix as worked, recurred or no data.

## 2. Collect traces

Use these exact queries. Check the counts before classifying anything, so no rows go missing.

| Trace | Query |
|---|---|
| Archon runs | `sqlite3 ~/.archon/archon.db "select id, workflow_name, status, started_at, completed_at from remote_agent_workflow_runs where started_at >= '$SINCE' order by started_at"`. The row count must equal `select count(*) ... where started_at >= '$SINCE'`. Flag runs that failed, were cancelled, used more than 1 iteration, paused for attention, or took over 2× the median duration. |
| Merged PRs | `gh pr list -R $R --state merged --search "merged:>=$SINCE" --limit 200 --json number,title,headRefName,createdAt,mergedAt,labels`. Split them into product and harness: a harness PR has the `verification-change` label or touches `.archon/`, `.github/`, `scripts/` or agent docs. |
| Commits after a PR opened | `gh pr view <n> -R $R --json createdAt,commits` counts commits whose `committedDate` is later than `createdAt`. |
| Review findings | `gh api repos/$R/pulls/<n>/comments --paginate` filtered to `chatgpt-codex-connector[bot]`, with P0/P1/P2 counted from the badges. Compare these against the run's `local-review.log`: each GitHub finding is something the local review missed. |
| Gate blocks | `gh api repos/$R/commits/<sha>/statuses` for each PR head, looking for `merge-gate` entries with state `failure`. The PR comment is edited in place, but the statuses keep the history. |
| Owner edits | `gh api graphql -f query='{repository(owner:"algoSiliguri",name:"ibkr-trading"){pullRequest(number:<n>){userContentEdits(first:20){nodes{editedAt editor{login}}}}}}'` |
| Escapes after merge | `git log --since=$SINCE --oneline origin/main \| grep -iE ' (fix\|revert)'` and `gh issue list -R $R --label escaped-bug --state all --search "created:>=$SINCE"` |

## 3. Plant bugs

Do this on a scratch branch: one bug at a time, with the full suite run as `CI=1 uv run pytest`. Revert each bug and confirm `git status` is clean before planting the next. Pick the bugs from the code's behaviour, not from its tests. Plant at least 3, and favour classes not yet covered:

| Class | Covered |
|---|---|
| One-bar lookahead in signals | retro 2 (caught by unit tests and invariants) |
| Bar silently dropped with no exclusion record | retro 2 (caught by unit tests only) |
| Skipped test | retro 2 (caught only in CI, so `CI=1` was added to the loops) |
| Wrong denominator in a verdict gate | retro 2 (missed by tests and caught only by Codex, so a test was added) |
| `readonly=False` on a broker connection | retro 2 (caught by the safety test) |
| Timezone-naive timestamp or a session boundary off by one across DST | not yet |
| Delisted members dropped (survivorship) | not yet |
| Held-out period read during development | not yet |
| Loosened assertion or tolerance in an existing test | not yet |
| AC evidence that cites a test which does not exist or does not check the criterion | not yet |

A bug counts as caught only if a deterministic check catches it: tests, invariants, the safety test, the evidence gate or the merge gate. A catch by Codex alone counts as a gap, because the review is not repeatable.

## 4. Classify

Put every trace and every uncaught planted bug on the highest rung that would prevent it permanently:

1. Requirement or spec: an unclear criterion or rule
2. Design: the code structure made the mistake easy
3. Missing check or invariant: a rule that nothing enforces
4. Weak tests: tests passed on the wrong behaviour
5. Skill or workflow step: an agent skipped or misordered a step
6. Harness or environment: Archon, CI, git, a clone or a schedule
7. `Unknown`: anything that does not fit, placed without forcing it. Two or more items here means a new rung.

## 5. Choose 1–3 fixes

Rank uncaught planted bugs first, then escapes after merge, then everything else. Choose 1 to 3 fixes. Open each as an agent ticket, labelled `verification-change` when it touches checks. Post the retro as one comment on the spec's issue. It covers: the counts from step 2, the score from step 3, any `Unknown` items, the chosen fixes, and what the next retro checks to confirm they worked.
