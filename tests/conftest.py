"""Shared pytest / Hypothesis configuration.

Registers a Hypothesis profile that runs a minimum of 100 examples per
property (as required by the design's property-based testing approach) and
disables the per-example deadline so generation-heavy strategies do not flake.
"""

from __future__ import annotations

from hypothesis import HealthCheck, settings

settings.register_profile(
    "default",
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("default")
