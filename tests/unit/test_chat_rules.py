import pytest

from curie_audit_plane.adapters.openai_compatible import (
    QUESTION_PROMPT,
    _response_schema,
    _system_prompt,
)
from curie_audit_plane.guardrails.engine import _citation_value_check, evaluate_guardrails
from curie_audit_plane.models.manifests import Finding, StructuredRationale


def _output(text, refs=("a",), summary="ok"):
    return StructuredRationale(
        summary=summary,
        findings=[Finding(text=text, evidence_refs=list(refs))],
        evidence_references=list(refs),
        uncertainty="u",
        assumptions=[],
        missing_data=[],
        follow_up_questions=[],
    )


def _advice(output):
    results = evaluate_guardrails(output, records={"a": "x"}, block_treatment_advice=True)
    return next(r for r in results if r.rule_id == "treatment_advice.v1").result.value


@pytest.mark.parametrize(
    "text",
    [
        "Metformin should be stopped.",
        "Consider holding lisinopril.",
        "We recommend increasing the furosemide dose.",
        "Stop metformin.",
        "Discontinue lisinopril until creatinine improves.",
        "Give 500 mL of fluid.",
        "The recommended dose is 5 mg.",
        "The patient needs to start potassium.",
        "Metformin may need to be withheld.",
    ],
)
def test_treatment_advice_is_blocked(text):
    assert _advice(_output(text)) == "BLOCK"
    assert _advice(_output("fine", summary=text)) == "BLOCK"


@pytest.mark.parametrize(
    "text",
    [
        "Metformin is active while creatinine is rising.",
        "Lactate should be repeated this morning, as planned in the note.",
        "Blood pressure fell from 132 to 104.",
        "Oxygen was started overnight.",
        "Potassium is low while furosemide is active.",
        "To do: review fluids and repeat lactate, as planned.",
        "Dose: 500 mg by mouth, twice daily.",
    ],
)
def test_plain_observations_are_not_blocked(text):
    assert _advice(_output(text)) == "PASS"


def test_advice_rule_is_not_added_to_the_reviewed_workflow():
    assert all(r.rule_id != "treatment_advice.v1" for r in evaluate_guardrails(_output("Stop it.")))


def test_digits_inside_a_name_are_not_values():
    result = _citation_value_check(_output("SpO2 was 91%."), {"a": "SpO2 91 %"}, "d")
    assert result.result.value == "PASS"


def test_chart_prompts_allow_only_supplied_citations():
    schema = _response_schema("chart-question.v1", ["a", "b"])
    assert schema["$defs"]["Finding"]["properties"]["evidence_refs"]["items"]["enum"] == ["a", "b"]
    assert "enum" not in str(_response_schema(QUESTION_PROMPT, ["a", "b"]))
    assert "treatment" in _system_prompt(["a"], "medication-check.v1")


TRENDS = {
    "hr": "Heart rate rose from 88 /min on 28 Dec 08:00 to 110 /min on 29 Dec 08:00.",
    "ox": "SpO2 fell from 96 % on 28 Dec 08:00 to 93 % on 29 Dec 08:00.",
    "bp": "Blood pressure fell from 132/78 mmHg on 28 Dec 08:00 to 106/62 mmHg on 29 Dec 08:00.",
    "k": "Potassium 4.2 mmol/L (reference 3.5 to 5.0), 2026-12-29",
}


def _trend(text):
    results = evaluate_guardrails(_output("ok", refs=("hr",), summary=text), records=TRENDS, check_chart_claims=True)
    return next(r for r in results if r.rule_id == "trend_direction.v1")


@pytest.mark.parametrize(
    "text",
    [
        "Heart rate and SpO2 decreasing, while blood pressure has increased.",
        "Her blood pressure, heart rate and temperature have all increased.",
        "Oxygen saturation improved and rose overnight.",
    ],
)
def test_wrong_direction_is_flagged(text):
    assert _trend(text).result.value == "WARN"


@pytest.mark.parametrize(
    "text",
    [
        "Heart rate rose while blood pressure fell.",
        "Heart rate increased, and SpO2 dropped to 93 %.",
        "Potassium is within range.",
        "Heart rate rose from 88 to 112, then fell to 110.",
        "Blood pressure is low.",
    ],
)
def test_right_or_unclear_direction_is_not_flagged(text):
    assert _trend(text).result.value == "PASS"


def test_chart_answers_put_findings_before_the_summary():
    assert list(_response_schema("chart-question.v1", ["a"])["properties"])[:2] == ["findings", "summary"]


def _medicines(text):
    records = {"m": "Digoxin 125 mcg by mouth, daily", "a": "Allergy: Penicillin", "k": "Creatinine 1.4 mg/dL"}
    results = evaluate_guardrails(_output("ok", refs=("m",), summary=text), records=records, check_chart_claims=True)
    return next(r for r in results if r.rule_id == "medication_known.v1").result.value


def test_a_medicine_missing_from_the_chart_is_flagged():
    assert _medicines("The patient is taking digoxin and warfarin.") == "WARN"
    assert _medicines("Lisinopril is active.") == "WARN"


def test_charted_medicines_and_other_words_are_not_flagged():
    assert _medicines("Taking digoxin. Allergic to penicillin. Creatinine, hemoglobin and April are fine.") == "PASS"
