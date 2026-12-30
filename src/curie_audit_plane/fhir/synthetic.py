"""Invented patients for the public chat. The web app draws its charts from the same file."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from curie_audit_plane.fhir.context import RESOURCE_ORDER
from curie_audit_plane.fhir.loader import iter_resources
from curie_audit_plane.fhir.mimic_demo import EncounterSelection

SOURCE_SYSTEM = "curie-synthetic-chart"
CHART_TYPES = (*RESOURCE_ORDER, "AllergyIntolerance", "DocumentReference")
DEFAULT_PATIENTS = Path(__file__).resolve().parents[3] / "fixtures/chat/patients.json"
# Direct identifiers stay out of everything the model reads and the store keeps.
_IDENTIFYING = ("name", "identifier")


def _counts(bundle: dict[str, Any]) -> dict[str, int]:
    return dict(Counter(str(item["resourceType"]) for item in iter_resources(bundle)))


def _in_scope(resource: dict[str, Any], scope: str) -> bool:
    kind = resource["resourceType"]
    if scope == "vitals":
        if kind == "Observation":
            return resource["category"][0]["coding"][0]["code"] == "vital-signs"
        return kind in {"Patient", "Encounter", "DocumentReference"}
    return True


class SyntheticPatients:
    def __init__(self, path: Path = DEFAULT_PATIENTS) -> None:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))["patients"]
        self._bundles: dict[str, dict[str, Any]] = {row["id"]: row["bundle"] for row in rows}

    def __contains__(self, patient_id: str) -> bool:
        return patient_id in self._bundles

    def select(self, patient_id: str, scope: str = "all") -> EncounterSelection:
        """Everything on the chart, or only what one workflow needs."""
        bundle = self._bundles[patient_id]
        entries = [
            {
                **entry,
                "resource": {
                    key: value
                    for key, value in entry["resource"].items()
                    if entry["resource"]["resourceType"] != "Patient" or key not in _IDENTIFYING
                },
            }
            for entry in bundle["entry"]
            if _in_scope(entry["resource"], scope)
        ]
        chosen = {**bundle, "entry": entries}
        return EncounterSelection(
            bundle=chosen,
            available=_counts(bundle),
            included=_counts(chosen),
            source_system=SOURCE_SYSTEM,
            resource_types=CHART_TYPES,
            retrieval=False,
            chart_scope=scope,
        )
