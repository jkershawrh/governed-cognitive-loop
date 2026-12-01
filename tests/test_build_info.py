"""Ledger cycles carry which GCL produced them (gcl.cycle_start: gcl_version, gcl_commit), and fleet
metrics carry dropped requests when the fleet reports them, for forward evaluation (governed-evidence G6)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from gcl.config import get_settings
from gcl.domain.contracts import Evidence
from gcl.loop.driver import LoopDriver
from gcl.loop.ledger import LedgerClient
from gcl.loop.signals import FleetMetricsSignalSource
from gcl.version import _git_head, build_info

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fresh_build_info():
    build_info.cache_clear()
    get_settings.cache_clear()
    yield
    build_info.cache_clear()
    get_settings.cache_clear()


def test_commit_from_build_arg(monkeypatch, fresh_build_info):
    monkeypatch.setenv("GCL_BUILD_COMMIT", "a" * 40)
    assert build_info()["gcl_commit"] == "a" * 40
    assert build_info()["gcl_version"]


def test_commit_from_git_checkout(monkeypatch, fresh_build_info):
    monkeypatch.delenv("GCL_BUILD_COMMIT", raising=False)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if not head:
        pytest.skip("not a git checkout")
    assert _git_head(ROOT / "gcl") == head
    assert build_info()["gcl_commit"] == head


def test_no_checkout_and_no_build_arg_gives_empty_commit(tmp_path):
    assert _git_head(tmp_path) == ""


@pytest.mark.asyncio
async def test_cycle_start_records_build_info(monkeypatch, fresh_build_info):
    monkeypatch.setenv("GCL_BUILD_COMMIT", "b" * 40)
    ledger = LedgerClient(url="")
    p = [patch(f"gcl.{m}.get_force_rules", return_value=True) for m in ("classifier.classifier", "interpreter.interpreter", "falsification.gate")]
    for x in p:
        x.start()
    try:
        cycle = await LoopDriver(ledger=ledger).run_cycle([Evidence(metric="latency_ms", value=1000.0, source="prometheus")])
    finally:
        for x in p:
            x.stop()
    start = [e for e in await ledger.query_chain(cycle.correlation_id) if e["entry_type"] == "gcl.cycle_start"][0]
    assert start["content"]["gcl_commit"] == "b" * 40 and start["content"]["gcl_version"]


def test_fleet_metrics_carry_dropped_requests_when_reported():
    data = {"inference": {"models": {"m": {"latency_p95_ms": 900, "replicas": 3, "throughput_rps": 95, "dropped_rps": 5}}}}
    ev = FleetMetricsSignalSource(fleet_url="http://x")._convert_to_evidence(data)
    assert {e.metric: e.value for e in ev}["dropped_rps"] == 5.0
    data["inference"]["models"]["m"].pop("dropped_rps")
    assert "dropped_rps" not in {e.metric for e in FleetMetricsSignalSource(fleet_url="http://x")._convert_to_evidence(data)}
