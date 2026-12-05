"""Fail-closed checks: refuse anything not positively identified as paper."""

PAPER_PORTS = {4002, 7497}  # IB Gateway / TWS paper defaults; anything else is refused
PAPER_PREFIX = "DU"


def require_paper_port(port: int) -> None:
    if port not in PAPER_PORTS:
        raise SystemExit(f"REFUSED: port {port} is not a paper-trading default {sorted(PAPER_PORTS)}")


def require_nonzero_client_id(client_id: int) -> None:
    # ib_async sends reqAutoOpenOrders (an order binding) when clientId is 0.
    if client_id == 0:
        raise SystemExit("REFUSED: client id 0 binds manual orders on connect; use another id")


def require_paper_accounts(accounts: list[str]) -> None:
    if not accounts:
        raise SystemExit("REFUSED: no accounts reported; cannot confirm paper trading")
    unknown = [a for a in accounts if not a.startswith(PAPER_PREFIX)]
    if unknown:
        raise SystemExit(f"REFUSED: {len(unknown)} account(s) not identifiable as paper")
