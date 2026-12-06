"""Read-only IB Gateway source on localhost.

Refuses non-paper ports and client id 0 before connecting, and non-paper
accounts right after the handshake, before any data method is reachable.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ib_async import IB, BarData, StartupFetch, Stock

from barstore.bars import Bar
from barstore.guards import require_nonzero_client_id, require_paper_accounts, require_paper_port

ET = ZoneInfo("America/New_York")


def to_bar(b: BarData) -> Bar:
    return Bar(b.date, b.open, b.high, b.low, b.close, b.volume, b.average, b.barCount)


class IBSource:
    def __init__(self, port: int = 4002, client_id: int = 18):
        require_paper_port(port)
        require_nonzero_client_id(client_id)
        self.port = port
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._contracts: dict[str, Stock] = {}
        self.con_ids: dict[str, int] = {}  # symbol -> vetted contract id; used instead of a fresh ticker lookup
        self.ib = IB()
        self.ib.errorEvent += self._on_error
        # A timed-out request returns no bars and no errorEvent; record it so it isn't read as "no data".
        self.ib.requestTimeoutEvent += lambda r: self.errors.append(
            f"timeout: {r.name} got no answer within {r.timeout}s")
        self.ib.connect("127.0.0.1", port, clientId=client_id, readonly=True, timeout=10, fetchFields=StartupFetch(0))
        try:
            require_paper_accounts(self.ib.managedAccounts())
        except SystemExit:
            self.ib.disconnect()
            raise

    def _on_error(self, req_id: int, code: int, msg: str, *_) -> None:
        if req_id <= 0:
            return  # connection and data-farm status, not about a request
        # 2100-2199 are IBKR warnings (e.g. 2188 seen on every free-data request); the request still ran.
        (self.warnings if 2100 <= code <= 2199 else self.errors).append(f"{code}: {msg}")

    def accounts(self) -> list[str]:
        return self.ib.managedAccounts()

    def qualify(self, symbol: str) -> None:
        if symbol not in self._contracts:
            # IBKR writes BRK.B as "BRK B"
            wanted = Stock(conId=self.con_ids[symbol], exchange="SMART") if symbol in self.con_ids \
                else Stock(symbol.replace(".", " "), "SMART", "USD")
            from barstore.daily import ContractUnavailable
            before = len(self.errors)
            got = self.ib.qualifyContracts(wanted)  # drops contracts it could not qualify, reporting error 200
            if len(got) != 1 or got[0] is None:
                raise ContractUnavailable(f"contract {symbol} did not qualify", self.errors[before:])
            self._contracts[symbol] = got[0]

    def fetch_bars(self, symbol: str, duration: str, bar_size: str, end: datetime | None = None) -> list[Bar]:
        self.qualify(symbol)  # no-op after the first call
        contract = self._contracts[symbol]
        raw = self.ib.reqHistoricalData(
            contract, endDateTime=end or "", durationStr=duration, barSizeSetting=bar_size,
            whatToShow="TRADES", useRTH=True, formatDate=2, timeout=60)
        return [to_bar(b) for b in raw]

    def fetch_daily(self, symbol: str, start: date, end: date):
        """Daily RTH TRADES bars with start <= session <= end, as IBKR returned them (nothing filled)."""
        from pool.select import Daily
        self.qualify(symbol)
        raw = self.ib.reqHistoricalData(
            self._contracts[symbol], endDateTime=datetime.combine(end + timedelta(days=1), time(0), ET), durationStr="3 Y",
            barSizeSetting="1 day", whatToShow="TRADES", useRTH=True, formatDate=1, timeout=60)
        days = [(b.date if type(b.date) is date else b.date.date(), b) for b in raw]
        return [Daily(d, b.close, b.volume) for d, b in days if start <= d <= end]

    def fetch_daily_bars(self, symbol: str, what: str, start: date, end: date):
        """Daily RTH bars (`what`: TRADES or ADJUSTED_LAST) with start <= session <= end, as IBKR returned them."""
        from barstore.daily import DailyBar
        self.qualify(symbol)
        # ADJUSTED_LAST refuses an end date (error 321): it always ends now, so the span runs from `start` to today.
        last = date.today() if what == "ADJUSTED_LAST" else end
        days = (last - start).days + 2
        duration = f"{days} D" if days <= 365 else f"{-(-days // 365)} Y"
        raw = self.ib.reqHistoricalData(
            self._contracts[symbol], endDateTime="" if what == "ADJUSTED_LAST" else datetime.combine(end + timedelta(days=1), time(0), ET),
            durationStr=duration, barSizeSetting="1 day", whatToShow=what, useRTH=True, formatDate=1, timeout=60)
        out = []
        for b in raw:
            d = b.date if type(b.date) is date else b.date.date()
            if start <= d <= end:
                out.append(DailyBar(d, b.open, b.high, b.low, b.close, b.volume))
        return out

    def close(self) -> None:
        self.ib.disconnect()
