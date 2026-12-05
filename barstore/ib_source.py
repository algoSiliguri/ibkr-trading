"""Read-only IB Gateway source on localhost.

Refuses non-paper ports and client id 0 before connecting, and non-paper
accounts right after the handshake, before any data method is reachable.
"""

from datetime import datetime

from ib_async import IB, BarData, StartupFetch, Stock

from barstore.bars import Bar
from barstore.guards import require_nonzero_client_id, require_paper_accounts, require_paper_port


def to_bar(b: BarData) -> Bar:
    return Bar(b.date, b.open, b.high, b.low, b.close, b.volume, b.average, b.barCount)


class IBSource:
    def __init__(self, port: int = 4002, client_id: int = 18):
        require_paper_port(port)
        require_nonzero_client_id(client_id)
        self.port = port
        self.errors: list[str] = []
        self.ib = IB()
        # reqId -1 is connection/farm status, not an error on a request.
        self.ib.errorEvent += lambda req_id, code, msg, *_: req_id > 0 and self.errors.append(f"{code}: {msg}")
        self.ib.connect("127.0.0.1", port, clientId=client_id, readonly=True, timeout=10, fetchFields=StartupFetch(0))
        try:
            require_paper_accounts(self.ib.managedAccounts())
        except SystemExit:
            self.ib.disconnect()
            raise

    def accounts(self) -> list[str]:
        return self.ib.managedAccounts()

    def fetch_bars(self, symbol: str, duration: str, bar_size: str, end: datetime | None = None) -> list[Bar]:
        [contract] = self.ib.qualifyContracts(Stock(symbol, "SMART", "USD"))
        if contract is None:
            raise SystemExit(f"contract {symbol} did not qualify")
        raw = self.ib.reqHistoricalData(
            contract, endDateTime=end or "", durationStr=duration, barSizeSetting=bar_size,
            whatToShow="TRADES", useRTH=True, formatDate=2, timeout=60)
        return [to_bar(b) for b in raw]

    def close(self) -> None:
        self.ib.disconnect()
