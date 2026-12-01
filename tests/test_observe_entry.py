"""Each cycle records its observations in the ledger (gcl.observe), so forward evaluation can replay
decisions and measure outcomes from the ledger alone."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from gcl.domain.contracts import Evidence
from gcl.loop.driver import LoopDriver
from gcl.loop.ledger import LedgerClient


@pytest.mark.asyncio
async def test_cycle_records_observations():
    ledger = LedgerClient(url="")
    sig = [Evidence(metric="latency_ms", value=v, source="prometheus") for v in (4000.0, 4100.0, 4200.0)]
    sig.append(Evidence(metric="replicas", value=3.0, source="kubernetes"))
    p = [patch(f"gcl.{m}.get_force_rules", return_value=True) for m in ("classifier.classifier", "interpreter.interpreter", "falsification.gate")]
    for x in p:
        x.start()
    try:
        cycle = await LoopDriver(ledger=ledger).run_cycle(sig)
    finally:
        for x in p:
            x.stop()
    entries = await ledger.query_chain(cycle.correlation_id)
    obs = [e for e in entries if e["entry_type"] == "gcl.observe"]
    assert len(obs) == 1
    recorded = obs[0]["content"]["signals"]
    assert [(r["metric"], r["value"], r["source"]) for r in recorded] == [(s.metric, s.value, s.source) for s in sig]
    assert {r["evidence_id"] for r in recorded} == {str(s.id) for s in sig}
    types = [e["entry_type"] for e in entries]
    assert types.index("gcl.cycle_start") < types.index("gcl.observe") < types.index("gcl.classify")
