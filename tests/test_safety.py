"""Financial safety: no order capability may exist in this repo during research."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BANNED = re.compile(
    r"\b(placeOrder|cancelOrder|reqGlobalCancel|bracketOrder|whatIfOrder|"
    r"MarketOrder|LimitOrder|StopOrder|StopLimitOrder|oneCancelsAll)\b"
)
SKIP = {".venv", ".git", "node_modules"}


def source_files():
    for path in ROOT.rglob("*.py"):
        if SKIP.isdisjoint(path.parts) and path != Path(__file__).resolve():
            yield path


def test_no_order_api_anywhere():
    hits = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()}"
        for p in source_files()
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if BANNED.search(line)
    ]
    assert not hits, "Order APIs are banned during research (see AGENTS.md):\n" + "\n".join(hits)


def test_broker_connections_are_read_only():
    offenders = [
        str(p.relative_to(ROOT))
        for p in source_files()
        for line in p.read_text().splitlines()
        if ".connect(" in line and "readonly=True" not in line
    ]
    assert not offenders, f"IB connections must pass readonly=True: {offenders}"
