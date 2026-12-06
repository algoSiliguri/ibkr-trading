"""Coverage and accuracy report for earnings/events.csv, from committed data and the stored bars (no network).

    uv run python -m earnings.report      # writes docs/reports/92-earnings-calendar.md

Coverage: members with no CIK, and members with fewer than 3 Item 2.02 filings in some 12 months of their
membership. Accuracy: the 10 strategy #1 pool stocks against their stored 5-minute bars.
Nothing is filled in; a gap is listed with its reason.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import mean

import exchange_calendars as xc
import pandas as pd

from barstore.download import default_store, load_bars
from earnings.edgar import ET, HERE, Event, member_ciks, read_events
from membership import build
from pool.backfill import load_pool

REPORT = HERE.parent / "docs" / "reports" / "92-earnings-calendar.md"
END = date(2026, 12, 4)  # last stored session
WINDOW = timedelta(days=365)
MIN_FILINGS = 3
SURGE = 1.5
MAX_QUARTER_GAP = timedelta(days=140)  # four quarters a year is about 91 days; beyond this a report is missing


def thin_windows(filing_dates: list[date], start: date, end: date) -> list[tuple[date, int]]:
    """Window starts in [start, end] where [d, d + 365 days) lies inside the spell and holds fewer than 3 filings.
    The count only changes when a filing enters or leaves, so those are the only starts worth testing."""
    last_start = end - WINDOW
    if last_start < start:
        return []
    ds = sorted(filing_dates)
    candidates = {start, last_start} | {d + timedelta(days=1) for d in ds} | {d - WINDOW + timedelta(days=1) for d in ds}
    out = []
    for c in sorted(candidates):
        if start <= c <= last_start:
            n = sum(c <= d < c + WINDOW for d in ds)
            if n < MIN_FILINGS:
                out.append((c, n))
    return out


def coverage(ciks: dict[str, str | None], events: list[Event], spells=None) -> tuple[list[str], list[str]]:
    """(members with no CIK, members with a thin 12 months), each line giving the reason."""
    spells = build.read() if spells is None else spells
    by_symbol = defaultdict(list)
    for e in events:
        by_symbol[e.symbol].append(e.filing_date)
    no_cik, thin = [], []
    for symbol in sorted({s for s, _, _ in spells}):
        if ciks.get(symbol) is None:
            no_cik.append(f"{symbol}: no CIK in the committed constituents table (not a member on the list's date)")
            continue
        bad = []
        for s, a, r in spells:
            if s != symbol:
                continue
            bad += thin_windows(by_symbol[symbol], a or build.START, r or END)
        if bad:
            first = min(bad)
            thin.append(f"{symbol}: {len(by_symbol[symbol])} filings since 2017; first failing 12 months starts "
                        f"{first[0]} with {first[1]} filings")
    return no_cik, thin


def session_bars(bars) -> dict[date, float]:
    out: dict[date, float] = defaultdict(float)
    for b in bars:
        out[b.date.astimezone(ET).date()] += float(b.volume or 0)
    return dict(out)


def session_bars(bars) -> tuple[dict[date, float], dict[date, int], set[date]]:
    """Per session: volume, bar count, and the sessions holding a bar with no volume."""
    vol: dict[date, float] = defaultdict(float)
    count: dict[date, int] = defaultdict(int)
    novol: set[date] = set()
    for b in bars:
        d = b.date.astimezone(ET).date()
        count[d] += 1
        if b.volume is None:
            novol.add(d)
        else:
            vol[d] += float(b.volume)
    return dict(vol), dict(count), novol


def accuracy(symbol: str, events: list[Event], bars, start: date, end: date):
    """(event, ratio, note) for each event whose reaction session is in the period. ratio is reaction-session
    volume over the mean of the 20 sessions before it, or None with a note saying which bars are incomplete."""
    vol, count, novol = session_bars(bars)
    cal = xc.get_calendar("XNYS")
    out = []
    for e in sorted((e for e in events if e.symbol == symbol), key=lambda e: e.accepted):
        if not start <= e.reaction_session <= end:
            continue
        sessions = cal.sessions_window(pd.Timestamp(e.reaction_session), -21)  # 20 prior + the reaction session
        days = [s.date() for s in sessions]
        problems = []
        for d in days:
            expected = int((cal.session_close(pd.Timestamp(d)) - cal.session_open(pd.Timestamp(d))) / pd.Timedelta(minutes=5))
            if d in novol:
                problems.append(f"{d} has a bar with no volume")
            elif count.get(d, 0) != expected:
                problems.append(f"{d} has {count.get(d, 0)} of {expected} bars")
        if problems:
            out.append((e, None, "incomplete bars: " + "; ".join(problems[:3])))
        else:
            out.append((e, vol[days[-1]] / mean(vol[d] for d in days[:-1]), ""))
    return out


def quarter_gaps(symbol: str, events: list[Event], start: date, end: date) -> list[str]:
    """Stretches inside the period longer than MAX_QUARTER_GAP with no filing: a quarterly report not found."""
    ds = sorted(e.accepted.date() for e in events if e.symbol == symbol)
    points = [d for d in ds if d <= start][-1:] + [d for d in ds if start < d < end]
    points = [max(p, start) for p in points[:1]] + points[1:] + [end]
    return [f"{symbol}: no filing from {a} to {b} ({(b - a).days} days)"
            for a, b in zip(points, points[1:]) if b - a > MAX_QUARTER_GAP]


def build_report() -> str:
    events, ciks = read_events(), member_ciks()
    no_cik, thin = coverage(ciks, events)
    symbols, start, end = load_pool()
    results, gaps = [], []
    for s in symbols:
        results += [(s, *r) for r in accuracy(s, events, load_bars(default_store(s)), start, end)]
        gaps += quarter_gaps(s, events, start, end)
    ratios = [r for _, _, r, _ in results if r is not None]
    rows = [f"| {s} | {e.accepted:%Y-%m-%d %H:%M} | {e.reaction_session} | "
            + (f"{r:.2f}x |" if r is not None else f"not measured: {note} |") for s, e, r, note in results]
    out = [f"# Earnings event calendar, SEC EDGAR 8-K Item 2.02 (#92)", "",
           f"Events: {len(events)} filings for {len({e.symbol for e in events})} of {len(ciks)} members.", "",
           f"## Members with no CIK ({len(no_cik)} of {len(ciks)})", "", *[f"- {x}" for x in no_cik], "",
           f"## Members with fewer than {MIN_FILINGS} filings in some 12 months of membership ({len(thin)})", "",
           *[f"- {x}" for x in thin], "",
           f"## Accuracy: strategy #1 pool, {start} to {end}", "",
           f"{len(rows)} filings with a reaction session in the period; {len(ratios)} measured against a 20-session "
           f"average, {sum(r > SURGE for r in ratios)} above {SURGE}x.", "",
           f"Stretches over {MAX_QUARTER_GAP.days} days with no Item 2.02 filing: {len(gaps)}. This catches a missing "
           "stretch only when no other Item 2.02 filing (such as a monthly or delivery release) sits inside it; "
           "there is no independent earnings record in the free data to check each quarter against.", "",
           *[f"- {x}" for x in gaps], "",
           "| Stock | Accepted (ET) | Reaction session | Volume vs 20-session average |", "|---|---|---|---|",
           *rows, ""]
    return "\n".join(out)


def main() -> None:
    REPORT.write_text(build_report())
    print(f"wrote {REPORT}")


if __name__ == "__main__":
    main()
