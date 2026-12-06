"""Financial safety: no order capability may exist in this repo during research.

Reads every repo .py file as a syntax tree, so comments, line breaks, aliases and string tricks can't hide a call.
"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BANNED = re.compile(
    r"\b(placeOrder|cancelOrder|reqGlobalCancel|bracketOrder|whatIfOrder|"
    r"MarketOrder|LimitOrder|StopOrder|StopLimitOrder|oneCancelsAll)\b"
)
CONNECT = {"connect", "connectAsync"}
SKIP = {".venv", ".git", "node_modules"}


def source_files():
    for path in ROOT.rglob("*.py"):
        if SKIP.isdisjoint(path.parts) and path != Path(__file__).resolve():
            yield path


def _text(node) -> str | None:
    """The string a node spells: a constant, or constants joined with + or an f-string (so "place" + "Order" is
    caught)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.FormattedValue):
        return _text(node.value)
    if isinstance(node, ast.JoinedStr):
        parts = [_text(v) for v in node.values]
        return None if None in parts else "".join(parts)
    return None


def _names(node) -> list[str]:
    """Every identifier or string a node introduces or refers to."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.alias):
        return [node.name, node.asname or ""]
    if isinstance(node, ast.ImportFrom):
        return [node.module or ""]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.keyword):
        return [node.arg or ""]
    text = _text(node)
    return [] if text is None else [text]


def _is_connect(call: ast.Call) -> bool:
    f = call.func
    return (isinstance(f, ast.Attribute) and f.attr in CONNECT) or (isinstance(f, ast.Name) and f.id in CONNECT)


def _read_only(call: ast.Call) -> bool:
    return any(k.arg == "readonly" and isinstance(k.value, ast.Constant) and k.value.value is True
               for k in call.keywords)


def violations(source: str, name: str = "<source>") -> list[str]:
    """Each place in `source` that names an order API or opens a broker connection that isn't read-only."""
    try:
        tree = ast.parse(source, name)
    except SyntaxError as e:
        return [f"{name}:{e.lineno}: does not parse, so it can't be checked"]
    out = set()
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if any(BANNED.search(n) for n in _names(node)):
            out.add(f"{name}:{line}: order API")
        if isinstance(node, ast.Call) and _is_connect(node) and not _read_only(node):
            out.add(f"{name}:{line}: connection without readonly=True")
    return sorted(out)


@pytest.mark.parametrize("source", [
    "ib.placeOrder(contract, order)",
    "from ib_async import MarketOrder",
    "from ib_async import MarketOrder as M",
    "import ib_async.order.LimitOrder",
    "getattr(ib, 'cancelOrder')(o)",
    "getattr(ib, 'place' + 'Order')(c, o)",
    "getattr(ib, f'reqGlobal{\"Cancel\"}')()",
    "def bracketOrder(): pass",
    "o = StopLimitOrder('BUY', 1, 1, 1)",
    "ib.whatIfOrder(c, o)",
    "ib.oneCancelsAll([], 'g', 1)",
])
def test_order_api_in_any_form_is_caught(source):
    assert any("order API" in v for v in violations(source))


@pytest.mark.parametrize("source", [
    "ib.connect('127.0.0.1', 4002, clientId=1)",
    "ib.connect('127.0.0.1', 4002, clientId=1, readonly=False)  # readonly=True",
    "ib.connect('127.0.0.1', 4002,\n    clientId=1,\n    readonly=False)",
    "async def f():\n    await ib.connectAsync('127.0.0.1', 4002, clientId=1)",
    "ib.connectAsync('127.0.0.1', 4002, readonly=ro)",
    "ib.connect('127.0.0.1', 4002, **opts)",
    "connect('127.0.0.1', 4002)",
])
def test_connection_that_is_not_read_only_is_caught(source):
    assert any("readonly" in v for v in violations(source))


@pytest.mark.parametrize("source", [
    "ib.connect('127.0.0.1', 4002, clientId=1, readonly=True)",
    "ib.connect('127.0.0.1', 4002,\n    clientId=1,\n    readonly=True, timeout=10)",
    "async def f():\n    await ib.connectAsync('127.0.0.1', 4002, readonly=True, **opts)",
    "s.connect_ex(('127.0.0.1', 4002))",
    "monkeypatch.setattr(IB, 'connect', fake)",
    "ib.disconnect()",
    "x = 'an order was placed'",
])
def test_clean_code_passes(source):
    assert violations(source) == []


def test_unparseable_file_fails():
    assert violations("def (:", "bad.py") == ["bad.py:1: does not parse, so it can't be checked"]


def test_no_order_api_or_writable_connection_anywhere():
    hits = [v for p in source_files() for v in violations(p.read_text(), str(p.relative_to(ROOT)))]
    assert not hits, "Order APIs and writable broker connections are banned during research (AGENTS.md):\n" + "\n".join(hits)


def test_repo_scan_covers_the_broker_code():
    scanned = {p.relative_to(ROOT).as_posix() for p in source_files()}
    assert {"barstore/ib_source.py", "discovery/probe_ibkr.py"} <= scanned
