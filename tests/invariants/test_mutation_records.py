"""Every strategy has mutation evidence (ADR 0003): a recorded mutmut run on its engine, judged by the locked
invariants, with its surviving mutants explained. The record file (tests/mutation_runs.toml) is not locked, so a
strategy PR adds its own record without changing guardrails; this check is locked so the bar can't be lowered."""

import os
import re
import subprocess
import tomllib
from pathlib import Path

from research.variants import load_registry

RECORDS = Path(__file__).parents[1] / "mutation_runs.toml"
JUDGE = "tests/invariants"
LINK = re.compile(r"^https://github\.com/algoSiliguri/ibkr-trading/(pull|issues)/\d+(#[\w-]+)?$")
FIELDS = {"strategy", "modules", "commit", "judged_by", "killed", "total", "survivors"}


def check(runs, strategies, commit_exists):
    """Problems with the records, as plain sentences; empty when every strategy is covered."""
    problems = []
    for i, run in enumerate(runs):
        missing = FIELDS - run.keys()
        if missing:
            problems.append(f"run {i}: missing {sorted(missing)}")
            continue
        counts = (run["killed"], run["total"])
        if not (all(type(c) is int for c in counts) and 0 < run["killed"] <= run["total"]):
            problems.append(f"run {i}: needs 0 < killed <= total, got {run['killed']}/{run['total']}")
        if not (re.fullmatch(r"[0-9a-f]{7,40}", str(run["commit"])) and commit_exists(run["commit"])):
            problems.append(f"run {i}: commit {run['commit']!r} is not in this repository's history")
        if not LINK.match(str(run["survivors"])):
            problems.append(f"run {i}: survivors must link to the PR or issue that explains them")
        if not run["modules"] or not all(Path(m).suffix == ".py" for m in run["modules"]):
            problems.append(f"run {i}: modules must list the engine files mutated")
    judged = {r.get("strategy") for r in runs if r.get("judged_by") == JUDGE and FIELDS <= r.keys()}
    problems += [f"strategy {s}: no mutation run judged by {JUDGE}" for s in sorted(strategies - judged)]
    return problems


def _in_history(sha):
    """True when the commit is an ancestor of the checkout, so the record survives in any clone of this branch."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", sha, "HEAD"], capture_output=True).returncode == 0


def test_every_strategy_has_a_recorded_mutation_run():
    runs = tomllib.loads(RECORDS.read_text())["run"]
    strategies = {v.strategy for v in load_registry().values()}
    assert check(runs, strategies, _in_history) == []


GOOD = dict(strategy=1, modules=["research/signals.py"], commit="abc1234", judged_by=JUDGE, killed=9, total=10,
            survivors="https://github.com/algoSiliguri/ibkr-trading/pull/81")


def test_the_check_rejects_weak_or_missing_records():
    ok = lambda sha: sha == "abc1234"  # noqa: E731
    assert check([GOOD], {1}, ok) == []
    assert check([], {1}, ok) == ["strategy 1: no mutation run judged by tests/invariants"]
    assert check([GOOD], {1, 2}, ok) == ["strategy 2: no mutation run judged by tests/invariants"]
    assert check([{**GOOD, "judged_by": "tests"}], {1}, ok)[-1].startswith("strategy 1: no mutation run")
    for bad in ({"killed": 0}, {"killed": 11}, {"total": "10"}, {"killed": True, "total": True}, {"commit": "deadbee"}, {"commit": "HEAD"},
                {"survivors": "see notes"}, {"survivors": "https://example.com/pull/81"}, {"modules": []}):
        assert check([{**GOOD, **bad}], {1}, ok), bad
    assert check([{k: v for k, v in GOOD.items() if k != "survivors"}], {1}, ok)[0] == "run 0: missing ['survivors']"


def test_history_means_ancestors_of_the_checkout():
    assert _in_history("4c86cf0")  # strategy #1's record, on main
    assert not _in_history("0" * 40)
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], capture_output=True, text=True).stdout.strip()
    who = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    side = subprocess.run(["git", "commit-tree", tree, "-m", "divergent"], capture_output=True, text=True,
                          env={**os.environ, **who}).stdout.strip()
    assert side and side != head and not _in_history(side)  # exists in the object store, not on this branch
