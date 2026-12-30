"""Writes invented records in the MIMIC-IV FHIR demo layout. No real demo rows."""

import gzip
import json
from pathlib import Path

PATIENT = "aaaaaaaa-0000-5000-8000-000000000001"
ENCOUNTER = "bbbbbbbb-0000-5000-8000-000000000001"
MED = "cccccccc-0000-5000-8000-000000000001"


def _write(root: Path, name: str, rows: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with gzip.open(root / f"Mimic{name}.ndjson.gz", "wt", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row) + "\n" for row in rows)


def _lab(index: int, name: str, value: float, when: str, high: float = 1.1) -> dict:
    return {
        "resourceType": "Observation",
        "id": f"{index:08x}-0000-5000-8000-00000000000a",
        "status": "final",
        "code": {"coding": [{"code": name, "display": name}]},
        "subject": {"reference": f"Patient/{PATIENT}"},
        "encounter": {"reference": f"Encounter/{ENCOUNTER}"},
        "effectiveDateTime": when,
        "valueQuantity": {"value": value, "unit": "mg/dL"},
        "referenceRange": [{"low": {"value": 0.4}, "high": {"value": high}}],
        "identifier": [{"value": "605"}],
    }


def write_demo(root: Path, *, patients: int = 1, extra_labs: int = 0, extra_abnormal: bool = False) -> Path:
    fhir = root / "fhir"
    _write(
        fhir,
        "Patient",
        [
            {
                "resourceType": "Patient",
                "id": PATIENT if index == 0 else f"{index:08x}-1111-5000-8000-000000000001",
                "gender": "female",
                "birthDate": "2083-04-10",
                "name": [{"family": "Patient_10009999"}],
                "identifier": [{"value": "10009999"}],
            }
            for index in range(patients)
        ],
    )
    _write(
        fhir,
        "Encounter",
        [
            {
                "resourceType": "Encounter",
                "id": ENCOUNTER,
                "status": "finished",
                "class": {"code": "AMB", "display": "ambulatory"},
                "subject": {"reference": f"Patient/{PATIENT}"},
                "period": {"start": "2146-05-06T22:23:00-04:00", "end": "2146-05-09T17:15:00-04:00"},
                "identifier": [{"value": "22599999"}],
            }
        ],
    )
    _write(
        fhir,
        "Condition",
        [
            {
                "resourceType": "Condition",
                "id": "dddddddd-0000-5000-8000-000000000001",
                "code": {"coding": [{"code": "5849", "display": "Acute kidney failure, unspecified"}]},
                "subject": {"reference": f"Patient/{PATIENT}"},
                "encounter": {"reference": f"Encounter/{ENCOUNTER}"},
            }
        ],
    )
    _write(
        fhir,
        "Medication",
        [
            {
                "resourceType": "Medication",
                "id": MED,
                "identifier": [
                    {
                        "value": "Furosemide",
                        "system": "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-name",
                    }
                ],
            }
        ],
    )
    _write(
        fhir,
        "MedicationRequest",
        [
            {
                "resourceType": "MedicationRequest",
                "id": f"{index:08x}-0000-5000-8000-00000000000b",
                "status": "completed",
                "intent": "order",
                "authoredOn": f"2146-05-0{index}T08:00:00-04:00",
                "medicationReference": {"reference": f"Medication/{MED}"},
                "subject": {"reference": f"Patient/{PATIENT}"},
                "encounter": {"reference": f"Encounter/{ENCOUNTER}"},
                "dosageInstruction": [
                    {"doseAndRate": [{"doseQuantity": {"value": 40, "unit": "mg"}}], "route": {"coding": [{"code": "IV"}]}}
                ],
            }
            for index in (7, 8)
        ],
    )
    labs = [
        _lab(1, "Creatinine", 2.4, "2146-05-07T06:00:00-04:00"),
        _lab(2, "Creatinine", 1.0, "2146-05-09T06:00:00-04:00"),
        _lab(3, "Sodium", 140, "2146-05-09T06:00:00-04:00", high=145),
    ]
    extra_value = 9.9 if extra_abnormal else 0.9
    labs += [
        _lab(100 + i, f"Test {i:02d}", extra_value, "2146-05-08T06:00:00-04:00") for i in range(extra_labs)
    ]
    _write(fhir, "ObservationLabevents", labs)
    return root
