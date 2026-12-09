from __future__ import annotations

import json
import logging
import os
from typing import Optional

import httpx
from pydantic import BaseModel

from gcl.config import get_settings

logger = logging.getLogger(__name__)

_force_rules = False


class InferenceResult(BaseModel):
    text: str
    model: str
    usage: dict = {}


def set_force_rules(value: bool) -> None:
    global _force_rules
    _force_rules = value


def get_force_rules() -> bool:
    if _force_rules:
        return True
    return get_settings().force_deterministic


def is_inference_available() -> bool:
    if _force_rules:
        return False
    settings = get_settings()
    return bool(settings.llm_api_base)


def _fail_closed_enabled() -> bool:
    """Whether the Guardian honesty boundary is a hard gate.

    Default posture is fail-open and documented as such: without
    GUARDIAN_URL, or when the sidecar errors, times out, or answers with a
    non-200, the LLM response passes through and the GCL continues with its
    deterministic path.

    Set GUARDIAN_FAIL_CLOSED=1 to make the boundary fail-close instead: a
    response the sidecar cannot vouch for is blocked (returns None, which
    falls back to the deterministic path) and is recorded in the ledger.
    The deployment manifest sets this so the runtime posture matches the
    whitepaper claim that Guardian "enforces" the honesty boundary.
    """
    return os.environ.get("GUARDIAN_FAIL_CLOSED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


async def _record_boundary_event(
    event: str, reason: str, verdict_id: str, parsed: object
) -> None:
    """Best-effort ledger entry for a Guardian honesty-boundary decision."""
    try:
        from gcl.loop.ledger import LedgerClient

        ledger = LedgerClient()
        await ledger.write_entry(
            event,
            {
                "reason": reason,
                "verdict_id": verdict_id,
                "blocked_content_keys": list(parsed.keys()) if isinstance(parsed, dict) else [],
            },
            correlation_id="guardian-" + str(verdict_id or "unknown"),
        )
    except Exception:
        pass


async def _validate_with_guardian(result: InferenceResult) -> Optional[InferenceResult]:
    """Validate LLM response through Guardian sidecar. Returns None if blocked.

    Fail-open by default (see _fail_closed_enabled); fail-closed when
    GUARDIAN_FAIL_CLOSED is set.
    """
    guardian_url = os.environ.get("GUARDIAN_URL", "")
    fail_closed = _fail_closed_enabled()

    if not guardian_url:
        if fail_closed:
            logger.warning(
                "Guardian not configured (GUARDIAN_URL unset); blocking LLM "
                "response (fail-closed)"
            )
            await _record_boundary_event(
                "gcl.honesty_boundary_fail_closed",
                "guardian_unconfigured",
                "",
                {"raw_text": result.text},
            )
            return None
        return result

    try:
        parsed = json.loads(result.text)
    except (json.JSONDecodeError, ValueError):
        parsed = {"raw_text": result.text}

    # Guardian 0.3.0+ authenticates by default; send the configured
    # credential when one is provided (older guardians ignore the header).
    headers = {}
    api_key = os.environ.get("GUARDIAN_API_KEY", "")
    if api_key:
        headers["X-API-Key"] = api_key

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.post(
                f"{guardian_url}/validate",
                json={
                    "action": {"type": "llm_response", "response": parsed},
                },
                headers=headers,
            )
            if resp.status_code == 200:
                verdict = resp.json()
                if not verdict.get("allowed", True):
                    logger.warning(
                        "Guardian blocked LLM response (honesty boundary): %s",
                        verdict.get("reason", "unknown"),
                    )
                    await _record_boundary_event(
                        "gcl.honesty_boundary_violation",
                        verdict.get("reason", ""),
                        verdict.get("verdict_id", ""),
                        parsed,
                    )
                    return None
            else:
                # The sidecar answered but could not vouch for the response.
                if fail_closed:
                    logger.warning(
                        "Guardian returned HTTP %s; blocking LLM response (fail-closed)",
                        resp.status_code,
                    )
                    await _record_boundary_event(
                        "gcl.honesty_boundary_fail_closed",
                        f"guardian_http_{resp.status_code}",
                        "",
                        parsed,
                    )
                    return None
                logger.warning(
                    "Guardian returned HTTP %s; passing through (fail-open)",
                    resp.status_code,
                )
    except Exception as e:
        if fail_closed:
            logger.warning(
                "Guardian unavailable; blocking LLM response (fail-closed): %s", e
            )
            await _record_boundary_event(
                "gcl.honesty_boundary_fail_closed",
                "guardian_unreachable",
                "",
                parsed,
            )
            return None
        logger.debug("Guardian unavailable, passing through: %s", e)

    return result


async def infer(prompt: str, system: str = "") -> Optional[InferenceResult]:
    if _force_rules:
        return None
    settings = get_settings()
    if not settings.llm_api_base:
        return None

    headers = {}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
        response = await client.post(
            f"{settings.llm_api_base}/v1/chat/completions",
            headers=headers,
            json={"model": settings.llm_model, "messages": messages},
        )
        response.raise_for_status()
        data = response.json()
        choice = data["choices"][0]
        result = InferenceResult(
            text=choice["message"]["content"],
            model=data.get("model", settings.llm_model),
            usage=data.get("usage", {}),
        )

    return await _validate_with_guardian(result)
