"""Resolve every member symbol to an IBKR contract, or say why it cannot be served.

    uv run python -m membership.resolve [--port 4002]      # needs IB Gateway (read-only, paper); writes contracts.csv
    uv run python -m membership.resolve --report           # no Gateway; writes docs/reports/91-sp500-membership.md

Lookups use contract details only; no bars are requested. contracts.csv is committed, so the report and the
strategy-2 data work run without the Gateway. A symbol IBKR does not know, or knows as a different company
(a reused ticker), is "not servable" with a reason: acquired, delisted or unknown.
"""

import argparse
import csv
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import exchange_calendars as xc

from membership import build

HERE = Path(__file__).parent
REPORT = HERE.parent / "docs" / "reports" / "91-sp500-membership.md"
END = date(2026, 12, 4)  # last stored session (same as pool.select.END)
_STOP = {"inc", "corp", "corporation", "company", "co", "ltd", "plc", "the", "group", "holdings", "holding", "and",
         "class", "common", "stock", "international", "incorporated", "limited", "technologies", "systems"}


def tokens(name: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", name.lower()) if len(t) >= 2 and t not in _STOP}


# Former legal names that share no word with the name the source gives (Aimco's filings: Apartment Investment and
# Management Company). Only for symbols whose identity was checked by hand.
ISSUER_ALIASES = {"AIV": "Apartment Investment", "BFH": "Bread Financial"}  # BFH: Alliance Data renamed


def same_company(wiki_name: str, ib_name: str, symbol: str = "") -> bool:
    """Name check, to catch a ticker that IBKR now gives to another company: the first distinctive word of the
    source's name must appear in IBKR's name. A miss is listed as not servable, never trusted."""
    squashed = re.sub(r"[^a-z0-9]", "", ib_name.lower())
    for name in (wiki_name, ISSUER_ALIASES.get(symbol, "")):
        words = re.findall(r"[a-z0-9]+", name.lower())
        first = next((w for w in words if len(w) >= 2 and w not in _STOP), None)
        if first and first in squashed:
            return True
    return False


def exit_reason(reason: str) -> str:
    r = reason.lower()
    if re.search(r"acquir|acquisition|merg|buyout|taken private|purchase|split-off", r):
        return "acquired"
    if re.search(r"bankrupt|receivership|delist", r):
        return "delisted"
    return "unknown"


def names_and_reasons() -> tuple[dict[str, str], dict[str, str]]:
    """symbol -> company name, and symbol -> why it left (from the change list)."""
    names: dict[str, str] = dict(build.load_constituents())
    reasons: dict[str, str] = {}
    for r in build._rows(build.SOURCE / "changes.csv")[2:]:
        for sym, name in ((r[1], r[2]), (r[3], r[4])):
            if sym:
                names.setdefault(sym, name)
        if r[3]:
            reasons.setdefault(r[3], r[5])
    renames = build.load_ticker_changes()
    for old, new in renames.items():
        if old in names:
            names.setdefault(new, names[old])
    return names, reasons


def resolve(symbols: list[str], lookup, names: dict[str, str], reasons: dict[str, str], current: set[str]):
    """lookup(symbol) -> list of (conId, ib_name). Returns rows (symbol, status, conId, ib_name, reason).
    A symbol on today's list is the same company IBKR lists today; the name check applies to the others (a ticker
    since reused)."""
    out = []
    for s in symbols:
        found = lookup(s)
        why = exit_reason(reasons.get(s, "")) if s not in current else "unknown"
        if not found:
            out.append((s, "not servable", "", "", f"{why}: IBKR has no contract for {s}"))
        elif len({c for c, _ in found}) > 1:
            out.append((s, "not servable", "", found[0][1], "unknown: several IBKR contracts match the symbol"))
        elif not same_company(names.get(s, ""), found[0][1], s) and s not in current:
            out.append((s, "not servable", "", found[0][1],
                        f"{why}: IBKR's {s} is '{found[0][1]}', not '{names.get(s, '?')}' (reused ticker)"))
        else:
            out.append((s, "servable", str(found[0][0]), found[0][1], ""))
    return out


def contract_lookup(ib):
    """Lookup over a connected IB: contract details only, never bars."""
    from ib_async import Stock

    def lookup(symbol: str):
        details = ib.reqContractDetails(Stock(symbol.replace(".", " "), "SMART", "USD"))
        return [(d.contract.conId, d.longName or "") for d in details]

    return lookup


def ib_lookup(port: int):
    from barstore.ib_source import IBSource

    src = IBSource(port=port, client_id=19)
    return contract_lookup(src.ib), src


def write_contracts(rows, path: Path = HERE / "contracts.csv", header: str = "") -> None:
    with open(path, "w", newline="") as f:
        for ln in header.splitlines():
            f.write(f"# {ln}\n")
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["symbol", "status", "conId", "ib_name", "reason"])
        w.writerows(rows)


def read_contracts(path: Path = HERE / "contracts.csv") -> dict[str, dict]:
    return {r["symbol"]: r for r in csv.DictReader(ln for ln in path.read_text().splitlines() if not ln.startswith("#"))}


def sessions(start: date = build.START, end: date = END) -> list[date]:
    return [t.date() for t in xc.get_calendar("XNYS").schedule.loc[str(start):str(end)].index]


def member_days(spells, days):
    """symbol -> set of days it was a member."""
    out = defaultdict(set)
    for s, a, r in spells:
        out[s] |= {d for d in days if (a is None or a <= d) and (r is None or d < r)}
    return out


def report_text(spells, contracts, days) -> str:
    md = member_days(spells, days)
    counts = Counter()
    for d in days:
        counts[d] = sum(1 for s in md if d in md[s])
    outside = [(d, n) for d, n in sorted(counts.items()) if not 495 <= n <= 510]
    by_year = defaultdict(lambda: [0, 0])  # year -> [member-days, not servable member-days]
    for s, ds in md.items():
        bad = contracts.get(s, {}).get("status") != "servable"
        for d in ds:
            by_year[d.year][0] += 1
            by_year[d.year][1] += bad
    bad_syms = {s for s, ds in md.items() if contracts.get(s, {}).get("status") != "servable"}
    reasons = Counter(contracts[s]["reason"].split(":")[0] if s in contracts else "unresolved" for s in bad_syms)
    tot = sum(v[0] for v in by_year.values())
    totbad = sum(v[1] for v in by_year.values())
    lines = [
        "# S&P 500 point-in-time membership, 2019-2026 (#91)", "",
        f"Sessions {days[0]} to {days[-1]} ({len(days)}). Symbols that were ever members: {len(md)}.",
        f"Member count per day: min {min(counts.values())}, max {max(counts.values())}. "
        f"Days outside 495-510: {len(outside)}" + (f" ({outside[:5]}...)" if outside else "") + ".", "",
        f"Symbols not servable: {len(bad_syms)} of {len(md)} ({', '.join(f'{k} {v}' for k, v in sorted(reasons.items()))}).",
        f"Share of member-days not servable overall: {totbad / tot:.2%} ({totbad:,} of {tot:,}).", "",
        "| Year | Member-days | Not servable | Share |", "|---|---|---|---|",
    ]
    for y in sorted(by_year):
        n, b = by_year[y]
        lines.append(f"| {y} | {n:,} | {b:,} | {b / n:.2%} |")
    lines += ["", "Not servable symbols (symbol: reason):", ""]
    lines += [f"- {s}: {contracts[s]['reason'] if s in contracts else 'not looked up'}" for s in sorted(bad_syms)]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4002)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    spells = build.read()
    if not a.report:
        names, reasons = names_and_reasons()
        current = set(build.corrected_inputs()[0])
        lookup, src = ib_lookup(a.port)
        try:
            rows = resolve(sorted({s for s, _, _ in spells}), lookup, names, reasons, current)
            other = [e for e in src.errors if not e.startswith("200:")]  # 200 = no such contract: a result, not a failure
            if other:
                raise SystemExit("FAILED: IBKR errors during lookup; nothing written\n" + "\n".join(other[:10]))
        finally:
            src.ib.disconnect()
        write_contracts(rows, header=f"IBKR contract lookups (contract details only), run {date.today()}.")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(report_text(spells, read_contracts(), sessions()))


if __name__ == "__main__":
    main()
