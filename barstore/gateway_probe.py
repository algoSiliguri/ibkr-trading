"""Gateway health probe: does IB Gateway answer a history request? An open port is not enough.

Read-only, paper port, a client ID no run uses. Exit 0 and print "ok" when 1 day of SPY daily bars arrives within
30 s; otherwise exit 1 and print why. Run by the dispatcher (`uv run python -m barstore.gateway_probe`).
"""

import argparse
import sys

from barstore.ib_source import IBSource

PROBE_CLIENT_ID = 97  # runs use 17-20; the dispatcher's probe owns this one
TIMEOUT_S = 30


def probe(port: int = 4002, client_id: int = PROBE_CLIENT_ID) -> str:
    """Return "ok" or raise with the reason."""
    from ib_async import Stock
    src = IBSource(port, client_id)  # refuses non-paper ports/accounts; connects readonly=True
    try:
        contract = Stock("SPY", "SMART", "USD")
        raw = src.ib.reqHistoricalData(contract, endDateTime="", durationStr="1 D", barSizeSetting="1 day",
                                       whatToShow="TRADES", useRTH=True, formatDate=2, timeout=TIMEOUT_S)
        if not raw:
            raise RuntimeError(f"no SPY bars within {TIMEOUT_S}s: {src.errors[-1:] or 'no error reported'}")
        return "ok"
    finally:
        src.ib.disconnect()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=4002)
    a = p.parse_args()
    try:
        print(probe(a.port))
        return 0
    except BaseException as e:  # SystemExit from guards included: any failure means unhealthy
        print(f"unhealthy: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
