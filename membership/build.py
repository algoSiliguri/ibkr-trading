"""Rebuild S&P 500 point-in-time membership from the committed source tables.

    uv run python -m membership.build

Starts from today's member list and undoes each dated index change, newest first, to get the members on
START; then replays the changes forward to write one row per membership spell. Each change is applied exactly
once. A change that does not fit (an added symbol that is not a member, a removed symbol that already is) is
not skipped: the build stops and lists them.

Convention: a change is effective from the open of its Effective Date. A member on day d has added <= d < removed.
Output membership.csv columns: symbol, added, removed. Blank added = already a member on START; blank removed
= still a member. Two share classes of one company (GOOG, GOOGL) are two members, as in the index's own count.
ticker_changes.csv maps a company's old tickers to its latest, so one company is one symbol;
corrections.csv fixes the source's own gaps and wrong dates by name.
"""

import csv
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).parent
SOURCE = HERE / "source"
START = date(2019, 1, 2)  # first session of 2019


@dataclass(frozen=True)
class Change:
    effective: date
    added: str
    removed: str
    reason: str


def _rows(path: Path) -> list[list[str]]:
    return list(csv.reader(ln for ln in path.read_text().splitlines() if not ln.startswith("#")))


def source_info(path: Path) -> str:
    return " | ".join(ln[2:] for ln in path.read_text().splitlines() if ln.startswith("#"))


def load_constituents(path: Path = SOURCE / "constituents.csv") -> list[tuple[str, str]]:
    """(symbol, company name) of today's members."""
    return [(r[0], r[1]) for r in _rows(path)[1:]]


def load_changes(path: Path = SOURCE / "changes.csv") -> list[Change]:
    out = []
    for r in _rows(path)[2:]:  # header and sub-header
        out.append(Change(datetime.strptime(r[0], "%B %d, %Y").date(), r[1], r[3], r[5]))
    return out


def load_corrections(path: Path = HERE / "corrections.csv") -> tuple[list[Change], list[Change]]:
    """(changes the source lacks, redates as (Change as in source, Change as it should be))."""
    rows = list(csv.DictReader(ln for ln in path.read_text().splitlines() if not ln.startswith("#")))
    adds = [Change(date.fromisoformat(r["effective"]), r["added"], r["removed"], "correction") for r in rows if r["action"] == "add"]
    redates = [(Change(date.fromisoformat(r["effective"]), r["added"], r["removed"], ""),
                Change(date.fromisoformat(r["new_effective"]), r["added"], r["removed"], "")) for r in rows if r["action"] == "redate"]
    return adds, redates


def corrected_inputs(constituents: list[str] | None = None) -> tuple[list[str], list[Change]]:
    """Today's list and the change list with corrections.csv applied. A correction whose target is missing stops the build."""
    cons = constituents if constituents is not None else [s for s, _ in load_constituents()]
    changes = load_changes()
    rows = list(csv.DictReader(ln for ln in (HERE / "corrections.csv").read_text().splitlines() if not ln.startswith("#")))
    adds, redates = load_corrections()
    for old, new in redates:
        hits = [i for i, c in enumerate(changes) if (c.effective, c.added, c.removed) == (old.effective, old.added, old.removed)]
        if len(hits) != 1:
            raise SystemExit(f"FAILED: redate target {old.added}/{old.removed} {old.effective} matches {len(hits)} source rows")
        changes[hits[0]] = Change(new.effective, new.added, new.removed, changes[hits[0]].reason)
    for r in rows:
        if r["action"] == "add" and r["in_table"] == "no":
            cons = [s for s in cons if s != r["removed"]] + [r["added"]]
    return cons, changes + adds


def load_ticker_changes(path: Path = HERE / "ticker_changes.csv") -> dict[str, str]:
    """old symbol -> current symbol, for companies that kept their identity but changed ticker."""
    return {r["old"]: r["new"] for r in csv.DictReader(ln for ln in path.read_text().splitlines() if not ln.startswith("#"))}


def apply_renames(changes: list[Change], renames: dict[str, str]) -> list[Change]:
    """Name each company by its latest symbol. A row whose added and removed symbols are then the same company
    (a pure ticker change such as WLTW to WTW) is not a membership change and is dropped."""
    out = []
    for c in changes:
        a, r = renames.get(c.added, c.added), renames.get(c.removed, c.removed)
        if a and a == r:
            continue
        out.append(Change(c.effective, a, r, c.reason))
    return out


def build(current: list[str], changes: list[Change], start: date = START,
          renames: dict[str, str] | None = None) -> list[tuple[str, date | None, date | None]]:
    """(symbol, added, removed) spells for every symbol that was a member on or after `start`.
    Raises SystemExit listing every change that does not fit the member list."""
    changes = apply_renames(changes, renames or {})
    later = sorted((c for c in changes if c.effective > start), key=lambda c: c.effective, reverse=True)
    members = set(current)
    problems = []
    for c in later:  # undo newest first
        if c.added:
            if c.added in members:
                members.discard(c.added)
            else:
                problems.append(f"{c.effective}: added {c.added} is not a member just after it")
        if c.removed:
            if c.removed in members:
                problems.append(f"{c.effective}: removed {c.removed} is a member just before it already")
            members.add(c.removed)
    if problems:
        raise SystemExit("FAILED: changes that do not fit today's list; nothing written\n" + "\n".join(problems))
    spells: dict[str, list[list[date | None]]] = {s: [[None, None]] for s in members}
    for c in reversed(later):  # replay forward: the exact inverse of the rollback, so same-day changes stay in order
        if c.removed:
            spells[c.removed][-1][1] = c.effective
        if c.added:
            spells.setdefault(c.added, []).append([c.effective, None])
    return [(s, a, r) for s in sorted(spells) for a, r in spells[s]]


def is_member(spells: list[tuple[str, date | None, date | None]], day: date) -> set[str]:
    return {s for s, a, r in spells if (a is None or a <= day) and (r is None or day < r)}


def write(spells, path: Path = HERE / "membership.csv", header: str = "") -> None:
    with open(path, "w", newline="") as f:
        for ln in header.splitlines():
            f.write(f"# {ln}\n")
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["symbol", "added", "removed"])
        for s, a, r in spells:
            w.writerow([s, a or "", r or ""])


def read(path: Path = HERE / "membership.csv"):
    rows = csv.DictReader(ln for ln in path.read_text().splitlines() if not ln.startswith("#"))
    return [(r["symbol"], date.fromisoformat(r["added"]) if r["added"] else None,
             date.fromisoformat(r["removed"]) if r["removed"] else None) for r in rows]


def main() -> None:
    cons, changes = corrected_inputs()
    spells = build(cons, changes, renames=load_ticker_changes())
    header = (f"Rebuilt by membership/build.py from membership/source/. Start of window {START}.\n"
              f"Constituents: {source_info(SOURCE / 'constituents.csv')}\nChanges: {source_info(SOURCE / 'changes.csv')}")
    write(spells, header=header)
    print(f"wrote {len(spells)} spells for {len({s for s, _, _ in spells})} symbols", file=sys.stderr)


if __name__ == "__main__":
    main()
