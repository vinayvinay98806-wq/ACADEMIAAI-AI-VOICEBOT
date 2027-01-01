"""Typed error envelope models."""

from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field


class ErrorDetail(BaseModel):
    """Structured details of an application error."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "code": "NOT_FOUND",
                "message": "Session not found with ID: sess-unknown",
                "request_id": "req-9b8a7c6d5e",
                "details": {"session_id": "sess-unknown"},
            }
        }
    )

    code: str = Field(..., description="Machine-readable error code (e.g. NOT_FOUND)")
    message: str = Field(..., description="Safe, client-facing error description")
    request_id: Optional[str] = Field(None, description="Associated request ID")
    details: Optional[Any] = Field(None, description="Optional metadata or validation error list")


class ErrorEnvelope(BaseModel):
    """Standardized top-level error response envelope."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": False,
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request payload validation failed.",
                    "request_id": "req-0987654321",
                    "details": [
                        {
                            "field": "body -> ttl_seconds",
                            "issue": "Input should be greater than 0",
                            "type": "greater_than",
                        }
                    ],
                },
            }
        }
    )

    success: bool = Field(False, description="Always False for error responses")
    error: ErrorDetail = Field(..., description="Detailed error payload")
