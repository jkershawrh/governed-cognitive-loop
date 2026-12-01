"""Shed load only on a confident latency breach.

Found by closed-loop evaluation (governed-evidence gcl-eval-v3, held-out seeds): at the capacity cap,
GCL shed load 8 times when true latency was 0.2% to 3.2% below the SLO and the median of 12 noisy
samples crossed it by chance. Shedding drops real requests, so it now requires a one-sided sign test
on the samples to reject "median at or below the SLO" at alpha (default 0.01).
"""

from __future__ import annotations

from gcl.controller.confidence import breach_is_confident, confident_latency_breach, sign_test_p_value
from gcl.controller.optimizer import compute_action_for_step
from gcl.domain.contracts import ActionStep, Evidence, TrajectoryPoint
from gcl.domain.enums import ConstraintType
from gcl.falsification.checks import check_shed_requires_confident_breach
from tests.conftest import make_constraint

LAT = make_constraint(ctype=ConstraintType.LATENCY, bound=5000, hard=True)
CAP4 = make_constraint(ctype=ConstraintType.CAPACITY, bound=4, hard=True)
SHED = ActionStep(step_index=0, action_type="shed_load",
                  parameters={"max_inflight": 50, "duration_seconds": 300, "model": "default", "pool": "default"})


def samples(values):
    return [Evidence(metric="latency_ms", value=float(v), source="prometheus") for v in values]


def test_sign_test_p_values():
    assert sign_test_p_value([6000] * 12, 5000) == 1 / 4096
    assert abs(sign_test_p_value([6000] * 11 + [4000], 5000) - 13 / 4096) < 1e-12
    assert abs(sign_test_p_value([6000] * 7 + [4000] * 5, 5000) - 1586 / 4096) < 1e-12
    assert sign_test_p_value([], 5000) == 1.0


def test_confidence_at_alpha_001_needs_11_of_12_above():
    assert breach_is_confident([6000] * 11 + [4000], 5000, 0.01)
    assert not breach_is_confident([6000] * 10 + [4000] * 2, 5000, 0.01)


def test_too_few_samples_are_never_confident():
    assert not breach_is_confident([9000] * 6, 5000, 0.01)


def test_nothing_to_test_returns_none():
    assert confident_latency_breach(samples([6000] * 12), [], 0.01) is None
    assert confident_latency_breach([], [LAT], 0.01) is None


def test_median_crossing_by_noise_alerts_instead_of_shedding():
    # the v3 failure shape: the median is just above the SLO, 7 of 12 samples above it
    point = TrajectoryPoint(step=0, value=5012.0)
    r = compute_action_for_step(point, [LAT, CAP4], [], {}, current_replicas=4, breach_confident=False)
    assert r["action_type"] == "alert"


def test_confident_breach_at_cap_still_sheds():
    point = TrajectoryPoint(step=0, value=9000.0)
    r = compute_action_for_step(point, [LAT, CAP4], [], {}, current_replicas=4, breach_confident=True)
    assert r["action_type"] == "shed_load"


def test_unknown_confidence_keeps_previous_behaviour():
    point = TrajectoryPoint(step=0, value=9000.0)
    assert compute_action_for_step(point, [LAT, CAP4], [], {}, current_replicas=4)["action_type"] == "shed_load"


def test_backstop_rejects_shed_without_confident_breach():
    assert check_shed_requires_confident_breach(SHED, samples([5100] * 7 + [4900] * 5), [LAT], 0.01)
    assert check_shed_requires_confident_breach(SHED, samples([9000] * 12), [LAT], 0.01) is None
