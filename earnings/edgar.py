"""Earnings event calendar: every 8-K filing with Item 2.02 for each point-in-time S&P 500 member.

    uv run python -m earnings.edgar            # fetches data.sec.gov, writes earnings/events.csv
    uv run python -m earnings.report           # coverage + accuracy report, no network

Only data.sec.gov is used (submissions API, plus the older-filings pages it points to), with a generic client name,
sequentially and at most 8 requests a second (SEC's limit is 10). A refusal (403/429) stops the run; nothing is
retried around it. CIKs come from the committed constituents table (Wikipedia, today's members); a member with no
CIK there is listed in the report as such, never guessed. Nothing is filled in.

An event keeps the filing's acceptance time, so a backtest can use only filings accepted before a given time.
"""

import csv
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xc

from membership import build

HERE = Path(__file__).parent
EVENTS = HERE / "events.csv"
ET = ZoneInfo("America/New_York")
USER_AGENT = "ibkr-research-client"
BASE = "https://data.sec.gov/submissions/"
MIN_INTERVAL = 0.125  # 8 requests a second
KEEP_FROM = date(2017, 1, 1)  # strategy 2 looks back 392 days from the first signal day (2019-01-02)
OPEN = dtime(9, 30)
_CAL = xc.get_calendar("XNYS")


class SECRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class Event:
    symbol: str
    cik: str
    accession: str
    filing_date: date
    accepted: datetime  # tz-aware, America/New_York
    reaction_session: date
    items: str


def reaction_session(accepted: datetime) -> date:
    """The session that reacts to a filing: the same session if accepted before 09:30 on a session day,
    otherwise the next session."""
    if accepted.tzinfo is None:
        raise ValueError("naive acceptance time")
    accepted = accepted.astimezone(ET)
    day = accepted.date()
    if _CAL.is_session(day) and accepted.time() < OPEN:
        return day
    return _CAL.date_to_session(day + timedelta(days=1), direction="next").date()


def parse_accepted(text: str) -> datetime:
    """EDGAR gives acceptanceDateTime in UTC ('2026-12-03T23:35:15.000Z'); return it in New York time."""
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if t.utcoffset() is None:  # astimezone would read it in this machine's zone
        raise ValueError(f"acceptance time without a UTC offset: {text!r}")
    return t.astimezone(ET)


def parse_filings(block: dict, symbol: str, cik: str, problems: list[str] | None = None) -> list[Event]:
    """Events from one filings block (the 'recent' block or an older-filings page): form 8-K whose items include
    2.02. A filing with no usable acceptance time is listed in problems, not dated by guess."""
    out = []
    for i, form in enumerate(block["form"]):
        if date.fromisoformat(block["filingDate"][i]) < KEEP_FROM:
            continue
        if form != "8-K" or "2.02" not in [x.strip() for x in block["items"][i].split(",")]:
            continue
        acc, text = block["accessionNumber"][i], block["acceptanceDateTime"][i]
        try:
            accepted = parse_accepted(text)
        except ValueError:
            if problems is not None:
                problems.append(f"{symbol} {acc}: no usable acceptance time {text!r}")
            continue
        out.append(Event(symbol, cik, acc, date.fromisoformat(block["filingDate"][i]), accepted,
                         reaction_session(accepted), block["items"][i]))
    return out


class Client:
    def __init__(self, opener=None):
        self._open = opener or self._http
        self._last = 0.0

    @staticmethod
    def _http(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise SECRefused(f"SEC refused {url}: HTTP {e.code}") from e
            raise

    def get(self, name: str) -> dict:
        wait = MIN_INTERVAL - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        raw = self._open(BASE + name)
        if raw.lstrip()[:1] == b"<":  # an HTML block page, not JSON
            raise SECRefused(f"SEC answered {name} with a web page, not data")
        return json.loads(raw)


def fetch_company(client: Client, symbol: str, cik: str, problems: list[str] | None = None) -> list[Event]:
    sub = client.get(f"CIK{cik}.json")
    events = parse_filings(sub["filings"]["recent"], symbol, cik, problems)
    for page in sub["filings"].get("files", []):
        if date.fromisoformat(page["filingTo"]) >= KEEP_FROM:
            events += parse_filings(client.get(page["name"]), symbol, cik, problems)
    return sorted(events, key=lambda e: e.accepted)


def member_ciks() -> dict[str, str | None]:
    """symbol -> 10-digit CIK from the committed constituents table; None when the table has none."""
    by_symbol = {}
    with open(build.SOURCE / "constituents.csv", newline="") as f:
        rows = [r for r in csv.reader(f) if not r[0].startswith("#")]
    head = next(i for i, r in enumerate(rows) if r and r[0] == "Symbol")
    cik_col = rows[head].index("CIK")
    for r in rows[head + 1:]:
        by_symbol[r[0]] = r[cik_col].zfill(10)
    renames = build.load_ticker_changes()
    for old, new in renames.items():
        if new in by_symbol:
            by_symbol.setdefault(old, by_symbol[new])
    members = sorted({s for s, _, _ in build.read()})
    return {s: by_symbol.get(s) for s in members}


def write_events(events: list[Event], path: Path = EVENTS) -> None:
    with open(path, "w", newline="") as f:
        f.write(f"# Item 2.02 8-K filings, from data.sec.gov submissions, fetched {datetime.now(ET).date()}.\n")
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["symbol", "cik", "accession", "filing_date", "accepted", "reaction_session", "items"])
        for e in sorted(events, key=lambda e: (e.symbol, e.accepted)):
            w.writerow([e.symbol, e.cik, e.accession, e.filing_date, e.accepted.isoformat(), e.reaction_session, e.items])


def read_events(path: Path = EVENTS) -> list[Event]:
    with open(path, newline="") as f:
        rows = csv.DictReader(line for line in f if not line.startswith("#"))
        out = [Event(r["symbol"], r["cik"], r["accession"], date.fromisoformat(r["filing_date"]),
                     datetime.fromisoformat(r["accepted"]), date.fromisoformat(r["reaction_session"]), r["items"])
               for r in rows]
    bad = [e.accession for e in out if e.accepted.utcoffset() is None]
    if bad:
        raise ValueError(f"events without a UTC offset: {bad[:5]}")
    return out


def main() -> int:
    ciks = member_ciks()
    client, events, problems, by_cik = Client(), [], [], {}
    for n, (symbol, cik) in enumerate(ciks.items(), 1):
        if cik is None:
            continue
        if cik not in by_cik:  # share classes of one company share a filing history
            by_cik[cik] = fetch_company(client, symbol, cik, problems)
        events += [Event(symbol, *(getattr(e, f) for f in ("cik", "accession", "filing_date", "accepted",
                   "reaction_session", "items"))) for e in by_cik[cik]]
        print(f"{n}/{len(ciks)} {symbol} {len(by_cik[cik])}", file=sys.stderr)
    write_events(events)
    for p in problems:
        print("PROBLEM", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
