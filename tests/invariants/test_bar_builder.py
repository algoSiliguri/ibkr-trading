"""Bar fixtures come from one builder that refuses bars that cannot exist (#120).

AC2: each impossible input is refused. AC3: no test module builds a `Bar` or `DailyBar` any other way (read from
the syntax tree; a violation names file and line). The builder itself is the only module that may call the
constructors; `defective_bar` is the explicit way to build a bar real data can carry but the builder refuses.
"""

import ast
import pathlib
from datetime import date, datetime, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from tests.invariants.bar_builder import ImpossibleBar, defective_bar, make_bar, make_daily_bar

ET = ZoneInfo("America/New_York")
T = datetime(2025, 11, 24, 9, 30, tzinfo=ET)
CONSTRUCTORS = {"Bar", "DailyBar"}
TESTS = pathlib.Path(__file__).resolve().parents[1]


def test_a_consistent_bar_is_built():
    b = make_bar(T, D(10), D(12), D(9), D(11))
    assert (b.open, b.high, b.low, b.close, b.date) == (D(10), D(12), D(9), D(11), T)


@pytest.mark.parametrize("o, h, low, c, volume", [
    (D(10), D(10), D(9), D(11), D(1)),     # high below close
    (D(11), D(10), D(9), D(10), D(1)),     # high below open
    (D(10), D(12), D(10.5), D(11), D(1)),  # low above open
    (D(11), D(12), D(10.5), D(10), D(1)),  # low above close
    (D(10), D(12), D(9), D(11), D(-1)),    # negative volume
    (D(10), D(12), D(9), None, D(1)),      # a price missing
])
def test_impossible_prices_or_volume_are_refused(o, h, low, c, volume):
    with pytest.raises(ImpossibleBar):
        make_bar(T, o, h, low, c, volume)


def test_a_naive_timestamp_is_refused():
    with pytest.raises(ImpossibleBar, match="naive"):
        make_bar(datetime(2025, 11, 24, 9, 30), D(1), D(1), D(1), D(1))


def test_a_non_new_york_timestamp_is_refused():
    with pytest.raises(ImpossibleBar, match="New_York"):
        make_bar(datetime(2025, 11, 24, 14, 30, tzinfo=timezone.utc), D(1), D(1), D(1), D(1))


def test_a_same_offset_non_new_york_zone_is_refused():
    with pytest.raises(ImpossibleBar, match="New_York"):  # Bogota is UTC-5 in November, like New York
        make_bar(datetime(2025, 11, 24, 9, 30, tzinfo=ZoneInfo("America/Bogota")), D(1), D(1), D(1), D(1))


def test_the_daily_builder_refuses_impossible_bars_too():
    with pytest.raises(ImpossibleBar):
        make_daily_bar(date(2025, 11, 24), D(10), D(9), D(8), D(9))
    with pytest.raises(ImpossibleBar):
        make_daily_bar(date(2025, 11, 24), D(10), D(12), D(9), D(11), D(-5))


def test_defective_bar_is_the_explicit_way_to_build_one():
    assert defective_bar(T, D(10), D(9), D(8), D(9)).high == D(9)


def violations(source: str) -> list[int]:
    """Line numbers where `source` calls a bar constructor (also under an import alias) or a `replace` that sets a
    bar field, which rebuilds a bar without checking it."""
    tree = ast.parse(source)
    names = set(CONSTRUCTORS) | {"replace"}
    bar_fields = {"date", "open", "high", "low", "close", "volume", "average", "barCount"}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom | ast.Import):
            names |= {a.asname for a in n.names if a.asname and a.name in names}
    def called(f) -> str | None:
        if isinstance(f, ast.Name):
            return f.id
        if isinstance(f, ast.Attribute):  # `bars.DailyBar(...)`, `dataclasses.replace(...)`; not `text.replace(...)`
            return f.attr if f.attr != "replace" or getattr(f.value, "id", None) == "dataclasses" else None
    def is_bar_call(n) -> bool:  # `replace` is only a bar rebuild when it sets a bar field
        name = called(n.func)
        return name in names and (name != "replace" or bool(bar_fields & {k.arg for k in n.keywords}))
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and is_bar_call(n)]


def test_the_check_finds_a_direct_construction_and_names_its_line():
    assert violations("x = 1\nb = Bar(t, 1, 1, 1, 1, 1, 1, 1)\nd = bars.DailyBar(d, 1, 1, 1, 1, 1)\n") == [2, 3]
    assert violations("b = make_bar(t, 1, 1, 1, 1)\n") == []


def test_the_check_finds_an_aliased_constructor_and_a_replace():
    src = "from barstore.bars import Bar as IntradayBar\nb = IntradayBar(t, 1, 1, 1, 1, 1, 1, 1)\nc = replace(b, high=0)\n"
    assert violations(src) == [2, 3]


def test_no_test_module_builds_a_bar_except_through_the_builder():
    found = [f"{p.relative_to(TESTS.parent)}:{line}" for p in sorted(TESTS.rglob("*.py"))
             if p.name not in {"bar_builder.py", "test_bar_builder.py"} and "fixtures" not in p.parts
             for line in violations(p.read_text())]
    assert not found, "build bars with tests.invariants.bar_builder.make_bar (or defective_bar): " + ", ".join(found)
