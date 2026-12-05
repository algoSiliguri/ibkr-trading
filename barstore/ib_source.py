"""Read-only IB Gateway source. Refuses live ports before connecting."""

from datetime import datetime, timezone

from ib_async import IB, StartupFetch, Stock

from barstore.bars import Bar
from barstore.guards import require_paper_port


class IBSource:
    def __init__(self, port: int = 4002, client_id: int = 18, host: str = "127.0.0.1"):
        require_paper_port(port)  # before connecting
        self.port = port
        self.ib = IB()
        self.ib.connect(host, port, clientId=client_id, readonly=True, timeout=10, fetchFields=StartupFetch(0))

    def accounts(self) -> list[str]:
        return self.ib.managedAccounts()

    def fetch_bars(self, symbol: str, duration: str, bar_size: str) -> list[Bar]:
        [contract] = self.ib.qualifyContracts(Stock(symbol, "SMART", "USD"))
        if contract is None:
            raise SystemExit(f"contract {symbol} did not qualify")
        raw = self.ib.reqHistoricalData(
            contract, endDateTime="", durationStr=duration, barSizeSetting=bar_size,
            whatToShow="TRADES", useRTH=True, formatDate=2, timeout=60)
        return [Bar(b.date, b.open, b.high, b.low, b.close, float(b.volume), b.average, b.barCount) for b in raw]

    def close(self) -> None:
        self.ib.disconnect()
