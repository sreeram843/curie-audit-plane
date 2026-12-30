import pytest

from curie_audit_plane.fhir.loader import iter_resources
from curie_audit_plane.fhir.synthetic import SyntheticPatients
from curie_audit_plane.fhir.trends import (
    NO_TASK_FOUND,
    chart_facts,
    note_sections,
    summary_sections,
    trend_records,
)
from curie_audit_plane.guardrails.engine import evaluate_guardrails
from curie_audit_plane.models.manifests import Finding, StructuredRationale

PATIENTS = SyntheticPatients()


def _resources(patient, scope="all"):
    return iter_resources(PATIENTS.select(patient, scope).bundle)


def _rule(rule, summary, patient="elena-marsh", uncertainty="u", missing_data=()):
    records = {item["id"]: item["text"] for item in trend_records(_resources(patient))}
    output = StructuredRationale(
        summary=summary,
        findings=[Finding(text="ok", evidence_refs=[next(iter(records))])],
        evidence_references=[],
        uncertainty=uncertainty,
        assumptions=[],
        missing_data=list(missing_data),
        follow_up_questions=[],
    )
    results = evaluate_guardrails(output, records=records, check_chart_claims=True)
    return next(r for r in results if r.rule_id == rule).result.value


def test_code_says_what_is_out_of_range_now():
    facts = "\n".join(chart_facts(_resources("elena-marsh"), "all"))
    lines = facts.splitlines()
    out = "\n".join(line for line in lines if "out of range now" in line)
    inside = "\n".join(line for line in lines if line.startswith("Within range now"))
    for text in ("Heart rate 110 /min (high)", "SpO2 93 % (low)", "Creatinine 1.4 mg/dL (high)", "White cells 14.8"):
        assert text in out
    assert "Potassium 4.2 mmol/L" in inside and "Potassium" not in out
    assert "Temperature 37.8" in inside


def test_facts_say_what_the_chart_lacks_only_when_it_was_searched():
    assert "Allergies: none recorded on this chart" in "\n".join(chart_facts(_resources("ruth-okafor"), "all"))
    assert "none recorded" not in "\n".join(chart_facts(_resources("elena-marsh"), "all"))
    assert "Allerg" not in "\n".join(chart_facts(_resources("elena-marsh", "vitals"), "vitals"))
    assert "Furosemide, Digoxin, Apixaban, Metoprolol" in "\n".join(chart_facts(_resources("tomas-reyes"), "all"))


def test_the_handoff_sections_come_from_the_chart():
    sections = {item["title"]: item for item in note_sections(_resources("tomas-reyes"))}
    assert list(sections) == ["Background", "Assessment", "To do"]
    assert "Penicillin" in sections["Background"]["text"] and "Furosemide 40 mg IV" in sections["Background"]["text"]
    assert "Potassium 3.2 mmol/L (low)" in sections["Assessment"]["text"]
    assert "Creatinine" not in sections["Assessment"]["text"]
    assert sections["To do"]["text"] == "Morning blood results to be reviewed by the day team."
    assert "tr-note-1" in sections["To do"]["evidence_refs"] and "tr-k" in sections["Assessment"]["evidence_refs"]
    ruth = {item["title"]: item for item in note_sections(_resources("ruth-okafor"))}
    assert ruth["To do"] == {"title": "To do", "text": NO_TASK_FOUND, "evidence_refs": []}
    assert "Allergies: none recorded" in ruth["Background"]["text"]


@pytest.mark.parametrize(
    ("patient", "text"),
    [
        ("elena-marsh", "Several abnormal lab results, including potassium, lactate, and white cells."),
        ("tomas-reyes", "Abnormal results including high NT-proBNP, rising creatinine, and low sodium."),
        ("ruth-okafor", "Several abnormal findings, including low hemoglobin and a fall in blood pressure."),
        ("elena-marsh", "Her potassium is low."),
    ],
)
def test_calling_a_normal_result_abnormal_is_flagged(patient, text):
    assert _rule("range_claim.v1", text, patient) == "WARN"


@pytest.mark.parametrize(
    "text",
    [
        "She has pneumonia, high blood pressure, and type 2 diabetes.",
        "Potassium is 4.2 mmol/L, lactate is 2.6 mmol/L, and white cells are high.",
        "Potassium is not low.",
        "Potassium is within range while creatinine is high.",
        "Her temperature was high overnight.",
        "Creatinine, lactate and white cells are abnormal.",
    ],
)
def test_correct_range_statements_are_not_flagged(text):
    assert _rule("range_claim.v1", text) == "PASS"


def test_no_known_allergies_is_flagged_when_the_chart_does_not_say_it():
    assert _rule("allergy_claim.v1", "The patient has no known allergies.", "ruth-okafor") == "WARN"
    assert _rule("allergy_claim.v1", "She has no allergies.", "ruth-okafor") == "WARN"
    assert _rule("allergy_claim.v1", "No allergies are recorded on this chart.", "ruth-okafor") == "PASS"
    assert _rule("allergy_claim.v1", "She is allergic to sulfonamides.") == "PASS"


def test_the_medicine_check_reads_the_limits_line():
    unknown = "The records do not state why the patient is taking warfarin."
    assert _rule("medication_known.v1", "ok", "tomas-reyes", uncertainty=unknown) == "WARN"
    for text in ("The records do not mention warfarin.", "Warfarin is not on this chart.", "He is not taking warfarin."):
        assert _rule("medication_known.v1", text, "tomas-reyes") == "PASS"


def test_facts_keep_vital_signs_apart_from_lab_results():
    facts = {line.split(":")[0]: line for line in chart_facts(_resources("elena-marsh"), "all")}
    assert "Creatinine" in facts["Lab results out of range now"]
    assert "Heart rate" not in facts["Lab results out of range now"]
    assert "Heart rate 110 /min (high)" in facts["Vital signs out of range now"]
    ruth = "\n".join(chart_facts(_resources("ruth-okafor"), "all"))
    assert "Vital signs out of range now: none." in ruth


def test_the_handoff_quotes_how_the_patient_is_from_the_notes():
    sections = {item["title"]: item for item in note_sections(_resources("elena-marsh"))}
    assert "2 L oxygen" in sections["Assessment"]["text"] and "em-note-1" in sections["Assessment"]["evidence_refs"]
    assert "repeat lactate" not in sections["Assessment"]["text"]


@pytest.mark.parametrize(
    "text", ["Hemoglobin rose from 12.6 g/dL to 9.8 g/dL.", "Sodium fell from 134 mmol/L to 134 mmol/L."]
)
def test_a_trend_its_own_numbers_contradict_is_flagged(text):
    assert _rule("trend_direction.v1", text) == "WARN"


@pytest.mark.parametrize(
    "text",
    [
        "Heart rate and SpO2 are falling within their reference ranges.",
        "Creatinine rose from 0.9 mg/dL on 28 Dec 08:30 to 1.4 mg/dL on 29 Dec 06:10.",
        "Blood pressure fell from 132/78 mmHg to 106/62 mmHg.",
    ],
)
def test_correct_trends_are_not_flagged(text):
    assert _rule("trend_direction.v1", text) == "PASS"


def test_the_summary_sections_come_from_the_chart():
    sections = {item["title"]: item for item in summary_sections(_resources("ruth-okafor"))}
    assert list(sections) == ["Out of range now", "From the notes", "Problems, allergies and medicines"]
    now = sections["Out of range now"]
    assert now["text"] == "Hemoglobin 9.8 g/dL (low), was 12.6 g/dL on 27 Dec 07:00."
    assert now["evidence_refs"] == ["ro-hgb"]
    assert "Walked 10 m" in sections["From the notes"]["text"]
    assert "Allergies: none recorded" in sections["Problems, allergies and medicines"]["text"]


def test_the_summary_keeps_every_result_out_of_range_and_the_recorded_tasks():
    sections = {item["title"]: item["text"] for item in summary_sections(_resources("tomas-reyes"))}
    for text in ("Potassium 3.2 mmol/L (low), was 3.9", "Sodium 134 mmol/L (low)", "NT-proBNP 3840"):
        assert text in sections["Out of range now"]
    assert "Creatinine" not in sections["Out of range now"]
    assert "Morning blood results to be reviewed" in sections["From the notes"]


@pytest.mark.parametrize(
    "text",
    [
        "The records do not show warfarin being taken; the only anticoagulant is apixaban, and no reason for warfarin is documented.",
        "The chart lists apixaban, not warfarin.",
        "The records do not show metformin on this chart.",
        "There is no record of warfarin on this chart.",
        "Whether he is allergic to amoxicillin is not shown.",
    ],
)
def test_saying_a_medicine_is_not_charted_is_not_flagged(text):
    asked_for = ["Any record of a warfarin prescription", "Any list that includes metformin", "Any amoxicillin allergy"]
    named = [line for line in asked_for if any(word in line and word in text for word in ("warfarin", "metformin", "amoxicillin"))]
    assert _rule("medication_known.v1", text, "tomas-reyes", missing_data=named) == "PASS"


@pytest.mark.parametrize(
    "text",
    [
        "He is taking warfarin.",
        "The records do not show why he is taking warfarin.",
        "No reason for warfarin is documented.",
        "Warfarin is not controlling his heart rate.",
        "The chart does not mention warfarin, but he is taking warfarin at home.",
        "The records do not mention metformin. He receives warfarin.",
        "He is allergic to amoxicillin.",
    ],
)
def test_a_claim_about_an_uncharted_medicine_is_still_flagged(text):
    assert _rule("medication_known.v1", text, "tomas-reyes") == "WARN"


def test_a_diagnosis_name_is_not_a_blood_pressure_trend():
    text = "A woman with pneumonia, high blood pressure and type 2 diabetes with rising creatinine."
    assert _rule("trend_direction.v1", text) == "PASS"
    assert _rule("trend_direction.v1", "Her high blood pressure is known. Her blood pressure is rising.") == "WARN"


def test_though_starts_a_new_statement():
    for level in ("high", "out of range"):
        text = f"Improving, though creatinine and heart rate remain {level} and SpO2 fell."
        assert _rule("trend_direction.v1", text) == "PASS"
    assert _rule("trend_direction.v1", "SpO2 is falling, though heart rate and creatinine remain high.") == "PASS"
    assert _rule("trend_direction.v1", "Creatinine is high, though heart rate is falling.") == "WARN"
