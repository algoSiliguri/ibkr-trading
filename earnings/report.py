"""Coverage and accuracy report for earnings/events.csv, from committed data and the stored bars (no network).

    uv run python -m earnings.report      # writes docs/reports/92-earnings-calendar.md

Coverage: members with no CIK, and members with fewer than 3 Item 2.02 filings in some 12 months of their
membership. Accuracy: the 10 strategy #1 pool stocks against their stored 5-minute bars.
Nothing is filled in; a gap is listed with its reason.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import mean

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
            thin.append(f"{symbol}: {len(by_symbol[symbol])} filings since 2017; {len(bad)} thin window starts, "
                        f"first {first[0]} with {first[1]} filings")
    return no_cik, thin


def daily_volume(bars) -> dict[date, float]:
    out: dict[date, float] = defaultdict(float)
    for b in bars:
        out[b.date.astimezone(ET).date()] += float(b.volume or 0)
    return dict(out)


def accuracy(symbol: str, events: list[Event], bars, start: date, end: date) -> list[str]:
    """Per event whose reaction session is in the stored period: volume versus the mean of the 20 sessions
    before it, and the gaps between consecutive filings above MAX_QUARTER_GAP (a missing quarterly report)."""
    vol = daily_volume(bars)
    days = sorted(vol)
    mine = sorted((e for e in events if e.symbol == symbol), key=lambda e: e.accepted)
    lines = []
    in_period = [e for e in mine if start <= e.reaction_session <= end]
    for e in in_period:
        i = days.index(e.reaction_session) if e.reaction_session in vol else None
        if i is None:
            lines.append(f"| {symbol} | {e.accepted:%Y-%m-%d %H:%M} | {e.reaction_session} | no bars that session | | |")
        elif i < 20:
            lines.append(f"| {symbol} | {e.accepted:%Y-%m-%d %H:%M} | {e.reaction_session} | fewer than 20 prior sessions | | |")
        else:
            avg = mean(vol[d] for d in days[i - 20:i])
            lines.append(f"| {symbol} | {e.accepted:%Y-%m-%d %H:%M} | {e.reaction_session} | {vol[e.reaction_session]:,.0f} "
                         f"| {avg:,.0f} | {vol[e.reaction_session] / avg:.2f}x |")
    return lines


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
    rows, gaps, ratios = [], [], []
    for s in symbols:
        rows += accuracy(s, events, load_bars(default_store(s)), start, end)
        gaps += quarter_gaps(s, events, start, end)
    for r in rows:
        if r.endswith("x |"):
            ratios.append(float(r.split("|")[-2].strip().rstrip("x")))
    out = [f"# Earnings event calendar, SEC EDGAR 8-K Item 2.02 (#92)", "",
           f"Events: {len(events)} filings for {len({e.symbol for e in events})} of {len(ciks)} members.", "",
           f"## Members with no CIK ({len(no_cik)} of {len(ciks)})", "", *[f"- {x}" for x in no_cik], "",
           f"## Members with fewer than {MIN_FILINGS} filings in some 12 months of membership ({len(thin)})", "",
           *[f"- {x}" for x in thin], "",
           f"## Accuracy: strategy #1 pool, {start} to {end}", "",
           f"{len(rows)} filings with a reaction session in the period; {len(ratios)} measured against a 20-session "
           f"average, {sum(r > SURGE for r in ratios)} above {SURGE}x.", "",
           f"Quarterly reports not found (no filing for more than {MAX_QUARTER_GAP.days} days): {len(gaps)}", "",
           *[f"- {x}" for x in gaps], "",
           "| Stock | Accepted (ET) | Reaction session | Volume | 20-session average | Ratio |", "|---|---|---|---|---|---|",
           *rows, ""]
    return "\n".join(out)


def main() -> None:
    REPORT.write_text(build_report())
    print(f"wrote {REPORT}")


if __name__ == "__main__":
    main()
