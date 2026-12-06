# Trust agent code through locked invariants, not line-by-line review

Agents write code faster than the owner can read it, so trust rests on a few claims the owner understands and a machine checks. **Invariants** are plain-words rules that must hold for any input (no lookahead, long/short mirror, conservation of sessions and signals, cost and ambiguity monotonicity, boundary rules), one property test each in `tests/invariants/`, run for every declared variant. The **ladder** picks the cheapest check that is strong enough: examples for exact rules, Hypothesis properties for "for all" claims (derandomized in CI), a mutation run as evidence, never a CI gate: one per strategy when its engine is built, and again when a change alters its behaviour, recorded in `tests/mutation_runs.toml` with killed/total, commit and a link to the survivor explanations; a locked test fails while any strategy in the registry has no record. **Anti-cheating:** the invariant tests and the fixtures they run on (all of `tests/invariants/`), `tests/conftest.py`, the registry and pool-verdict tests and this ADR are in the merge gate's `GUARDRAILS`, so any change to them needs the owner's look; a skipped or xfailed test fails CI; the safety check reads the syntax tree. **Evidence:** each PR names the invariant a check covers and shows it ran.

Deferred: state-machine model checking (TLA+/FizzBee) belongs to the step 2 journal and step 3 order-execution specs. Dropped: Kani/Verus (Rust only).

Brownfield use: before an agent changes a seam, pin that seam's current behaviour with property tests, lock them, then let the agent change it. No global coverage push.

## Consequences

A variant that intentionally breaks an invariant (for example asymmetric long/short rules) must change a locked file, so the owner approves it explicitly. Example tests stay unlocked so variant work isn't slowed.
