"""Reads the open MIMIC-IV Clinical Database Demo on FHIR (100 patients, ODbL).

Only the open demo is accepted. Full MIMIC-IV is credentialed and is refused by
patient count. Records stay outside this repository; the folder is configured.
"""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

SOURCE_SYSTEM = "mimic-iv-fhir-demo"
MAX_DEMO_PATIENTS = 100
MAX_CONDITIONS = 15
MAX_MEDICATIONS = 15
MAX_LABS = 40
# Kept ahead of other labs, so a cap never drops kidney, blood count or perfusion results.
CORE_LABS = frozenset(
    {
        "Creatinine",
        "Urea Nitrogen",
        "Potassium",
        "Sodium",
        "Bicarbonate",
        "Glucose",
        "Hemoglobin",
        "White Blood Cells",
        "Platelet Count",
        "Lactate",
        "INR(PT)",
        "Bilirubin, Total",
        "Troponin T",
        "Albumin",
    }
)
_PREFIX = {
    "Patient": "patient",
    "Encounter": "enc",
    "Condition": "cond",
    "MedicationRequest": "med",
    "Observation": "obs",
}
_CLINICAL = ("Condition", "MedicationRequest", "Observation")

Resource = dict[str, Any]


class DemoDatasetError(ValueError):
    pass


@dataclass(frozen=True)
class EncounterSelection:
    bundle: Resource
    available: dict[str, int]
    included: dict[str, int]
    source_system: str = SOURCE_SYSTEM
    # Record types the model may see, in order. None keeps the default set.
    resource_types: tuple[str, ...] | None = None
    retrieval: bool = True
    # Set for the invented patients: code works out trends, ranges and gaps for this scope.
    chart_scope: str | None = None


@dataclass(frozen=True)
class _Index:
    patients: dict[str, Resource]
    encounters: dict[str, Resource]
    records: dict[str, dict[str, list[Resource]]]
    drug_names: dict[str, str]


def _ref_id(value: object) -> str:
    reference = value.get("reference") if isinstance(value, dict) else None
    return str(reference or "").rsplit("/", 1)[-1]


def _coding(concept: object) -> dict[str, Any]:
    codings = concept.get("coding") if isinstance(concept, dict) else None
    return codings[0] if codings else {}


def _concept(concept: object) -> Resource:
    coding = _coding(concept)
    text = str(coding.get("display") or coding.get("code") or "")
    return {"text": text}


def _short_id(resource_type: str, source_id: str) -> str:
    return f"{_PREFIX[resource_type]}-{source_id[:8]}"


def _limits(lab: Resource) -> tuple[Any, Any]:
    limits = (lab.get("referenceRange") or [{}])[0]
    return limits.get("low", {}).get("value"), limits.get("high", {}).get("value")


def _flag(lab: Resource) -> str:
    """"high" or "low" against the recorded reference range, else empty."""
    value = lab.get("valueQuantity", {}).get("value")
    low, high = _limits(lab)
    if not isinstance(value, int | float):
        return ""
    if high is not None and value > high:
        return "high"
    return "low" if low is not None and value < low else ""


def _select_labs(labs: list[Resource], question: str) -> list[Resource]:
    """First and latest result per test: named in the question, then core, then abnormal."""
    by_test: dict[str, list[Resource]] = defaultdict(list)
    for lab in labs:
        if lab.get("valueQuantity", {}).get("value") is not None:
            # By code, not name: blood and urine tests can share a name.
            by_test[str(_coding(lab.get("code")).get("code"))].append(lab)
    ranked = []
    for code, rows in by_test.items():
        rows.sort(key=lambda row: (str(row.get("effectiveDateTime")), row["id"]))
        pair = rows[:1] if len(rows) == 1 else [rows[0], rows[-1]]
        name = _concept(rows[0].get("code"))["text"]
        order = (
            name.lower() not in question.lower(),
            name not in CORE_LABS,
            not any(_flag(row) for row in pair),
            name,
            code,
        )
        ranked.append((order, pair))
    ranked.sort(key=lambda item: item[0])
    return [row for _, pair in ranked for row in pair][:MAX_LABS]


def _select_medications(orders: list[Resource], names: dict[str, str]) -> list[Resource]:
    """Most recent order per drug, most recent first."""
    latest: dict[str, Resource] = {}
    for order in sorted(orders, key=lambda row: (str(row.get("authoredOn")), row["id"])):
        name = names.get(_ref_id(order.get("medicationReference")))
        if name:
            latest[name] = order
    return sorted(latest.values(), key=lambda row: str(row.get("authoredOn")), reverse=True)[
        :MAX_MEDICATIONS
    ]


def _dosage(order: Resource) -> str:
    dosage = (order.get("dosageInstruction") or [{}])[0]
    quantity = (dosage.get("doseAndRate") or [{}])[0].get("doseQuantity", {})
    parts = [quantity.get("value"), quantity.get("unit"), _coding(dosage.get("route")).get("code")]
    return " ".join(str(part) for part in parts if part is not None)


def _quantity(value: Resource) -> Resource:
    return {key: value[key] for key in ("value", "unit") if key in value}


def _when(observation: Resource) -> str:
    """Date for a lab; date and time for vital signs, which repeat within a day."""
    codes = {
        coding.get("code")
        for category in observation.get("category") or []
        for coding in category.get("coding") or []
    }
    length = 16 if "vital-signs" in codes else 10
    return str(observation.get("effectiveDateTime", ""))[:length].replace("T", " ")


def describe(resource: Resource) -> str:
    """One readable line per record, for reviewers checking a citation."""
    kind = resource.get("resourceType")
    if kind == "AllergyIntolerance":
        return f"Allergy: {resource['code']['text']}"
    if kind == "DocumentReference":
        when = str(resource.get("date", ""))[:16].replace("T", " ")
        return f"{resource['type']['text']}, {when}: {resource.get('description', '')}"
    if kind == "Observation" and resource.get("component"):
        top, bottom = (part["valueQuantity"] for part in resource["component"][:2])
        low, high = _limits(resource["component"][0])
        flag = _flag(resource["component"][0])
        note = f"systolic {flag}, " if flag else ""
        return (
            f"{resource['code']['text']} {top['value']}/{bottom['value']} {top['unit']} "
            f"({note}systolic reference {low} to {high}), {_when(resource)}"
        )
    if kind == "Observation":
        value = resource.get("valueQuantity", {})
        low, high = _limits(resource)
        flag = f"{_flag(resource)}, " if _flag(resource) else ""
        span = f" ({flag}reference {low} to {high})" if low is not None and high is not None else ""
        when = _when(resource)
        measured = f"{value.get('value')} {value.get('unit', '')}".strip()
        return f"{resource['code']['text']} {measured}{span}, {when}"
    if kind == "MedicationRequest":
        dose = (resource.get("dosageInstruction") or [{}])[0].get("text", "")
        when = str(resource.get("authoredOn", ""))[:10]
        return f"{resource['medicationCodeableConcept']['text']} {dose}, {when}".replace(" ,", ",")
    if kind == "Condition":
        return str(resource["code"]["text"])
    if kind == "Encounter":
        period = resource.get("period", {})
        return f"Encounter {str(period.get('start'))[:10]} to {str(period.get('end'))[:10]}"
    return f"{kind}: {resource.get('gender', 'unknown')}, born {resource.get('birthDate', 'unknown')}"


class MimicDemo:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._cached: _Index | None = None
        self._lock = Lock()

    def _rows(self, name: str) -> Iterator[Resource]:
        path = self.root / "fhir" / f"Mimic{name}.ndjson.gz"
        if not path.is_file():
            raise DemoDatasetError(f"MIMIC-IV FHIR demo file is missing: {path.name}")
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            for line in handle:
                yield json.loads(line)

    def _index(self) -> _Index:
        with self._lock:
            if self._cached is None:
                self._cached = self._load()
            return self._cached

    def _load(self) -> _Index:
        patients = {row["id"]: row for row in self._rows("Patient")}
        if len(patients) > MAX_DEMO_PATIENTS:
            raise DemoDatasetError("only the open 100-patient MIMIC-IV demo is accepted")
        encounters = {row["id"]: row for row in self._rows("Encounter")}
        records: dict[str, dict[str, list[Resource]]] = defaultdict(lambda: defaultdict(list))
        for name in ("Condition", "MedicationRequest", "ObservationLabevents"):
            for row in self._rows(name):
                encounter_id = _ref_id(row.get("encounter"))
                if encounter_id in encounters:
                    records[encounter_id][row["resourceType"]].append(row)
        drug_names = {
            row["id"]: str(item["value"])
            for row in self._rows("Medication")
            for item in row.get("identifier", [])
            if str(item.get("system", "")).endswith("mimic-medication-name")
        }
        return _Index(patients, encounters, records, drug_names)

    def list_encounters(self) -> list[dict[str, object]]:
        index = self._index()
        rows = []
        for encounter_id, encounter in index.encounters.items():
            patient = index.patients[_ref_id(encounter.get("subject"))]
            start = str(encounter["period"]["start"])
            birth = str(patient["birthDate"])
            age = int(start[:4]) - int(birth[:4]) - (start[5:10] < birth[5:10])
            rows.append(
                {
                    "encounter_id": encounter_id,
                    "label": f"{str(patient.get('gender', 'unknown')).capitalize()}, {age}",
                    "counts": {kind: len(index.records[encounter_id][kind]) for kind in _CLINICAL},
                }
            )
        return sorted(rows, key=lambda row: str(row["encounter_id"]))

    def select(self, encounter_id: str, question: str = "") -> EncounterSelection:
        index = self._index()
        encounter = index.encounters[encounter_id]
        patient = index.patients[_ref_id(encounter.get("subject"))]
        available = index.records[encounter_id]
        chosen = {
            "Condition": available["Condition"][:MAX_CONDITIONS],
            "MedicationRequest": _select_medications(available["MedicationRequest"], index.drug_names),
            "Observation": _select_labs(available["Observation"], question),
        }
        subject = {"reference": f"Patient/{_short_id('Patient', patient['id'])}"}
        entries = [
            (patient, {"gender": patient.get("gender"), "birthDate": patient.get("birthDate")}),
            (
                encounter,
                {
                    "status": encounter.get("status"),
                    "class": encounter.get("class"),
                    "subject": subject,
                    "period": encounter.get("period"),
                },
            ),
        ]
        entries += [(row, {"code": _concept(row.get("code")), "subject": subject}) for row in chosen["Condition"]]
        entries += [
            (
                row,
                {
                    "status": row.get("status"),
                    "intent": row.get("intent"),
                    "authoredOn": row.get("authoredOn"),
                    "medicationCodeableConcept": {
                        "text": index.drug_names[_ref_id(row.get("medicationReference"))]
                    },
                    "subject": subject,
                    "dosageInstruction": [{"text": _dosage(row)}],
                },
            )
            for row in chosen["MedicationRequest"]
        ]
        entries += [
            (
                row,
                {
                    "status": row.get("status"),
                    "code": _concept(row.get("code")),
                    "subject": subject,
                    "effectiveDateTime": row.get("effectiveDateTime"),
                    "valueQuantity": _quantity(row["valueQuantity"]),
                    "referenceRange": [
                        {side: _quantity(limits[side]) for side in ("low", "high") if side in limits}
                        for limits in row.get("referenceRange", [])[:1]
                    ],
                },
            )
            for row in chosen["Observation"]
        ]
        resources = [
            {
                "fullUrl": f"urn:uuid:{source['id']}",
                "resource": {
                    "resourceType": source["resourceType"],
                    "id": _short_id(source["resourceType"], source["id"]),
                    **fields,
                },
            }
            for source, fields in entries
        ]
        ids = [entry["resource"]["id"] for entry in resources]
        if len(ids) != len(set(ids)):
            raise DemoDatasetError("shortened record ids collide in this encounter")
        return EncounterSelection(
            bundle={"resourceType": "Bundle", "type": "collection", "entry": resources},
            available={kind: len(available[kind]) for kind in _CLINICAL},
            included={kind: len(chosen[kind]) for kind in _CLINICAL},
        )
