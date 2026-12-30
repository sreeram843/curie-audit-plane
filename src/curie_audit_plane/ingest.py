"""Envelope for LLM transactions recorded by an external producer (live adapter).

The producer (curie-prediction-pipeline or curie-fhir) already ran the model; the audit plane
only seals what happened. Identifiers are tokenized before they reach the chain
and the model-visible context lives in the protected-content store.
"""

from __future__ import annotations

import json
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from curie_audit_plane.models.enums import GuardrailStatus
from curie_audit_plane.models.manifests import StructuredRationale

ExternalSource = Literal["curie-prediction-pipeline", "curie-fhir"]
ExternalWorkflow = Literal[
    "alert-narrative",
    "episode-narrative",
    "nurse-page-gate",
    "stewardship-classification",
    "uncertainty-context",
    "fhir-classification",
    "fhir-draft",
    "fhir-plausibility-judge",
    "fhir-fidelity-review",
]
ALLOWED_EXTERNAL_PROMPT_VERSIONS = frozenset(
    {
        "grp-alert-narrative.v1",
        "episode-narrative.v1",
        "jev-nurse-page.v1",
        "feedback-classify.v1",
        "uncertainty-context.v1",
        "fhir-classify.v1",
        "fhir-classify-jev.v1",
        "fhir-draft.v1",
        "fhir-judge.v1",
        "fhir-fidelity-review.v1",
    }
)
MAX_CONTEXT_BYTES = 256_000
_SHORT = 128


def strip_endpoint_credentials(endpoint: str) -> str:
    """Drop userinfo, query, and fragment so keys never reach the chain."""
    parts = urlsplit(endpoint.strip())
    if not parts.scheme or not parts.hostname:
        return ""
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExternalInput(_Strict):
    resource_type: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    resource_id: str = Field(min_length=1, max_length=256)


class ExternalModel(_Strict):
    model_id: str = Field(min_length=1, max_length=_SHORT)
    provider_id: str = Field(min_length=1, max_length=_SHORT)
    endpoint: str = Field(default="", max_length=512)
    model_version: str = Field(default="", max_length=_SHORT)
    prompt_version: str
    decoding_params: dict[str, float | int | str | bool | None] = Field(default_factory=dict)
    runtime: str = Field(min_length=1, max_length=64)

    @field_validator("prompt_version")
    @classmethod
    def _allowlisted(cls, value: str) -> str:
        if value not in ALLOWED_EXTERNAL_PROMPT_VERSIONS:
            raise ValueError("prompt_version is not allowlisted for external ingest")
        return value

    @field_validator("endpoint")
    @classmethod
    def _no_credentials(cls, value: str) -> str:
        return strip_endpoint_credentials(value) if value else ""


class ExternalGuardrail(_Strict):
    rule_id: str = Field(min_length=1, max_length=_SHORT)
    rule_version: str = Field(min_length=1, max_length=32)
    result: GuardrailStatus
    severity: Literal["info", "low", "medium", "high", "critical"] = "info"
    message: str = Field(default="", max_length=256)


class ExternalCall(_Strict):
    """The provider HTTP exchange as it happened. Deterministic stubs send none.

    ``request_body`` (exact JSON sent, no headers) and ``raw_output`` (the model's
    text before parsing) go to the protected-content store; only digests reach the
    chain. Provider reasoning text is never accepted, only whether it was present.
    """

    sent_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    http_status: int | None = Field(default=None, ge=100, le=599)
    finish_reason: str | None = Field(default=None, max_length=64)
    response_model: str | None = Field(default=None, max_length=_SHORT)
    response_id: str | None = Field(default=None, max_length=256)
    system_fingerprint: str | None = Field(default=None, max_length=_SHORT)
    system_prompt_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    reasoning_present: bool = False
    request_body: dict[str, object] | None = None
    raw_output: str | None = Field(default=None, max_length=MAX_CONTEXT_BYTES)

    @field_validator("request_body")
    @classmethod
    def _bounded(cls, value: dict[str, object] | None) -> dict[str, object] | None:
        if value is not None and len(json.dumps(value, default=str)) > MAX_CONTEXT_BYTES:
            raise ValueError("request_body exceeds size limit")
        return value


class ExternalTransaction(_Strict):
    source_system: ExternalSource
    workflow: ExternalWorkflow
    subject: str = Field(min_length=1, max_length=256)
    correlation_id: str = Field(min_length=1, max_length=256)
    inputs: list[ExternalInput] = Field(default_factory=list, max_length=500)
    model_context: dict[str, object]
    model: ExternalModel
    model_status: Literal["ok", "abstain", "error"] = "ok"
    token_usage: dict[str, int] = Field(default_factory=dict)
    call: ExternalCall | None = None
    output: StructuredRationale
    guardrails: list[ExternalGuardrail] = Field(min_length=1, max_length=50)

    @field_validator("model_context")
    @classmethod
    def _bounded(cls, value: dict[str, object]) -> dict[str, object]:
        if len(json.dumps(value, default=str)) > MAX_CONTEXT_BYTES:
            raise ValueError("model_context exceeds size limit")
        return value
