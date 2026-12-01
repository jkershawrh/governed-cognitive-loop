from __future__ import annotations

from typing import Optional

import numpy as np

from gcl.config import get_settings
from gcl.domain.contracts import Constraint, TrajectoryPoint
from gcl.domain.enums import ConstraintType


def compute_action_for_step(
    point: TrajectoryPoint,
    hard_constraints: list[Constraint],
    soft_constraints: list[Constraint],
    weights: dict[str, float],
    current_replicas: Optional[int] = None,
    breach_confident: Optional[bool] = None,
) -> Optional[dict]:
    """Compute action parameters for a single horizon step.

    When current_replicas is known, a latency breach scales relative to it (the Kubernetes HPA
    formula, ceil(current * observed / target)) and never below current + 1, so a breach can never
    request fewer replicas than are running. When it is unknown, the previous absolute behaviour is
    kept and the falsification check capacity_cut_during_breach is the backstop.

    Load is shed only when capacity is exhausted and the breach is confident. When breach_confident is
    False (the latency samples do not reject "median at or below the SLO" by a sign test), an alert is
    raised instead and no requests are dropped. When it is None (not computed), the previous behaviour
    is kept and the falsification check shed_without_confident_breach is the backstop.

    Returns action parameters dict, or None if infeasible.
    """
    # Custom constraints (e.g. maintenance window) block all actions
    custom_bounds = [c for c in hard_constraints if c.type == ConstraintType.CUSTOM]
    if custom_bounds:
        return {"action_type": "no_action", "parameters": {"reason": "custom constraint active (e.g. maintenance window)"}}

    action_type = "no_action"
    parameters: dict = {}

    compliance_bounds = [c for c in hard_constraints if c.type == ConstraintType.COMPLIANCE]
    capacity_bounds = [c for c in hard_constraints if c.type == ConstraintType.CAPACITY]
    latency_bounds = [c for c in hard_constraints if c.type == ConstraintType.LATENCY]

    max_replicas = None
    for c in capacity_bounds:
        if max_replicas is None or c.bound < max_replicas:
            max_replicas = c.bound

    # Compliance constraints take priority over latency.
    if compliance_bounds:
        exhausted = bool(capacity_bounds) and max_replicas is not None and max_replicas <= 1
        if exhausted or get_settings().compliance_auto_migrate:
            # Remediate the violation: move the workload to the compliant pool. Fleet admission still
            # authorizes the relocation; GCL only proposes it.
            action_type = "migrate"
            parameters = {
                "source_pool": "default",
                "target_pool": "sovereign",
                "model": "default",
                "reason": (
                    "Compliance constraint with exhausted capacity requires migration"
                    if exhausted
                    else "Compliance constraint active: migrate workloads to the compliant pool"
                ),
            }
        else:
            # Alert-only policy (GCL_COMPLIANCE_AUTO_MIGRATE=false): notify the operator.
            action_type = "alert"
            parameters = {
                "severity": "critical",
                "message": "Compliance constraint active",
                "recommended_action": "migrate workloads",
            }
        return {"action_type": action_type, "parameters": parameters}

    latency_target = None
    for c in latency_bounds:
        if latency_target is None or c.bound < latency_target:
            latency_target = c.bound

    if latency_target is not None and point.value > latency_target:
        overshoot_ratio = point.value / latency_target
        if current_replicas is not None and current_replicas > 0:
            desired_scale = max(current_replicas + 1, int(np.ceil(current_replicas * overshoot_ratio)))
        else:
            desired_scale = int(np.ceil(overshoot_ratio))
        settings = get_settings()
        config_max = settings.max_scale_replicas
        desired_scale = min(desired_scale, config_max)

        if (
            max_replicas is not None
            and desired_scale > max_replicas
            and current_replicas is not None
            and 0 < current_replicas < max_replicas
        ):
            # Add the capacity that is still available before considering shedding load.
            desired_scale = int(max_replicas)
        elif max_replicas is not None and desired_scale > max_replicas:
            if not _can_satisfy_with_alternatives(point, hard_constraints, max_replicas, current_replicas):
                if breach_confident is False:
                    # Capacity exhausted but the breach may be measurement noise: do not drop requests.
                    return {
                        "action_type": "alert",
                        "parameters": {
                            "severity": "warning",
                            "message": "latency at or above SLO at capacity; breach not confident, load not shed",
                            "recommended_action": "add capacity or confirm the breach",
                        },
                    }
                # Capacity exhausted: shed load instead of returning None.
                action_type = "shed_load"
                parameters = {
                    "max_inflight": 50,
                    "duration_seconds": 300,
                    "model": "default",
                    "pool": "default",
                }
                return {"action_type": action_type, "parameters": parameters}
            desired_scale = int(max_replicas)

        action_type = "scale"
        parameters = {"replicas": desired_scale, "pool": "default"}
        if current_replicas is not None and current_replicas > 0:
            parameters["current_replicas"] = int(current_replicas)

    elif latency_target is not None and point.value > latency_target * 0.8:
        action_type = "pre_warm"
        parameters = {"target_replicas": 2, "pool": "default"}

    if action_type == "no_action":
        parameters = {}

    return {"action_type": action_type, "parameters": parameters}


def _can_satisfy_with_alternatives(
    point: TrajectoryPoint,
    hard_constraints: list[Constraint],
    max_replicas: float,
    current_replicas: Optional[int] = None,
) -> bool:
    if max_replicas <= 0:
        return False

    latency_target = None
    for c in hard_constraints:
        if c.type == ConstraintType.LATENCY:
            if latency_target is None or c.bound < latency_target:
                latency_target = c.bound

    if latency_target is None:
        return True

    # latency is taken to fall in proportion to added replicas: from the current count when known
    base = current_replicas if current_replicas else 1
    estimated_latency_at_max = point.value * base / max_replicas
    return estimated_latency_at_max <= latency_target


def check_hard_constraint_satisfaction(
    action_params: dict,
    hard_constraints: list[Constraint],
) -> bool:
    """Verify the action does not violate any hard constraint."""
    action_type = action_params.get("action_type", "")
    replicas = action_params.get("parameters", {}).get("replicas")
    target_replicas = action_params.get("parameters", {}).get("target_replicas")

    # If any hard compliance constraint exists, reject scale and pre_warm.
    compliance_active = any(c.type == ConstraintType.COMPLIANCE for c in hard_constraints)
    if compliance_active and action_type in ("scale", "pre_warm"):
        return False

    for c in hard_constraints:
        if c.type == ConstraintType.CAPACITY:
            if replicas is not None and replicas > c.bound:
                return False
            if target_replicas is not None and target_replicas > c.bound:
                return False

    return True
