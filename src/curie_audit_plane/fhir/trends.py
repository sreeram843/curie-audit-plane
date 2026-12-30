"""Turns repeated readings into one plain line each. Arithmetic only; no clinical judgment."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any, NamedTuple

from curie_audit_plane.fhir.mimic_demo import describe

_TIME_SUFFIX = re.compile(r"-\d{2}-\d{4}$")


def series_id(resource_id: str) -> str:
    """em-hr-29-0400 -> em-hr. The web app finds a line's readings by the same rule."""
    return _TIME_SUFFIX.sub("", resource_id)


def _main(reading: dict[str, Any]) -> dict[str, Any]:
    """The measured part: systolic pressure for a blood pressure, else the reading itself."""
    return reading["component"][0] if reading.get("component") else reading


def _shown(reading: dict[str, Any]) -> str:
    parts = reading.get("component") or [reading]
    numbers = "/".join(str(part["valueQuantity"]["value"]) for part in parts)
    return f"{numbers} {parts[0]['valueQuantity']['unit']} on {_when(reading)}"


def _when(reading: dict[str, Any]) -> str:
    moment = datetime.fromisoformat(reading["effectiveDateTime"])
    return f"{moment.day} {moment:%b %H:%M}"


def _line(readings: list[dict[str, Any]]) -> str:
    readings = sorted(readings, key=lambda item: item["effectiveDateTime"])
    values = [_main(item)["valueQuantity"]["value"] for item in readings]
    name = readings[0]["code"]["text"]
    first, last = _shown(readings[0]), _shown(readings[-1])
    if values[-1] == values[0]:
        text = f"{name} was {first} and {last}."
    else:
        text = f"{name} {'rose' if values[-1] > values[0] else 'fell'} from {first} to {last}."
    for label, value in (("Highest", max(values)), ("Lowest", min(values))):
        if value not in (values[0], values[-1]):
            text += f" {label} was {_shown(readings[values.index(value)])}."
    limits = (_main(readings[-1]).get("referenceRange") or [{}])[0]
    if {"low", "high"} <= limits.keys():
        low, high = limits["low"]["value"], limits["high"]["value"]
        level = "high" if values[-1] > high else "low" if values[-1] < low else "within range"
        measure = "Latest systolic is" if readings[-1].get("component") else "Latest is"
        text += f" {measure} {level} (reference {low} to {high})."
    return text


def trend_records(resources: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    records: list[dict[str, Any]] = []
    series: dict[str, list[dict[str, Any]]] = {}
    for item in resources:
        if item["resourceType"] != "Observation":
            records.append({"id": item["id"], "type": item["resourceType"], "text": describe(item)})
            continue
        key = series_id(item["id"])
        if key not in series:
            series[key] = []
            records.append({"id": key, "type": "Observation", "text": ""})
        series[key].append(item)
    for record in records:
        readings = series.get(record["id"])
        if readings:
            record["text"] = _line(readings) if len(readings) > 1 else describe(readings[0])
    return records


_WHEN = r"(?:at (?:\d|noon|midnight)|today|tonight|tomorrow|this (?:morning|afternoon|evening)|before|on \w+day)"
_TASK_RE = re.compile(
    r"\bto be \w+ed\b|(?<!no )\b(?:plan(?:ned)? to|follow[- ]up)\b|\b(?:pending|awaiting|please|booked)\b"
    r"|\bwill (?!not\b)|\bdue (?!to\b)|\bnext (?:at|on|due|dose|check|review)\b"
    rf"|(?<!longer )\bneeds? (?:(?:an? )?repeat\b|\w+ing\b|.*\b{_WHEN})"
    # "Kidney team to see him", not "moved to the chair".
    r"|\b(?:team|nurse|doctor|consultant|surgeon|physio\w*|pharmacist|dietitian|therapist) to (?!the\b)\w+"
    r"|^repeat\b(?!.*\b(?:was|were|is|showed)\b)|^for (?:\w+ ){0,3}(?:review|scan|x-ray|discharge|transfer)\b",
    re.IGNORECASE,
)
# The phrase list misses tasks worded another way, so never say that there are none.
NO_TASK_FOUND = "No task was picked out automatically. Read the notes above for any."
NO_ALLERGY_ENTRY = "Allergies: none recorded on this chart."


class _Reading(NamedTuple):
    key: str
    text: str  # "Creatinine 1.4 mg/dL"
    level: str  # "high", "low" or ""
    category: str
    was: str  # the first reading, "0.9 mg/dL on 28 Dec 08:30", when there is more than one


def _latest(resources: Iterable[dict[str, Any]]) -> list[_Reading]:
    """The newest reading of each measure that has a usual range."""
    series: dict[str, list[dict[str, Any]]] = {}
    for item in resources:
        if item["resourceType"] == "Observation":
            series.setdefault(series_id(item["id"]), []).append(item)
    rows = []
    for key, readings in series.items():
        first, *_, reading = sorted([readings[0], *readings], key=lambda item: item["effectiveDateTime"])
        limits = (_main(reading).get("referenceRange") or [{}])[0]
        if not {"low", "high"} <= limits.keys():
            continue
        value = _main(reading)["valueQuantity"]["value"]
        level = "high" if value > limits["high"]["value"] else "low" if value < limits["low"]["value"] else ""
        rows.append(
            _Reading(
                key,
                f"{reading['code']['text']} {_shown(reading).rsplit(' on ', 1)[0]}",
                level,
                reading["category"][0]["coding"][0]["code"],
                _shown(first) if len(readings) > 1 else "",
            )
        )
    return rows


def _out_of_range(rows: list[_Reading], *, was: bool = False) -> str:
    return (
        "; ".join(
            f"{row.text} ({row.level})" + (f", was {row.was}" if was and row.was else "") for row in rows if row.level
        )
        or "none"
    )


def chart_facts(resources: list[dict[str, Any]], scope: str) -> list[str]:
    """Statements worked out by code, so the model repeats them instead of judging ranges itself."""
    rows = _latest(resources)
    facts = []
    if rows:
        inside = "; ".join(row.text for row in rows if not row.level) or "none"
        for label, category in (("Vital signs", "vital-signs"), ("Lab results", "laboratory")):
            group = [row for row in rows if row.category == category]
            if group:
                facts.append(f"{label} out of range now: {_out_of_range(group)}.")
        facts.append(f"Within range now, so not abnormal: {inside}.")
    medicines = [item for item in resources if item["resourceType"] == "MedicationRequest"]
    if medicines:
        names = ", ".join(item["medicationCodeableConcept"]["text"] for item in medicines)
        facts.append(f"Active medicines, complete list: {names}. No other medicine is on this chart.")
    # Only a full read can say that something is missing.
    if scope in {"all", "summary", "handoff"} and not _of(resources, "AllergyIntolerance"):
        facts.append(f"{NO_ALLERGY_ENTRY} That does not mean the patient has none.")
    return facts


def _of(resources: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [item for item in resources if item["resourceType"] == kind]


def _section(title: str, text: str, refs: Iterable[str]) -> dict[str, Any]:
    return {"title": title, "text": text, "evidence_refs": list(dict.fromkeys(refs))}


def _background(resources: list[dict[str, Any]], title: str) -> dict[str, Any]:
    problems, medicines = _of(resources, "Condition"), _of(resources, "MedicationRequest")
    allergies = _of(resources, "AllergyIntolerance")
    allergy = "; ".join(item["code"]["text"] for item in allergies)
    doses = "; ".join(
        f"{item['medicationCodeableConcept']['text']} {item['dosageInstruction'][0]['text']}" for item in medicines
    )
    text = [
        f"Problems: {'; '.join(item['code']['text'] for item in problems) or 'none recorded'}.",
        f"Allergies: {allergy}." if allergy else NO_ALLERGY_ENTRY,
        f"Medicines: {doses or 'none recorded'}.",
    ]
    return _section(title, " ".join(text), [item["id"] for item in (*problems, *allergies, *medicines)])


def _note_sentences(resources: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (note["id"], sentence)
        for note in _of(resources, "DocumentReference")
        for sentence in re.split(r"(?<=[.!?])\s+", note.get("description", ""))
        if sentence
    ]


def note_sections(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The parts of a handoff note that the chart already states. The model writes only the rest."""
    rows, sentences = _latest(resources), _note_sentences(resources)
    tasks = [item for item in sentences if _TASK_RE.search(item[1])]
    course = [item for item in sentences if not _TASK_RE.search(item[1])]
    return [
        _background(resources, "Background"),
        _section(
            "Assessment",
            f"Out of range now: {_out_of_range(rows, was=True)}. "
            f"From the notes: {' '.join(text for _, text in course) or 'none recorded.'}",
            [*(row.key for row in rows if row.level), *(key for key, _ in course)],
        ),
        _section(
            "To do",
            " ".join(text for _, text in tasks) or NO_TASK_FOUND,
            [key for key, _ in tasks],
        ),
    ]


def summary_sections(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a summary must not leave out. The model writes only the overview above it."""
    rows, sentences = _latest(resources), _note_sentences(resources)
    out = _out_of_range(rows, was=True)
    return [
        _section("Out of range now", f"{out[0].upper()}{out[1:]}.", [row.key for row in rows if row.level]),
        _section(
            "From the notes",
            " ".join(text for _, text in sentences) or "None recorded.",
            [key for key, _ in sentences],
        ),
        _background(resources, "Problems, allergies and medicines"),
    ]
