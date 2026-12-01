"""Add capacity before shedding, and classify latency breaches on the median of the samples.

Found by closed-loop evaluation (governed-evidence gcl-eval-v2, held-out seeds): GCL shed load
while below its capacity cap (119 times in 30 spike episodes), and shed at the cap when only a few
noisy samples exceeded the threshold while true latency was within the SLO.
"""

from __future__ import annotations

from gcl.classifier.rules import RuleEngine
from gcl.config import get_constraint_rules
from gcl.controller.optimizer import compute_action_for_step
from gcl.domain.contracts import Evidence, TrajectoryPoint
from gcl.domain.enums import ConstraintType
from tests.conftest import make_constraint

LAT = make_constraint(ctype=ConstraintType.LATENCY, bound=5000, hard=True)
CAP10 = make_constraint(ctype=ConstraintType.CAPACITY, bound=10, hard=True)
CAP4 = make_constraint(ctype=ConstraintType.CAPACITY, bound=4, hard=True)
MEDIAN_RULE = [{"name": "latency_breach", "metric": "latency_ms", "operator": "gt", "threshold": 5000,
                "constraint_type": "latency", "hard": True, "confidence": 0.9, "aggregate": "median"}]


def samples(values):
    return [Evidence(metric="latency_ms", value=float(v), source="prometheus") for v in values]


def test_median_rule_ignores_a_few_noisy_readings():
    cons, unmatched = RuleEngine(rules=MEDIAN_RULE).evaluate(samples([4700] * 9 + [5400] * 3))
    assert cons == [] and len(unmatched) == 12


def test_median_rule_fires_once_with_all_samples_as_justification():
    ev = samples([5300] * 9 + [4800] * 3)
    cons, unmatched = RuleEngine(rules=MEDIAN_RULE).evaluate(ev)
    assert len(cons) == 1 and set(cons[0].justification_evidence_ids) == {e.id for e in ev} and unmatched == []


def test_rules_without_aggregate_are_unchanged():
    rule = [{k: v for k, v in MEDIAN_RULE[0].items() if k != "aggregate"}]
    cons, _ = RuleEngine(rules=rule).evaluate(samples([4700] * 9 + [5400] * 3))
    assert len(cons) == 3  # one per breaching sample, as before


def test_default_latency_rule_uses_the_median():
    rule = next(r for r in get_constraint_rules() if r["name"] == "latency_breach")
    assert rule.get("aggregate") == "median"


def test_scale_to_the_cap_before_shedding():
    r = compute_action_for_step(TrajectoryPoint(step=0, value=33333), [LAT, CAP10], [], {}, current_replicas=3)
    assert r["action_type"] == "scale" and r["parameters"]["replicas"] == 10


def test_shed_only_when_already_at_the_cap():
    r = compute_action_for_step(TrajectoryPoint(step=0, value=9000), [LAT, CAP4], [], {}, current_replicas=4)
    assert r["action_type"] == "shed_load"
