import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from curie_audit_plane.fhir.loader import iter_resources
from curie_audit_plane.fhir.mimic_demo import describe
from curie_audit_plane.fhir.trends import (
    chart_facts,
    note_sections,
    summary_sections,
    trend_records,
)
from curie_audit_plane.integrity.canonical import canonicalize
from curie_audit_plane.integrity.hashing import sha256_hex
from curie_audit_plane.models.manifests import TransformationRecord
from curie_audit_plane.store.content import ProtectedContentStore

RESOURCE_ORDER = [
    "Patient",
    "Encounter",
    "Condition",
    "MedicationRequest",
    "Observation",
    "DiagnosticReport",
]
ALLOWED_TYPES = set(RESOURCE_ORDER)


@dataclass(frozen=True)
class ContextManifest:
    content_ref: str
    digest: str
    serialization: str = "application/json"


def _store_json(store: ProtectedContentStore, value: object, media_type: str) -> tuple[str, str]:
    payload = canonicalize(value)
    ref = store.put(payload, media_type)
    return ref, store.digest_of(payload)


def _record(
    *,
    name: str,
    version: str,
    params: dict[str, object],
    inputs: list[Any],
    outputs: object,
    store: ProtectedContentStore,
) -> TransformationRecord:
    input_refs = [_store_json(store, item, "application/fhir+json")[0] for item in inputs]
    output_ref, output_digest = _store_json(store, outputs, "application/json")
    return TransformationRecord(
        operation_id=name,
        operation_name=name,
        code_version=version,
        parameters_digest=sha256_hex(canonicalize(params)),
        input_refs=input_refs,
        output_ref=output_ref,
        output_digest=output_digest,
    )


def _normalize_resource(resource: dict[str, Any]) -> dict[str, Any]:
    clone = resource
    for key in ("code", "medicationCodeableConcept"):
        concept = clone.get(key)
        if isinstance(concept, dict) and not concept.get("text"):
            coding = concept.get("coding") or []
            if coding and isinstance(coding[0], dict):
                concept = {**concept, "text": coding[0].get("display") or coding[0].get("code")}
                clone = {**clone, key: concept}
    return clone


def apply_transformations(
    bundle: dict[str, Any],
    store: ProtectedContentStore,
    resource_types: Sequence[str] = RESOURCE_ORDER,
) -> list[TransformationRecord]:
    order = list(resource_types)
    resources = iter_resources(bundle)
    filtered = [resource for resource in resources if resource.get("resourceType") in order]
    records = [
        _record(
            name="filter_resource_types",
            version="filter.v1",
            params={"keep": order},
            inputs=resources,
            outputs=filtered,
            store=store,
        )
    ]
    normalized = [_normalize_resource(resource) for resource in filtered]
    records.append(
        _record(
            name="normalize_codes",
            version="normalize.v1",
            params={"rule": "fill_code_text"},
            inputs=filtered,
            outputs=normalized,
            store=store,
        )
    )
    ordered = sorted(
        normalized,
        key=lambda resource: (
            order.index(resource["resourceType"]),
            str(resource.get("id", "")),
        ),
    )
    records.append(
        _record(
            name="order_context_window",
            version="order.v1",
            params={"order": order},
            inputs=normalized,
            outputs=ordered,
            store=store,
        )
    )
    return records


_FILLED_SECTIONS = {"handoff": note_sections, "summary": summary_sections}


def bind_question(
    bundle: dict[str, Any],
    question: str,
    store: ProtectedContentStore,
    resource_types: Sequence[str] = RESOURCE_ORDER,
    chart_scope: str | None = None,
) -> TransformationRecord:
    """Join the question to one readable line per record, so one digest covers both.

    With a chart scope, code does the arithmetic first: repeated readings become one line
    that states how they changed, facts say what is out of range or missing, and a handoff
    note or summary gets the sections the chart already answers. A small model gets these wrong.
    """
    ordered = json.loads(store.get(apply_transformations(bundle, store, resource_types)[-1].output_ref))
    outputs: dict[str, Any] = {"question": question}
    if chart_scope:
        outputs["records"] = trend_records(ordered)
        outputs["facts"] = chart_facts(ordered, chart_scope)
        if chart_scope in _FILLED_SECTIONS:
            outputs["note"] = _FILLED_SECTIONS[chart_scope](ordered)
    else:
        outputs["records"] = [
            {"id": item["id"], "type": item["resourceType"], "text": describe(item)} for item in ordered
        ]
    return _record(
        name="summarize_trends" if chart_scope else "bind_question",
        version="trends.v4" if chart_scope else "question.v1",
        params={"shape": list(outputs), "record": ["id", "type", "text"]},
        inputs=[ordered],
        outputs=outputs,
        store=store,
    )


def context_records(context: object) -> list[dict[str, Any]]:
    """Records in a context payload, with or without a bound question."""
    records = context.get("records") if isinstance(context, dict) else context
    return [item for item in records or [] if isinstance(item, dict)]


def build_context(bundle: dict[str, Any], store: ProtectedContentStore) -> ContextManifest:
    records = apply_transformations(bundle, store)
    last = records[-1]
    return ContextManifest(content_ref=last.output_ref, digest=last.output_digest)
