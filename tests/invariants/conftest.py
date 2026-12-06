"""Hypothesis profiles for the invariant tests (ADR 0003).

`ci` (default): derandomized with a fixed example count, so the gate never flakes.
`deep`: random and long, for local sweeps: HYPOTHESIS_PROFILE=deep uv run pytest tests/invariants
"""

import os

from hypothesis import HealthCheck, settings

_COMMON = dict(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
settings.register_profile("ci", derandomize=True, max_examples=150, database=None, print_blob=True, **_COMMON)
settings.register_profile("deep", derandomize=False, max_examples=5_000, **_COMMON)  # random even when CI is set
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
