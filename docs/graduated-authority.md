# Graduated Authority: A Governance Primitive

Status: adopted primitive, one validated instantiation. Written 2026-10-26
after the cascade suppression-tier validation (see Evidence Status).

## What This Is

The ecosystem governs capability with three authority axes. Two are
established; this document names and contracts the third.

| Axis | Question it answers | Established by |
|---|---|---|
| Earned authority | may the capability act at all? | promotion with evidence bars and instant withdrawal |
| Time-bounded authority | for how long? | expiry, TTL, re-qualification |
| **Earned depth** | **how much may it act?** | **this primitive** |

A capability granted authority earns a binary grant under the first axis.
Without the third axis, that grant is flat: a capability with fifty
thousand consecutive clean outcomes is restrained exactly like one with
two hundred and one. Flat grants discard accumulated trust and force an
unsafe choice between under-using proven capabilities and over-trusting
new ones. Graduated authority replaces that choice with a ladder.

## The Contract

A capability instantiates graduated authority only if it satisfies all
six rules. A system that cannot satisfy them keeps its authority flat.

1. **Evidence-metric definition.** The capability defines one scalar
   evidence metric (for cascade suppression: classified noise count at
   zero important findings). The metric is published, monotonic in
   trust, and computed from governed records, never from
   payload-supplied flags.

2. **Tier ladder with owned boundaries.** Depth takes discrete tiers,
   each defined by a threshold on the evidence metric and an action
   envelope (for cascade suppression: deliveries permitted per source
   per window). Every threshold names a governance owner and states its
   calibration basis. Boundaries are configuration, reviewed like
   policy, not tuned like parameters.

3. **Safety stack invariant across tiers.** Every tier carries the
   complete withdrawal, audit, and verification stack unchanged. Depth
   may widen what the capability does; it may never weaken what checks
   it. A tier that requires relaxing a check is out of design.

4. **Withdrawal clears the ladder.** Any withdrawal event (negative
   validation, audit FAILS, verification disagreement) removes the
   capability entirely and resets its tier state. Re-qualification
   starts at the entry tier. No tier survives the authority that
   earned it.

5. **Non-zero verification floor.** The entry tier and every deeper
   tier must leave a verification path active: some traffic the
   capability would handle still flows to independent checks
   (for cascade suppression: first-delivery semantics and sampled
   re-checks). A tier that removes all observability of the
   capability's decisions is out of design.

6. **Calibration disclosure.** Absolute thresholds embed volume
   assumptions. Each instantiation discloses its calibration basis and
   the stream shape it was calibrated for. Cross-shape portability
   requires re-calibration or a shape-independent formulation
   (depth per unit traffic), stated explicitly.

## Reference Instantiation: Cascade Suppression Tiers

Cascade-compression implements this contract for learned signal
suppression (OSS commit `6284a19`; tiers at 5,000 and 50,000 clean
classified samples, deepening first-3-per-source-per-5-min to
first-1-per-5-min to first-3-per-hour).

Contract compliance:

- Metric: classified noise count at zero important findings, from the
  lifecycle evidence records (rule 1).
- Boundaries: `CASCADE_SUPPRESSION_TIER2_SAMPLES` and
  `CASCADE_SUPPRESSION_TIER3_SAMPLES`, documented in the engine
  reference (rule 2).
- Safety stack: per-decision qualification gate, fail-open severity
  band, protected-label escalation, shadow re-checks, and GCL verdict
  demotion are identical at every tier (rule 3).
- Withdrawal: type removal clears the tier with the type (rule 4).
- Floor: first-delivery semantics at every tier; tier zero is out of
  design and unconstructible through the graduation helper (rule 5).

Validated behavior (see Evidence Status): unit-proven delivery rates
(36, 12, 3 per hour per source across the tiers), live flood probes
receipted and audited, and a fresh-state A/B on the available capture
showing no regression where the stream shape does not exercise the
mechanism.

## Instantiation Guide

A new capability adopting this primitive must specify, in its own
design document:

1. The evidence metric and its governed source.
2. The tier ladder: thresholds, action envelopes, boundary owners.
3. Proof that the safety stack is tier-invariant.
4. The withdrawal mapping: which events clear the ladder.
5. The verification floor at the deepest tier.
6. The calibration basis and its stream-shape assumptions.

Planned instantiations:

- **Robotic cell closed loop (verge, phase 5).** Autonomy tiers for
  remediation: noise suppression, routine-state acknowledgment,
  remediation proposal, human-approved playbook execution. Each rung
  earned by sustained clean operation under shadow verification. The
  actuation boundary stays human-gated at every rung; this primitive
  graduates proposal and filter depth, not unilateral action.

Explicitly not instantiated:

- **GCL DecisionPackages.** GCL's advisory authority is deliberately
  flat and expiry-bounded. Graduating advisory strength is possible
  under this contract but solves no current problem; revisit only with
  a use case.
- **Actuation depth (fleet-llm-d).** Graduating execution authority is
  a categorically heavier governance decision with mid-action
  withdrawal semantics this contract does not address. Out of scope
  here by design.

## Evidence Status

Per the claims discipline, the statements above carry these classes:

- Tier delivery rates (36/12/3 per hour per source): verified by unit
  test at the evaluated revision.
- Live tier behavior, receipted suppression, clean audit under
  graduation: verified in the local fast-forward harness (replay
  class, deterministic model stub).
- No-regression A/B on production-shaped traffic: verified on the
  available 817K capture (replay class); the capture's survivor shape
  does not exercise per-source flooding, so the comparison is null
  within noise. Positive value on flooding-shaped streams is
  unit-proven, not yet production-observed.
- Production instantiation: pending the next cascade release after
  0.2.0rc19; production-class value claims wait for weekday live
  observation of graduated types.
