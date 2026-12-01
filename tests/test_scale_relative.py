"""Scale decisions are relative to the replicas already running, and a latency breach never cuts capacity.

Found by closed-loop evaluation (governed-evidence gcl-eval-v1): with current replicas ignored, a breach
at 7,000 ms with 6 replicas running committed scale to 2.
"""

from __future__ import annotations

import pytest

from gcl.controller.controller import Controller
from gcl.controller.optimizer import compute_action_for_step
from gcl.domain.contracts import ActionStep, Evidence, TrajectoryPoint
from gcl.domain.enums import ConstraintType
from gcl.falsification.checks import check_no_capacity_cut_during_breach
from tests.conftest import make_constraint, make_trajectory

LAT = make_constraint(ctype=ConstraintType.LATENCY, bound=5000, hard=True)
CAP10 = make_constraint(ctype=ConstraintType.CAPACITY, bound=10, hard=True)


def scale(value, current, constraints=(LAT,)):
    r = compute_action_for_step(TrajectoryPoint(step=0, value=value), list(constraints), [], {}, current_replicas=current)
    return r["action_type"], r["parameters"]


@pytest.mark.parametrize("latency,current,expected", [(7000, 6, 9), (9185, 3, 6), (5001, 4, 5), (5546, 6, 7)])
def test_breach_scales_relative_to_current_and_never_down(latency, current, expected):
    action, params = scale(latency, current)
    assert action == "scale" and params["replicas"] == expected and params["replicas"] > current
    assert params["current_replicas"] == current


def test_capped_by_max_replicas_using_current_based_estimate():
    # v3: below the cap, add the remaining capacity first (v2 shed here; see test_v3_robust_breach.py)
    action, params = scale(9000, 8, (LAT, CAP10))  # needs ceil(8 * 1.8) = 15 > 10, 2 replicas of room left
    assert action == "scale" and params["replicas"] == 10
    action, params = scale(6000, 8, (LAT, CAP10))  # needs 10 (ceil 9.6); fits exactly
    assert action == "scale" and params["replicas"] == 10
    action, params = scale(9000, 10, (LAT, CAP10))  # already at the cap: 9000 * 10 / 10 > 5000, shed
    assert action == "shed_load"


def test_unknown_current_keeps_previous_behaviour():
    r = compute_action_for_step(TrajectoryPoint(step=0, value=7000), [LAT], [], {})
    assert r == {"action_type": "scale", "parameters": {"replicas": 2, "pool": "default"}}


def test_controller_passes_current_replicas_through():
    from gcl.domain.contracts import ObjectiveSpec

    traj = make_trajectory([7000.0] * 10)
    obj = ObjectiveSpec(terms=["latency_cost"], weights=[1.0], hard_constraint_ids=[LAT.id], soft_constraint_ids=[], rationale="test")
    plan = Controller().optimize(traj, obj, [LAT], current_replicas=6)
    assert plan.steps[0].action_type == "scale" and plan.steps[0].parameters["replicas"] == 9


def _ev(replicas):
    return [Evidence(metric="replicas", value=float(replicas), source="kubernetes")]


def test_falsification_rejects_a_capacity_cut_during_a_breach():
    cut = ActionStep(step_index=0, action_type="scale", parameters={"replicas": 2})
    assert "capacity_cut_during_breach" in check_no_capacity_cut_during_breach(cut, _ev(6), [LAT])
    assert check_no_capacity_cut_during_breach(cut, _ev(6), []) is None  # scaling down when healthy is allowed
    up = ActionStep(step_index=0, action_type="scale", parameters={"replicas": 9})
    assert check_no_capacity_cut_during_breach(up, _ev(6), [LAT]) is None
    assert check_no_capacity_cut_during_breach(cut, [], [LAT]) is None  # unknown current: cannot judge
