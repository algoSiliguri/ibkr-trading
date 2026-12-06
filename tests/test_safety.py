"""Financial safety: no order capability may exist in this repo during research.

Reads every repo .py file as a syntax tree, so comments, line breaks, import aliases, bindings and names spelled
from string or byte literals (joined with + or an f-string) can't hide an order API or a writable connection.

Limit: a static check can't follow deliberate disguise (eval, base64, chr() chains, aliasing getattr itself). That
is not a gap to close here: the account is paper, IB Gateway's Read-Only API setting is on, and a reviewer reads
any such code. This check stops order code arriving by accident or by habit.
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
    """The string a node spells: a constant, constants joined with +, or a constant f-string as Python formats it
    (so "place" + "Order" is caught)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        return node.value.decode("latin-1")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.FormattedValue):
        value = _text(node.value)
        spec = "" if node.format_spec is None else _text(node.format_spec)
        if value is None or spec is None:
            return None
        value = {ord("r"): repr, ord("a"): ascii}.get(node.conversion, str)(value)
        try:
            return format(value, spec)
        except ValueError:
            return None
    if isinstance(node, ast.JoinedStr):
        parts = [_text(v) for v in node.values]
        return None if None in parts else "".join(parts)
    return None


def _names(node) -> list[str]:
    """Every identifier or string a node holds: names, attributes, imports, bindings (including `except ... as`
    and `match` captures), string constants, and the string a +/f-string expression spells."""
    out = []
    for _, value in ast.iter_fields(node):
        for v in value if isinstance(value, list) else [value]:
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, bytes):
                out.append(v.decode("latin-1"))
    text = None if isinstance(node, ast.Constant) else _text(node)
    return out if text is None else out + [text]


def _is_getattr_connect(call: ast.Call) -> bool:
    f = call.func
    name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
    return (name == "getattr" and len(call.args) >= 2
            and _text(call.args[1]) in CONNECT)


def _read_only(call: ast.Call) -> bool:
    """readonly=True as a literal, and no **kwargs that could hide another value."""
    return (any(k.arg == "readonly" and isinstance(k.value, ast.Constant) and k.value.value is True
                for k in call.keywords) and all(k.arg is not None for k in call.keywords))


def _connections(tree) -> list[tuple[int, str]]:
    """Each broker connection that isn't provably read-only: a connect/connectAsync call without readonly=True, or
    a reference to the method that isn't called on the spot (an alias or getattr would hide the call)."""
    out, called = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if (isinstance(f, ast.Attribute) and f.attr in CONNECT) or (isinstance(f, ast.Name) and f.id in CONNECT):
                called.add(id(f))
                if not _read_only(node):
                    out.append((node.lineno, "connection without readonly=True"))
            if _is_getattr_connect(node):
                out.append((node.lineno, "connection method taken by getattr, so readonly=True can't be checked"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in CONNECT and id(node) not in called:
            out.append((node.lineno, "connection method referenced without a call, so readonly=True can't be checked"))
    return out


def violations(source: str | bytes, name: str = "<source>") -> list[str]:
    """Each place in `source` that names an order API or opens a broker connection that isn't read-only."""
    try:
        tree = ast.parse(source, name)
    except SyntaxError as e:
        return [f"{name}:{e.lineno}: does not parse, so it can't be checked"]
    out = {f"{name}:{getattr(node, 'lineno', '?')}: order API"
           for node in ast.walk(tree) if any(BANNED.search(n) for n in _names(node))}
    out |= {f"{name}:{line}: {why}" for line, why in _connections(tree)}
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
    "try:\n    pass\nexcept Exception as placeOrder:\n    pass",
    "match x:\n    case placeOrder:\n        pass",
    "getattr(ib, f'{\"plac\":.4}eOrder')(c, o)",
    "global cancelOrder",
    "getattr(ib, b'placeOrder'.decode())(c, o)",
    "getattr(ib, (b'place' + b'Order').decode())(c, o)",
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
    "ib.connect('127.0.0.1', 4002, readonly=True, **opts)",
])
def test_connection_that_is_not_read_only_is_caught(source):
    assert any("readonly" in v for v in violations(source))


@pytest.mark.parametrize("source", [
    "open_session = ib.connectAsync\nopen_session('127.0.0.1', 4002)",
    "getattr(ib, 'connect')('127.0.0.1', 4002)",
    "getattr(ib, 'connect' + 'Async')('127.0.0.1', 4002)",
    "builtins.getattr(ib, 'connect')('127.0.0.1', 4002)",
])
def test_connection_hidden_behind_an_alias_is_caught(source):
    assert any("can't be checked" in v for v in violations(source))


@pytest.mark.parametrize("source", [
    "ib.connect('127.0.0.1', 4002, clientId=1, readonly=True)",
    "ib.connect('127.0.0.1', 4002,\n    clientId=1,\n    readonly=True, timeout=10)",
    "async def f():\n    await ib.connectAsync('127.0.0.1', 4002, readonly=True)",
    "s.connect_ex(('127.0.0.1', 4002))",
    "monkeypatch.setattr(IB, 'connect', fake)",
    "ib.disconnect()",
    "x = 'an order was placed'",
    "x = f\"place{'Order':>6}\"",
])
def test_clean_code_passes(source):
    assert violations(source) == []


def test_file_with_a_byte_order_mark_is_read_as_python_reads_it():
    assert violations("\ufeffx = 1\n".encode()) == []
    assert violations("\ufeffib.placeOrder(c, o)\n".encode()) == ["<source>:1: order API"]


def test_unparseable_file_fails():
    assert violations("def (:", "bad.py") == ["bad.py:1: does not parse, so it can't be checked"]


def test_no_order_api_or_writable_connection_anywhere():
    hits = [v for p in source_files() for v in violations(p.read_bytes(), str(p.relative_to(ROOT)))]
    assert not hits, "Order APIs and writable broker connections are banned during research (AGENTS.md):\n" + "\n".join(hits)


def test_repo_scan_covers_the_broker_code():
    scanned = {p.relative_to(ROOT).as_posix() for p in source_files()}
    assert {"barstore/ib_source.py", "discovery/probe_ibkr.py"} <= scanned
