from __future__ import annotations

import inspect

from typing import Optional
from uuid import uuid4

from gcl.adapter.proposer_adapter import FleetIntentAdapter
from gcl.classifier.classifier import ConstraintClassifier
from gcl.committer.committer import Committer
from gcl.config import decision_signing_key, get_settings
from gcl.controller.confidence import confident_latency_breach
from gcl.controller.controller import Controller
from gcl.domain.contracts import ActionPlan, ActionStep, Evidence, LoopCycle
from gcl.domain.enums import Verdict
from gcl.domain.decision_package import (
    ACTION_CLASS_NAMES,
    ProposerIdentity,
    build_decision_package,
)
from gcl.falsification.gate import FalsificationGate
from gcl.interpreter.interpreter import ObjectiveInterpreter
from gcl.loop.accountability import AccountabilityTracker
from gcl.loop.ledger import LedgerClient
from gcl.version import build_info
from gcl.predictor.predictor import HorizonPredictor


class LoopDriver:
    def __init__(
        self,
        classifier: Optional[ConstraintClassifier] = None,
        predictor: Optional[HorizonPredictor] = None,
        interpreter: Optional[ObjectiveInterpreter] = None,
        controller: Optional[Controller] = None,
        gate: Optional[FalsificationGate] = None,
        committer: Optional[Committer] = None,
        ledger: Optional[LedgerClient] = None,
        adapter: Optional[object] = None,
        accountability: Optional[AccountabilityTracker] = None,
    ):
        self._classifier = classifier or ConstraintClassifier()
        self._predictor = predictor or HorizonPredictor()
        self._interpreter = interpreter or ObjectiveInterpreter()
        self._controller = controller or Controller()
        self._gate = gate or FalsificationGate()
        self._committer = committer or Committer()
        self._ledger = ledger or LedgerClient()
        self._adapter = adapter or FleetIntentAdapter()
        self._accountability = accountability or AccountabilityTracker()

    async def run_cycle(
        self,
        signals: list[Evidence],
        *,
        correlation_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        idempotency_id: Optional[str] = None,
        tenant: Optional[str] = None,
        zone: Optional[str] = None,
        decision_ttl_seconds: Optional[int] = None,
    ) -> LoopCycle:
        settings = get_settings()
        correlation_id = correlation_id or f"gcl-{uuid4()}"

        await self._ledger.write_entry(
            "gcl.cycle_start",
            {"cycle_correlation_id": correlation_id, **build_info()},
            correlation_id,
        )
        # Record what the decision is based on, so it can be replayed and its outcome measured from the
        # ledger alone, without trusting GCL's own account of it.
        await self._ledger.write_entry(
            "gcl.observe",
            {
                "signals": [
                    {"metric": s.metric, "value": s.value, "source": s.source, "evidence_id": str(s.id)}
                    for s in signals
                ]
            },
            correlation_id,
        )

        # Check outcomes from previous commits
        outcomes = self._accountability.check_outcomes(signals)
        for outcome in outcomes:
            await self._ledger.write_entry(
                "gcl.outcome",
                {
                    "action_type": outcome.commit.action_type,
                    "cycle_id": outcome.commit.cycle_id,
                    "metric_before": outcome.metric_before,
                    "metric_after": outcome.metric_after,
                    "effective": outcome.effective,
                    "elapsed_ms": outcome.elapsed_ms,
                },
                correlation_id,
            )

        constraints = await self._classifier.classify(signals)
        await self._ledger.write_entry(
            "gcl.classify",
            {"constraints": [c.model_dump(mode="json") for c in constraints]},
            correlation_id,
        )

        trajectory = self._predictor.predict(signals, settings.horizon_length)
        await self._ledger.write_entry(
            "gcl.predict",
            trajectory.model_dump(mode="json"),
            correlation_id,
        )

        objective = await self._interpreter.interpret(
            {"signals_count": len(signals)},
            constraints,
        )
        await self._ledger.write_entry(
            "gcl.interpret",
            objective.model_dump(mode="json"),
            correlation_id,
        )

        running = [s.value for s in signals if s.metric == "replicas"]
        current_replicas = int(max(running)) if running else None
        # Injected controllers with the older optimize signature keep working; the falsification check
        # capacity_cut_during_breach still guards them.
        optimize_params = inspect.signature(self._controller.optimize).parameters
        if "current_replicas" in optimize_params:
            kwargs: dict = {"current_replicas": current_replicas}
            if "breach_confident" in optimize_params:
                kwargs["breach_confident"] = confident_latency_breach(
                    signals, constraints, settings.shed_confidence_alpha
                )
            action_plan = self._controller.optimize(trajectory, objective, constraints, **kwargs)
        else:
            action_plan = self._controller.optimize(trajectory, objective, constraints)
        await self._ledger.write_entry(
            "gcl.plan",
            action_plan.model_dump(mode="json")
            if action_plan
            else {"infeasible": True},
            correlation_id,
        )

        if action_plan is None:
            await self._ledger.write_entry(
                "gcl.reject",
                {
                    "reason": "infeasible",
                    "detail": "Controller returned no feasible plan.",
                },
                correlation_id,
            )
            return LoopCycle(
                constraints_snapshot=constraints,
                trajectory=trajectory,
                objective=objective,
                action_plan=None,
                falsification=None,
                committed=False,
                correlation_id=correlation_id,
            )

        committed_step = action_plan.steps[action_plan.committed_step_index]

        if committed_step.action_type == "no_action":
            await self._ledger.write_entry(
                "gcl.no_action",
                {"reason": "controller selected no consequential fleet action"},
                correlation_id,
            )
            return LoopCycle(
                constraints_snapshot=constraints,
                trajectory=trajectory,
                objective=objective,
                action_plan=action_plan,
                falsification=None,
                committed=False,
                correlation_id=correlation_id,
            )
        if committed_step.action_type not in ACTION_CLASS_NAMES:
            await self._ledger.write_entry(
                "gcl.reject",
                {
                    "action_type": committed_step.action_type,
                    "reason": "action does not map to a canonical fleet action class",
                },
                correlation_id,
            )
            return LoopCycle(
                constraints_snapshot=constraints,
                trajectory=trajectory,
                objective=objective,
                action_plan=action_plan,
                falsification=None,
                committed=False,
                correlation_id=correlation_id,
            )

        # Check cooldown before committing
        can_commit, cooldown_reason = self._accountability.can_commit(
            committed_step.action_type
        )
        if not can_commit:
            await self._ledger.write_entry(
                "gcl.cooldown",
                {"action_type": committed_step.action_type, "reason": cooldown_reason},
                correlation_id,
            )
            # Override to no_action
            no_op_step = ActionStep(
                step_index=0,
                action_type="no_action",
                parameters={"cooldown_reason": cooldown_reason},
            )
            no_op_plan = ActionPlan(
                steps=[no_op_step]
                + [
                    ActionStep(step_index=i, action_type="no_action", parameters={})
                    for i in range(1, action_plan.horizon_steps)
                ],
                committed_step_index=0,
                horizon_steps=action_plan.horizon_steps,
            )
            return LoopCycle(
                constraints_snapshot=constraints,
                trajectory=trajectory,
                objective=objective,
                action_plan=no_op_plan,
                falsification=None,
                committed=False,
                correlation_id=correlation_id,
            )

        falsification = await self._gate.falsify(
            committed_step,
            trajectory,
            constraints,
            signals,
        )
        await self._ledger.write_entry(
            "gcl.falsify",
            falsification.model_dump(mode="json"),
            correlation_id,
        )

        decision_package = None
        if falsification.verdict == Verdict.SURVIVES:
            try:
                agent_promotion_attestation = None
                if settings.agent_promotion_url:
                    from gcl.loop.authority import collect_agent_promotion_attestation

                    agent_promotion_attestation = (
                        await collect_agent_promotion_attestation(
                            committed_step.action_type,
                            correlation_id,
                        )
                    )
                    await self._ledger.write_entry(
                        "gcl.agent_promotion.compatibility",
                        {
                            "non_authoritative": True,
                            "action_type": committed_step.action_type,
                            "attestation": agent_promotion_attestation,
                        },
                        correlation_id,
                    )
                decision_package = build_decision_package(
                    constraints=constraints,
                    action_plan=action_plan,
                    trajectory=trajectory,
                    falsification=falsification,
                    evidence=signals,
                    correlation_id=correlation_id,
                    proposer=ProposerIdentity(
                        agent_id=settings.proposer_agent_id,
                        workload_identity=settings.proposer_workload_identity,
                        trust_domain=settings.proposer_trust_domain,
                    ),
                    tenant=tenant or settings.default_tenant,
                    zone=zone or settings.default_zone,
                    ttl_seconds=min(
                        settings.decision_package_ttl_seconds,
                        decision_ttl_seconds
                        if decision_ttl_seconds is not None
                        else settings.decision_package_ttl_seconds,
                    ),
                    signing_key=decision_signing_key(settings),
                    signing_key_id=settings.decision_signing_key_id,
                    algorithm=settings.decision_signing_algorithm,
                    agent_promotion_attestation=agent_promotion_attestation,
                    causation_id=causation_id,
                    idempotency_id=idempotency_id,
                )
            except ValueError as exc:
                await self._ledger.write_entry(
                    "gcl.decision_package_rejected",
                    {
                        "action_type": committed_step.action_type,
                        "reason": str(exc),
                        "execution_verified": False,
                    },
                    correlation_id,
                )
                return LoopCycle(
                    constraints_snapshot=constraints,
                    trajectory=trajectory,
                    objective=objective,
                    action_plan=action_plan,
                    falsification=falsification,
                    committed=False,
                    correlation_id=correlation_id,
                    execution_verified=False,
                )

        commit_result = await self._committer.commit(
            committed_step,
            falsification,
            self._adapter,
            self._ledger,
            correlation_id,
            decision_package=decision_package,
        )

        did_commit = commit_result["committed"]
        fleet_response = commit_result["fleet_response"]

        # Extract primary latency from signals
        latency_at_commit = 0.0
        for s in signals:
            if s.metric == "latency_ms":
                latency_at_commit = s.value
                break

        # Record the commit for accountability tracking
        if did_commit:
            self._accountability.record_commit(
                cycle_id=str(correlation_id),
                correlation_id=correlation_id,
                action_type=committed_step.action_type,
                latency_at_commit=latency_at_commit,
                fleet_response=fleet_response,
                outcome_eligible=False,
            )

        return LoopCycle(
            constraints_snapshot=constraints,
            trajectory=trajectory,
            objective=objective,
            action_plan=action_plan,
            falsification=falsification,
            committed=did_commit,
            fleet_response=fleet_response,
            proposal_response=commit_result["proposal_response"],
            decision_package_digest=commit_result["decision_package_digest"],
            execution_verified=False,
            correlation_id=correlation_id,
        )
