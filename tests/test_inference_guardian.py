from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
import json

import pytest

from gcl.inference.client import InferenceResult, _validate_with_guardian


class TestGuardianValidation:
    @pytest.mark.asyncio
    async def test_guardian_blocks_action_response(self):
        """Guardian returns allowed=false for responses containing action fields."""
        result = InferenceResult(
            text='{"action_type": "scale", "replicas": 5}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"allowed": False, "reason": "action_type field blocked"}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is None

    @pytest.mark.asyncio
    async def test_guardian_allows_objective_response(self):
        """Guardian returns allowed=true for valid ObjectiveSpec responses."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"], "weights": [1.0], "rationale": "Focus on latency."}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"allowed": True}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None
        assert validated.text == result.text

    @pytest.mark.asyncio
    async def test_guardian_unavailable_falls_through(self):
        """When GUARDIAN_URL is not set, responses pass through."""
        result = InferenceResult(
            text='{"action_type": "scale"}',
            model="test",
        )
        with patch.dict("os.environ", {}, clear=True):
            validated = await _validate_with_guardian(result)

        assert validated is not None
        assert validated.text == result.text

    @pytest.mark.asyncio
    async def test_guardian_timeout_falls_through(self):
        """When Guardian times out, responses pass through (fail-open)."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=Exception("timeout"))

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None

    @pytest.mark.asyncio
    async def test_guardian_non_json_response_passes(self):
        """Non-JSON LLM responses are wrapped and pass through Guardian."""
        result = InferenceResult(
            text="This is a plain text response with no JSON.",
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"allowed": True}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None

    @pytest.mark.asyncio
    async def test_guardian_api_key_header_is_sent_when_configured(self):
        """When GUARDIAN_API_KEY is set, requests carry X-API-Key (Guardian
        0.3.0+ authenticates by default)."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"allowed": True}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict(
            "os.environ",
            {
                "GUARDIAN_URL": "http://localhost:8081",
                "GUARDIAN_API_KEY": "test-key-123",
            },
        ):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None
        sent_kwargs = mock_client.post.call_args.kwargs
        assert sent_kwargs.get("headers", {}).get("X-API-Key") == "test-key-123"

    @pytest.mark.asyncio
    async def test_guardian_no_api_key_sends_no_header(self):
        """Without GUARDIAN_API_KEY no header is sent (older guardians and
        opted-out configs keep working unchanged)."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"allowed": True}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}, clear=True):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None
        sent_kwargs = mock_client.post.call_args.kwargs
        assert "X-API-Key" not in sent_kwargs.get("headers", {})

    @pytest.mark.asyncio
    async def test_fail_closed_blocks_when_guardian_unconfigured(self):
        """GUARDIAN_FAIL_CLOSED=1 without GUARDIAN_URL blocks the response."""
        result = InferenceResult(
            text='{"action_type": "scale"}',
            model="test",
        )
        with patch.dict("os.environ", {"GUARDIAN_FAIL_CLOSED": "1"}, clear=True):
            validated = await _validate_with_guardian(result)

        assert validated is None

    @pytest.mark.asyncio
    async def test_fail_closed_blocks_on_timeout(self):
        """GUARDIAN_FAIL_CLOSED=1 blocks when the sidecar is unreachable."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=Exception("timeout"))

        with patch.dict(
            "os.environ",
            {"GUARDIAN_URL": "http://localhost:8081", "GUARDIAN_FAIL_CLOSED": "1"},
        ):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is None

    @pytest.mark.asyncio
    async def test_fail_closed_blocks_on_non_200(self):
        """GUARDIAN_FAIL_CLOSED=1 blocks a sidecar error response (previously a silent pass-through)."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.json.return_value = {}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict(
            "os.environ",
            {"GUARDIAN_URL": "http://localhost:8081", "GUARDIAN_FAIL_CLOSED": "1"},
        ):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is None

    @pytest.mark.asyncio
    async def test_fail_open_still_passes_on_non_200(self):
        """Without the flag the historical fail-open posture is unchanged."""
        result = InferenceResult(
            text='{"terms": ["latency_cost"]}',
            model="test",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 503
        mock_resp.json.return_value = {}

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.dict("os.environ", {"GUARDIAN_URL": "http://localhost:8081"}):
            with patch("httpx.AsyncClient", return_value=mock_client):
                validated = await _validate_with_guardian(result)

        assert validated is not None

    @pytest.mark.asyncio
    async def test_fail_closed_ledger_entry_framework(self):
        """Fail-closed blocks are auditable: a ledger event name is used, and
        raw LLM text is not written to the ledger."""
        result = InferenceResult(
            text='{"action_type": "scale", "secret-marker": "do-not-leak"}',
            model="test",
        )
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=Exception("connect refused"))

        written: dict = {}

        class StubLedger:
            async def write_entry(self, event, payload, correlation_id=""):
                written["event"] = event
                written["payload"] = payload

        with patch.dict(
            "os.environ",
            {"GUARDIAN_URL": "http://localhost:8081", "GUARDIAN_FAIL_CLOSED": "1"},
        ):
            with patch("httpx.AsyncClient", return_value=mock_client):
                with patch("gcl.loop.ledger.LedgerClient", return_value=StubLedger()):
                    validated = await _validate_with_guardian(result)

        assert validated is None
        assert written["event"] == "gcl.honesty_boundary_fail_closed"
        assert "do-not-leak" not in str(written["payload"])
