"""Everything the locked invariants import from tests/ is itself a guardrail (ADR 0003), so their fixtures can't be
weakened by an ordinary change."""

import ast
from pathlib import Path

from scripts.merge_gate import risk

ROOT = Path(__file__).parents[2]


def test_every_test_module_the_invariants_import_is_a_guardrail():
    imported = set()
    for f in Path(__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tests."):
                imported.add(node.module.replace(".", "/") + ".py")
    assert "tests/invariants/pullback_market.py" in imported
    for path in sorted(imported):
        assert (ROOT / path).exists(), path
        assert risk([path]) == "changes guardrails", path
