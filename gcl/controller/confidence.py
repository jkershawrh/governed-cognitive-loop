"""Confident-breach test for load shedding.

Shedding load drops real requests, so it requires more than a median that happens to sit above the
SLO. A breach is confident when a one-sided sign test rejects "the median latency is at or below the
threshold" at level alpha: with k of n samples above the threshold, the p-value is P(Binomial(n, 0.5) >= k).
The test is distribution-free (it assumes only independent samples), so it does not depend on the
shape of the latency noise. With too few samples to ever reach alpha, no breach is confident.
"""

from __future__ import annotations

from math import comb
from typing import Iterable


def sign_test_p_value(values: Iterable[float], threshold: float) -> float:
    """One-sided p-value for H0: median <= threshold, against H1: median > threshold."""
    xs = list(values)
    n = len(xs)
    if n == 0:
        return 1.0
    k = sum(1 for v in xs if v > threshold)
    return sum(comb(n, i) for i in range(k, n + 1)) / 2**n


def breach_is_confident(values: Iterable[float], threshold: float, alpha: float) -> bool:
    return sign_test_p_value(values, threshold) <= alpha


def confident_latency_breach(evidence, constraints, alpha: float):
    """Whether the latency samples confidently exceed the tightest hard latency bound.

    Returns None when there is no hard latency constraint or no latency sample (nothing to test).
    """
    from gcl.domain.enums import ConstraintType

    bounds = [c.bound for c in constraints if c.type == ConstraintType.LATENCY and c.hard]
    samples = [e.value for e in evidence if e.metric == "latency_ms"]
    if not bounds or not samples:
        return None
    return breach_is_confident(samples, min(bounds), alpha)
