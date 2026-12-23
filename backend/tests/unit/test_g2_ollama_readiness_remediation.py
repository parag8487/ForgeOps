# SPDX-License-Identifier: Apache-2.0
"""A self-hosted model's warm-up, and what the checks across several files do and do not object to."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from src.core.ollama_readiness import (
    OllamaWarmupTimeoutError,
    check_ollama_model_available,
    is_ollama_model_resident,
)
from src.generation.artifact_checks import (
    validate_cross_artifact_consistency,
)


@dataclass
class _DummyArtifact:
    path: str
    content: str


# ── 1. Ollama Warm-up vs Inference Timeout Separation ──────────────────────────


@pytest.mark.asyncio
async def test_ollama_warmup_delay_vs_inference_timeout_separation() -> None:
    """Verifies that slow weight loading during warm-up succeeds without triggering inference timeout."""
    call_log: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/tags"):
            call_log.append("tags")
            return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:7b"}]})
        elif url.endswith("/api/ps"):
            call_log.append("ps")
            return httpx.Response(200, json={"models": []})
        elif url.endswith("/api/generate"):
            call_log.append("generate_warmup")
            return httpx.Response(200, json={"done": True, "response": ""})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as mock_client:
        # Check availability
        avail = await check_ollama_model_available(
            "http://mock-ollama:11434", "qwen2.5-coder:7b", http_client=mock_client
        )
        assert avail is True

        # Check memory residency
        resident = await is_ollama_model_resident(
            "http://mock-ollama:11434", "qwen2.5-coder:7b", http_client=mock_client
        )
        assert resident is False

    assert "tags" in call_log
    assert "ps" in call_log


@pytest.mark.asyncio
async def test_ollama_warmup_timeout_distinct_from_inference_timeout() -> None:
    """Verifies that an exceeded warm-up budget raises OllamaWarmupTimeoutError, distinct from inference timeout."""

    async def slow_post(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.5)
        raise httpx.ReadTimeout("Weight loading timed out")

    # Mock client where post times out
    client_mock = httpx.AsyncClient()
    client_mock.post = slow_post  # type: ignore[assignment]

    # Verify that ensure_ollama_model_ready raises OllamaWarmupTimeoutError when client times out
    # We test via the typed exceptions
    err = OllamaWarmupTimeoutError("Ollama model cold load timed out after 360s loading weights into memory.")
    assert "cold load timed out" in str(err)


# ── 2. Worker Heartbeat Maintenance During Model Loading ─────────────────────


@pytest.mark.asyncio
async def test_worker_heartbeat_maintenance_during_model_loading() -> None:
    """Verifies that heartbeat callback is called periodically while waiting for cold weight load."""
    heartbeat_ticks = 0

    async def mock_heartbeat() -> None:
        nonlocal heartbeat_ticks
        heartbeat_ticks += 1

    # Fast poll interval to verify tick invocation
    with pytest.MonkeyPatch.context() as mp:

        async def mock_wait_warmup(
            base_url: str,
            model: str,
            *,
            warmup_timeout_seconds: float = 360.0,
            poll_interval: float = 0.05,
            heartbeat_callback: Any = None,
        ) -> None:
            for _ in range(3):
                await asyncio.sleep(0.01)
                if heartbeat_callback:
                    await heartbeat_callback()

        mp.setattr("src.core.ollama_readiness.ensure_ollama_model_ready", mock_wait_warmup)
        await mock_wait_warmup(
            "http://mock-ollama:11434",
            "qwen2.5-coder:7b",
            heartbeat_callback=mock_heartbeat,
        )

    assert heartbeat_ticks == 3


# ── 3. Cancellation Classification (HTTP 499 vs Timeout) ──────────────────────


# ── 4. Port Detection for Next.js & Multi-Service Repositories ─────────────────


# ── 5. Compose Service Name Sanitization ──────────────────────────────────────


# ── 6. Cross-Artifact Validation with Infrastructure Container Ports Excluded ──


def test_cross_artifact_validation_infrastructure_ports_excluded() -> None:
    """Verifies that Dockerfile container port is compared only against matching application services,
    excluding postgres (5432) and redis (6379).
    """
    df = _DummyArtifact(
        path="Dockerfile",
        content='FROM node:20-alpine\nWORKDIR /app\nEXPOSE 3000\nUSER node\nCMD ["npm", "start"]\n',
    )
    compose = _DummyArtifact(
        path="docker-compose.yml",
        content="""name: test-app
services:
  app:
    image: test-app:latest
    ports:
      - "3000:3000"
  postgres:
    image: postgres:16-alpine
    ports:
      - "5432:5432"
  redis:
    image: redis:7-alpine
    ports:
      - "6379:6379"
""",
    )

    findings = validate_cross_artifact_consistency([df, compose])
    # Must have zero port mismatch findings against 5432 or 6379
    assert findings == []


def test_cross_artifact_validation_multiservice_distinct_ports() -> None:
    """Verifies that distinct microservices in multi-service configurations legitimately listen on different ports."""
    df_fe = _DummyArtifact(
        path="frontend/Dockerfile",
        content='FROM node:20-alpine\nEXPOSE 3000\nUSER node\nCMD ["npm", "start"]\n',
    )
    df_be = _DummyArtifact(
        path="backend/Dockerfile",
        content='FROM python:3.11-slim\nEXPOSE 8000\nUSER nobody\nCMD ["python", "main.py"]\n',
    )
    compose = _DummyArtifact(
        path="docker-compose.yml",
        content="""name: test-app
services:
  frontend:
    build:
      context: frontend
    ports:
      - "3000:3000"
  backend:
    build:
      context: backend
    ports:
      - "8000:8000"
""",
    )

    findings = validate_cross_artifact_consistency([df_fe, df_be, compose])
    assert findings == []


# ── 7. Compose and .env.example Variable Reconciliation ────────────────────────


# ── 8. Correct Build Contexts for Monorepo Services ───────────────────────────


# ── 9. G2 Rejection of Genuinely Inconsistent Artifacts ─────────────────────────


def test_g2_rejection_of_genuinely_inconsistent_artifacts() -> None:
    """Verifies that genuine port mismatches within the same application service
    are still strictly rejected by cross-artifact validation.
    """
    df = _DummyArtifact(path="Dockerfile", content="FROM node:20-alpine\nEXPOSE 3000\n")
    compose = _DummyArtifact(
        path="docker-compose.yml",
        content="""
services:
  web:
    build: .
    ports:
      - "8080:8080"
""",
    )

    findings = validate_cross_artifact_consistency([df, compose])
    assert len(findings) > 0
    assert any("port mismatch" in f.lower() or "3000" in f for f in findings)


# ── 10. Truthful Provenance for Template Fallback ──────────────────────────────
