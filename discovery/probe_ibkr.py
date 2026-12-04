"""Read-only probe: what historical bars can this IBKR login actually return?

Usage (IB Gateway logged in, API enabled, Read-Only API ticked):
    uv run python discovery/probe_ibkr.py --symbol AAPL --port 4002

Prints a markdown report. Makes no orders and changes no settings.
"""

import argparse
import time
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ib_async import IB, StartupFetch, Stock

ET = ZoneInfo("America/New_York")
EXPECTED = {"5 mins": 78, "1 min": 390}  # full regular session; half-days are fewer
AGES_DAYS = [1, 7, 30, 90, 180, 365, 730, 1095, 1825]


def session_counts(bars) -> Counter:
    counts: Counter = Counter()
    for b in bars:
        ts = b.date if isinstance(b.date, datetime) else datetime.combine(b.date, datetime.min.time())
        if ts.tzinfo is None:
            raise ValueError(f"naive bar timestamp {ts!r}: refusing to guess timezone")
        counts[ts.astimezone(ET).date()] += 1
    return counts


def probe(symbol: str, port: int, client_id: int) -> None:
    ib = IB()
    errors: list[tuple] = []
    ib.errorEvent += lambda *a: errors.append(a[:3])
    ib.connect("127.0.0.1", port, clientId=client_id, readonly=True, timeout=10,
               fetchFields=StartupFetch(0))
    try:
        accounts = ib.managedAccounts()
        kinds = sorted({"paper" if a.startswith("DU") else "live" for a in accounts})
        print(f"# IBKR probe {symbol} ({datetime.now(ET):%Y-%m-%d %H:%M} ET)\n")
        print(f"- server version: {ib.client.serverVersion()}; accounts: {len(accounts)} ({', '.join(kinds)})")

        [contract] = ib.qualifyContracts(Stock(symbol, "SMART", "USD"))
        if contract is None:
            print("- contract did not qualify"); return
        print(f"- contract: {contract.symbol} conId={contract.conId} primary={contract.primaryExchange}")

        head = ib.reqHeadTimeStamp(contract, "TRADES", useRTH=True, formatDate=2)
        print(f"- earliest TRADES data (head timestamp): {head}\n")

        for bar_size in EXPECTED:
            print(f"## {bar_size} TRADES, regular hours\n")
            print("| age | window end | sessions | bars/session | flagged | error |")
            print("|---|---|---|---|---|---|")
            for age in AGES_DAYS:
                end = date.today() - timedelta(days=age)
                before = len(errors)
                bars = ib.reqHistoricalData(
                    contract, endDateTime=f"{end:%Y%m%d} 23:59:59 US/Eastern",
                    durationStr="5 D", barSizeSetting=bar_size, whatToShow="TRADES",
                    useRTH=True, formatDate=2, timeout=60)
                counts = session_counts(bars)
                flagged = {str(d): n for d, n in counts.items() if n != EXPECTED[bar_size]}
                err = "; ".join(f"{c}: {s[:80]}" for _, c, s in errors[before:]) or ""
                per = ",".join(str(n) for _, n in sorted(counts.items())) or "0"
                print(f"| {age}d | {end} | {len(counts)} | {per} | {flagged or ''} | {err} |")
                time.sleep(3)  # stay well inside historical-data pacing limits
            print()

        other = [e for e in errors if e[1] not in (2104, 2106, 2107, 2108, 2158)]
        print("## All non-informational messages\n")
        for req, code, msg in other or [("-", "-", "none")]:
            print(f"- req {req}: {code} {msg}")
    finally:
        ib.disconnect()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=17)
    a = p.parse_args()
    probe(a.symbol, a.port, a.client_id)
