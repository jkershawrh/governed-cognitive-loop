from __future__ import annotations

from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from gcl.api.app import create_app


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class TestHealthEndpoint:
    @pytest.mark.asyncio
    async def test_health(self, client):
        response = await client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestCycleEndpoint:
    @pytest.mark.asyncio
    async def test_manual_cycle_is_disabled_in_production(self, client, monkeypatch):
        from gcl.config import get_settings

        monkeypatch.setenv("GCL_RUNTIME_MODE", "production")
        get_settings.cache_clear()

        response = await client.post(
            "/api/v1/cycle",
            json={"signals": [{"metric": "latency_ms", "value": 6000.0}]},
        )

        assert response.status_code == 403

    @pytest.mark.asyncio
    async def test_cycle_returns_response(self, client):
        with (
            patch("gcl.classifier.classifier.get_force_rules", return_value=True),
            patch("gcl.interpreter.interpreter.get_force_rules", return_value=True),
            patch("gcl.falsification.gate.get_force_rules", return_value=True),
        ):
            response = await client.post(
                "/api/v1/cycle",
                json={
                    "signals": [
                        {"metric": "latency_ms", "value": 6000.0},
                    ]
                },
            )
        assert response.status_code == 200
        data = response.json()
        assert "cycle_id" in data
        assert "correlation_id" in data
        assert "committed" in data

    @pytest.mark.asyncio
    async def test_cycle_inspection(self, client):
        with (
            patch("gcl.classifier.classifier.get_force_rules", return_value=True),
            patch("gcl.interpreter.interpreter.get_force_rules", return_value=True),
            patch("gcl.falsification.gate.get_force_rules", return_value=True),
        ):
            create_resp = await client.post(
                "/api/v1/cycle",
                json={"signals": [{"metric": "latency_ms", "value": 6000.0}]},
            )
        cycle_id = create_resp.json()["cycle_id"]

        response = await client.get(f"/api/v1/cycles/{cycle_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["correlation_id"] == create_resp.json()["correlation_id"]

    @pytest.mark.asyncio
    async def test_cycle_not_found(self, client):
        response = await client.get("/api/v1/cycles/nonexistent")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_chain_endpoint(self, client):
        with (
            patch("gcl.classifier.classifier.get_force_rules", return_value=True),
            patch("gcl.interpreter.interpreter.get_force_rules", return_value=True),
            patch("gcl.falsification.gate.get_force_rules", return_value=True),
        ):
            create_resp = await client.post(
                "/api/v1/cycle",
                json={"signals": [{"metric": "latency_ms", "value": 6000.0}]},
            )
        cycle_id = create_resp.json()["cycle_id"]

        response = await client.get(f"/api/v1/cycles/{cycle_id}/chain")
        assert response.status_code == 200
        entries = response.json()
        assert len(entries) > 0
        entry_types = {e["entry_type"] for e in entries}
        assert "gcl.classify" in entry_types

    @pytest.mark.asyncio
    async def test_chain_not_found(self, client):
        response = await client.get("/api/v1/cycles/nonexistent/chain")
        assert response.status_code == 404


class TestListCycles:
    @pytest.mark.asyncio
    async def test_list_cycles(self, client):
        with (
            patch("gcl.classifier.classifier.get_force_rules", return_value=True),
            patch("gcl.interpreter.interpreter.get_force_rules", return_value=True),
            patch("gcl.falsification.gate.get_force_rules", return_value=True),
        ):
            await client.post(
                "/api/v1/cycle",
                json={"signals": [{"metric": "latency_ms", "value": 6000.0}]},
            )
        response = await client.get("/api/v1/cycles")
        assert response.status_code == 200
        cycles = response.json()
        assert len(cycles) >= 1


class TestReset:
    @pytest.mark.asyncio
    async def test_reset(self, client):
        response = await client.post("/api/v1/reset")
        assert response.status_code == 200
        assert response.json() == {"status": "reset"}


class TestSpaFallback:
    @pytest.mark.asyncio
    async def test_spa_fallback_serves_only_files_inside_the_frontend_dist(
        self, monkeypatch, tmp_path
    ):
        import gcl.api.app as app_module

        dist = tmp_path / "dist"
        assets = dist / "assets"
        assets.mkdir(parents=True)
        (dist / "index.html").write_text("<html>spa-shell</html>")
        (assets / "app.js").write_text("// app")
        (tmp_path / "secret.txt").write_text("container-secret")

        monkeypatch.setattr(app_module, "_FRONTEND_DIR", dist)
        transport = ASGITransport(app=create_app())
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            index = await c.get("/some/route")
            assert index.status_code == 200
            assert "spa-shell" in index.text

            asset = await c.get("/assets/app.js")
            assert asset.status_code == 200
            assert asset.text == "// app"

            # Encoded dot-segments must not escape the frontend directory;
            # anything unresolvable serves the SPA shell instead.
            traversal = await c.get("/..%2fsecret.txt")
            assert traversal.status_code == 200
            assert "container-secret" not in traversal.text
            assert "spa-shell" in traversal.text

            traversal_nesting = await c.get("/..%2f..%2f..%2fsecret.txt")
            assert traversal_nesting.status_code == 200
            assert "container-secret" not in traversal_nesting.text


class TestProductionControlPlane:
    @pytest.mark.asyncio
    async def test_control_endpoints_fail_closed_in_production(self, client, monkeypatch):
        from gcl.config import get_settings

        monkeypatch.setenv("GCL_RUNTIME_MODE", "production")
        get_settings.cache_clear()

        responses = [
            await client.post("/api/v1/reset"),
            await client.post(
                "/api/v1/scenario/seed",
                json={"scenario": "compliance_breach", "seed": 7},
            ),
            await client.get("/api/v1/scenario/step/0"),
            await client.post(
                "/api/v1/classify-prompt", json={"prompt": "latency is high"}
            ),
        ]
        for response in responses:
            assert response.status_code == 403
            assert "GCL_CONTROL_BEARER_TOKEN" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_configured_control_token_admits_only_the_exact_credential(
        self, client, monkeypatch
    ):
        from gcl.config import get_settings

        monkeypatch.setenv("GCL_RUNTIME_MODE", "production")
        monkeypatch.setenv("GCL_CONTROL_BEARER_TOKEN", "harness-secret")
        get_settings.cache_clear()

        assert (await client.post("/api/v1/reset")).status_code == 401
        wrong = await client.post(
            "/api/v1/reset", headers={"Authorization": "Bearer nope"}
        )
        assert wrong.status_code == 401

        authorized = await client.post(
            "/api/v1/reset", headers={"Authorization": "Bearer harness-secret"}
        )
        assert authorized.status_code == 200
        assert authorized.json() == {"status": "reset"}

        seeded = await client.post(
            "/api/v1/scenario/seed",
            json={"scenario": "compliance_breach", "seed": 7},
            headers={"Authorization": "Bearer harness-secret"},
        )
        assert seeded.status_code == 200


class TestScenarioEndpoints:
    @pytest.mark.asyncio
    async def test_seed_scenario(self, client):
        response = await client.post(
            "/api/v1/scenario/seed",
            json={"scenario": "inference_fleet_spike", "seed": 42},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total_steps"] == 8
        assert data["disturbance_step"] == 4

    @pytest.mark.asyncio
    async def test_get_scenario_step(self, client):
        await client.post(
            "/api/v1/scenario/seed",
            json={"scenario": "inference_fleet_spike", "seed": 42},
        )
        response = await client.get("/api/v1/scenario/step/0")
        assert response.status_code == 200
        data = response.json()
        assert data["step_index"] == 0
        assert len(data["signals"]) > 10

    @pytest.mark.asyncio
    async def test_scenario_step_not_seeded(self, client):
        await client.post("/api/v1/reset")
        response = await client.get("/api/v1/scenario/step/0")
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_scenario_step_out_of_range(self, client):
        await client.post(
            "/api/v1/scenario/seed",
            json={"scenario": "inference_fleet_spike", "seed": 42},
        )
        response = await client.get("/api/v1/scenario/step/99")
        assert response.status_code == 404
