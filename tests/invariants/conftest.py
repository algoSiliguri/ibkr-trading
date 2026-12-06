"""Hypothesis profiles for the invariant tests.

ci:   derandomized, fixed example count. The default when `CI` is set.
deep: random, many examples, for local sweeps: HYPOTHESIS_PROFILE=deep uv run pytest tests/invariants
dev:  random, ci's example count. The default when `CI` is not set.
"""

import os

from hypothesis import HealthCheck, settings

_COMMON = dict(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
settings.register_profile("ci", derandomize=True, max_examples=60, **_COMMON)
settings.register_profile("deep", derandomize=False, max_examples=3000, **_COMMON)
settings.register_profile("dev", derandomize=False, max_examples=60, **_COMMON)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE") or ("ci" if "CI" in os.environ else "dev"))
