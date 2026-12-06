"""Each invariant declares which strategies it covers (ADR 0003); every invariant that names strategy 2 has its
strategy #2 properties in test_s2_invariants.py, and I2 (mirror) is long-short only."""

import importlib
import pathlib
import re

from tests.invariants.test_s2_invariants import COVERS

FILES = sorted(pathlib.Path(__file__).parent.glob("test_i[0-9]_*.py"))


def test_every_invariant_declares_its_strategies_and_strategy_2_ones_are_backed():
    assert len(FILES) == 5
    for f in FILES:
        mod = importlib.import_module(f"tests.invariants.{f.stem}")
        name = re.match(r"test_(i\d)", f.stem).group(1).upper()
        assert 1 in mod.STRATEGIES and mod.STRATEGIES <= {1, 2}, f.name
        assert (2 in mod.STRATEGIES) == (name in COVERS), f"{f.name}: strategy 2 coverage is not backed"
    assert 2 not in importlib.import_module("tests.invariants.test_i2_mirror").STRATEGIES  # long only
