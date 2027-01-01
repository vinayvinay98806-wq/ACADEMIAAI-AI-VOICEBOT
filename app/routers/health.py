"""Health and readiness endpoints with aggregated component health monitoring."""

import asyncio
import time
from typing import Any, Dict
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.gateways.factory import (
    get_audio_gateway,
    get_reasoning_gateway,
    get_transcription_gateway,
    get_workflow_gateway,
)
from app.gateways.protocols import (
    AudioGatewayProtocol,
    ReasoningGatewayProtocol,
    TranscriptionGatewayProtocol,
    WorkflowGatewayProtocol,
)
from app.models.health import HealthResponse, ReadinessResponse
from app.repositories.in_memory_session import (
    InMemorySessionRepository,
    get_session_repository,
)

router = APIRouter(tags=["Health & Readiness"])


class AggregatedHealthResponse(BaseModel):
    """Detailed component health aggregation report."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "status": "ready",
                "timestamp": "2026-12-26T10:00:00+00:00",
                "service": "Academiaai AI Voicebot Backend",
                "summary": {
                    "overall_status": "ready",
                    "total_components": 12,
                    "healthy_count": 12,
                    "degraded_count": 0,
                },
                "components": {
                    "w5_backend": {
                        "status": "ready",
                        "version": "0.1.0",
                        "mode": "mock",
                        "latency_ms": 0.0,
                        "adapter_type": "internal",
                    },
                    "session_repository": {
                        "status": "ready",
                        "latency_ms": 0.0,
                        "adapter_type": "in_memory",
                    },
                    "audio_gateway": {
                        "status": "ready",
                        "provider": "MockAudioGatewayAdapter",
                        "adapter_type": "mock",
                        "sample_rate_hz": 16000,
                        "vad": "deterministic_threshold",
                        "latency_ms": 0.12,
                    },
                    "transcription_gateway": {
                        "status": "ready",
                        "provider": "MockTranscriptionGatewayAdapter",
                        "adapter_type": "mock",
                        "supported_languages": ["en-US", "es-ES", "hi-IN"],
                        "latency_ms": 0.09,
                    },
                    "reasoning_gateway": {
                        "status": "ready",
                        "provider": "MockReasoningGatewayAdapter",
                        "adapter_type": "mock",
                        "model_version": "v1.2-deterministic",
                        "latency_ms": 0.08,
                    },
                    "workflow_gateway": {
                        "status": "ready",
                        "provider": "MockWorkflowGatewayAdapter",
                        "adapter_type": "mock",
                        "tool_registry": ["academic_lookup", "student_status_update"],
                        "latency_ms": 0.07,
                    },
                    "event_stream": {
                        "status": "ready",
                        "latency_ms": 0.0,
                        "adapter_type": "internal",
                    },
                },
            }
        }
    )

    status: str = Field(..., description="Overall health status: ready, degraded, or not_ready")
    timestamp: str = Field(..., description="UTC ISO timestamp of the health inspection")
    service: str = Field(..., description="Service identifier")
    summary: Dict[str, Any] = Field(default_factory=dict, description="Summary counters and health metrics")
    components: Dict[str, Dict[str, Any]] = Field(..., description="Individual component diagnostics")


async def _probe_component(name: str, coro, timeout_seconds: float = 1.5) -> Dict[str, Any]:
    """Execute a component health probe with timeout protection."""
    start = time.perf_counter()
    try:
        res = await asyncio.wait_for(coro, timeout=timeout_seconds)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        res["latency_ms"] = latency_ms
        res.setdefault("adapter_type", "mock")
        return res
    except asyncio.TimeoutError:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "degraded",
            "error": f"{name} probe timed out after {timeout_seconds}s",
            "latency_ms": latency_ms,
            "adapter_type": "mock",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "unavailable",
            "error": f"{name} probe failed ({exc.__class__.__name__})",
            "latency_ms": latency_ms,
            "adapter_type": "unknown",
        }


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Service Liveness Check",
    description="Returns lightweight process health status, runtime mode, and version.",
    responses={
        200: {
            "description": "Service process is alive and healthy.",
            "content": {
                "application/json": {
                    "example": {
                        "status": "healthy",
                        "timestamp": "2026-12-26T10:00:00+00:00",
                        "service": "Academiaai AI Voicebot Backend",
                        "version": "0.1.0",
                        "mode": "mock",
                    }
                }
            },
        }
    },
)
async def health_check(
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Lightweight liveness probe ensuring process is alive."""
    return HealthResponse(
        status="healthy",
        service=settings.app_name,
        version=settings.version,
        mode="mock" if settings.mock_mode else "production",
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    status_code=status.HTTP_200_OK,
    summary="Service Readiness Probe with Component Aggregation",
    description="Aggregates component readiness across all module gateways and repository.",
    responses={
        200: {
            "description": "Aggregated readiness status across repository and gateways.",
            "content": {
                "application/json": {
                    "examples": {
                        "ready": {
                            "summary": "All dependencies ready",
                            "value": {
                                "status": "ready",
                                "timestamp": "2026-12-26T10:00:00+00:00",
                                "service": "Academiaai AI Voicebot Backend",
                                "dependencies": {
                                    "session_repository": "ready",
                                    "mock_provider": "ready",
                                    "audio_gateway": "ready",
                                    "transcription_gateway": "ready",
                                    "reasoning_gateway": "ready",
                                    "workflow_gateway": "ready",
                                    "event_stream": "ready",
                                },
                            },
                        },
                        "degraded": {
                            "summary": "One gateway degraded",
                            "value": {
                                "status": "degraded",
                                "timestamp": "2026-12-26T10:00:00+00:00",
                                "service": "Academiaai AI Voicebot Backend",
                                "dependencies": {
                                    "session_repository": "ready",
                                    "mock_provider": "ready",
                                    "audio_gateway": "ready",
                                    "transcription_gateway": "ready",
                                    "reasoning_gateway": "degraded",
                                    "workflow_gateway": "ready",
                                    "event_stream": "ready",
                                },
                            },
                        },
                    }
                }
            },
        }
    },
)
async def readiness_check(
    settings: Settings = Depends(get_settings),
    repository: InMemorySessionRepository = Depends(get_session_repository),
    audio_gw: AudioGatewayProtocol = Depends(get_audio_gateway),
    transcription_gw: TranscriptionGatewayProtocol = Depends(get_transcription_gateway),
    reasoning_gw: ReasoningGatewayProtocol = Depends(get_reasoning_gateway),
    workflow_gw: WorkflowGatewayProtocol = Depends(get_workflow_gateway),
) -> ReadinessResponse:
    """Readiness probe aggregating internal repository and module gateway statuses."""
    repo_status = "ready" if repository is not None else "unavailable"

    # Query gateway components with timeout safety
    audio_res = await _probe_component("audio_gateway", audio_gw.check_health())
    trans_res = await _probe_component("transcription_gateway", transcription_gw.check_health())
    rsn_res = await _probe_component("reasoning_gateway", reasoning_gw.check_health())
    wf_res = await _probe_component("workflow_gateway", workflow_gw.check_health())

    # Map to dependencies dict
    dependencies = {
        "session_repository": repo_status,
        "mock_provider": "ready" if settings.mock_mode else "disabled",
        "audio_gateway": audio_res.get("status", "unavailable"),
        "transcription_gateway": trans_res.get("status", "unavailable"),
        "reasoning_gateway": rsn_res.get("status", "unavailable"),
        "workflow_gateway": wf_res.get("status", "unavailable"),
        "event_stream": "ready" if repo_status == "ready" else "unavailable",
    }

    # Evaluate overall status
    if repo_status != "ready":
        overall_status = "not_ready"
    elif any(s in ("degraded", "unavailable") for s in [
        dependencies["audio_gateway"],
        dependencies["transcription_gateway"],
        dependencies["reasoning_gateway"],
        dependencies["workflow_gateway"],
    ]):
        overall_status = "degraded"
    else:
        overall_status = "ready"

    return ReadinessResponse(
        status=overall_status,
        service=settings.app_name,
        dependencies=dependencies,
    )


@router.get(
    "/health/aggregated",
    response_model=AggregatedHealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Detailed Aggregated Component Health",
    description="Returns detailed diagnostics for all internal subsystems and gateway adapters.",
    responses={
        200: {
            "description": "Component-level diagnostic breakdown and summary counters.",
            "content": {
                "application/json": {
                    "example": {
                        "status": "ready",
                        "timestamp": "2026-12-26T10:00:00+00:00",
                        "service": "Academiaai AI Voicebot Backend",
                        "summary": {
                            "overall_status": "ready",
                            "total_components": 12,
                            "healthy_count": 12,
                            "degraded_count": 0,
                        },
                        "components": {
                            "w5_backend": {
                                "status": "ready",
                                "version": "0.1.0",
                                "mode": "mock",
                                "latency_ms": 0.0,
                                "adapter_type": "internal",
                            },
                            "session_repository": {
                                "status": "ready",
                                "latency_ms": 0.0,
                                "adapter_type": "in_memory",
                            },
                            "audio_gateway": {
                                "status": "ready",
                                "provider": "MockAudioGatewayAdapter",
                                "adapter_type": "mock",
                                "latency_ms": 0.12,
                            },
                        },
                    }
                }
            },
        }
    },
)
async def aggregated_health(
    settings: Settings = Depends(get_settings),
    repository: InMemorySessionRepository = Depends(get_session_repository),
    audio_gw: AudioGatewayProtocol = Depends(get_audio_gateway),
    transcription_gw: TranscriptionGatewayProtocol = Depends(get_transcription_gateway),
    reasoning_gw: ReasoningGatewayProtocol = Depends(get_reasoning_gateway),
    workflow_gw: WorkflowGatewayProtocol = Depends(get_workflow_gateway),
) -> AggregatedHealthResponse:
    """Detailed health probe returning rich diagnostic structures for every subsystem."""
    from datetime import datetime, timezone

    audio_res = await _probe_component("audio_gateway", audio_gw.check_health())
    trans_res = await _probe_component("transcription_gateway", transcription_gw.check_health())
    rsn_res = await _probe_component("reasoning_gateway", reasoning_gw.check_health())
    wf_res = await _probe_component("workflow_gateway", workflow_gw.check_health())

    components = {
        "w5_backend": {"status": "ready", "version": settings.version, "mode": "mock" if settings.mock_mode else "prod", "latency_ms": 0.0, "adapter_type": "internal"},
        "session_repository": {"status": "ready" if repository is not None else "unavailable", "latency_ms": 0.0, "adapter_type": "in_memory"},
        "SessionRepository": {"status": "ready" if repository is not None else "unavailable", "latency_ms": 0.0, "adapter_type": "in_memory"},
        "audio_gateway": audio_res,
        "W1_Audio": audio_res,
        "transcription_gateway": trans_res,
        "W2_STT": trans_res,
        "reasoning_gateway": rsn_res,
        "W3_ContextReasoning": rsn_res,
        "workflow_gateway": wf_res,
        "W4_Workflow": wf_res,
        "event_stream": {"status": "ready", "latency_ms": 0.0, "adapter_type": "internal"},
    }

    if any(c.get("status") in ("degraded", "unavailable") for c in components.values()):
        overall = "degraded" if components["session_repository"]["status"] == "ready" else "not_ready"
    else:
        overall = "ready"

    summary = {
        "overall_status": overall,
        "total_components": len(components),
        "healthy_count": sum(1 for c in components.values() if c.get("status") in ("ready", "healthy")),
        "degraded_count": sum(1 for c in components.values() if c.get("status") in ("degraded", "unavailable")),
    }

    return AggregatedHealthResponse(
        status=overall,
        timestamp=datetime.now(timezone.utc).isoformat(),
        service=settings.app_name,
        summary=summary,
        components=components,
    )
