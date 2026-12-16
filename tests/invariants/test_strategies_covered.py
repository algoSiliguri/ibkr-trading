"""Each invariant declares which strategies it covers (ADR 0003); every invariant that names strategy 2, 3, 4 or 5 has
its properties in test_s2_invariants.py ... test_s5_invariants.py, and I2 (mirror) is long-short only."""

import importlib
import pathlib
import re

from tests.invariants.test_s2_invariants import COVERS as COVERS_2
from tests.invariants.test_s3_invariants import COVERS as COVERS_3
from tests.invariants.test_s4_invariants import COVERS as COVERS_4
from tests.invariants.test_s5_invariants import COVERS as COVERS_5

FILES = sorted(pathlib.Path(__file__).parent.glob("test_i[0-9]_*.py"))


def test_every_invariant_declares_its_strategies_and_strategies_2_to_5_ones_are_backed():
    assert len(FILES) == 5
    for f in FILES:
        mod = importlib.import_module(f"tests.invariants.{f.stem}")
        name = re.match(r"test_(i\d)", f.stem).group(1).upper()
        assert 1 in mod.STRATEGIES and mod.STRATEGIES <= {1, 2, 3, 4, 5}, f.name
        assert (2 in mod.STRATEGIES) == (name in COVERS_2), f"{f.name}: strategy 2 coverage is not backed"
        assert (3 in mod.STRATEGIES) == (name in COVERS_3), f"{f.name}: strategy 3 coverage is not backed"
        assert (4 in mod.STRATEGIES) == (name in COVERS_4), f"{f.name}: strategy 4 coverage is not backed"
        assert (5 in mod.STRATEGIES) == (name in COVERS_5), f"{f.name}: strategy 5 coverage is not backed"
    assert COVERS_5 == {"I1", "I3", "I4", "limits"}  # limits: one trade per fund, 2 per exposure (no I-file)
    for n in (2, 3, 4, 5):
        assert n not in importlib.import_module("tests.invariants.test_i2_mirror").STRATEGIES  # long only
