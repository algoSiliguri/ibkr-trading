"""Fail-closed checks: refuse anything not positively identified as paper."""

LIVE_PORTS = {4001, 7496}  # IB Gateway / TWS live defaults
PAPER_PREFIX = "DU"


def require_paper_port(port: int) -> None:
    if port in LIVE_PORTS:
        raise SystemExit(f"REFUSED: port {port} is a live-trading default; use the paper port")


def require_paper_accounts(accounts: list[str]) -> None:
    if not accounts:
        raise SystemExit("REFUSED: no accounts reported; cannot confirm paper trading")
    unknown = [a for a in accounts if not a.startswith(PAPER_PREFIX)]
    if unknown:
        raise SystemExit(f"REFUSED: {len(unknown)} account(s) not identifiable as paper")
