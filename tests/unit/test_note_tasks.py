import pytest

from curie_audit_plane.fhir.trends import NO_TASK_FOUND, note_sections


def _sections(*sentences):
    note = {"resourceType": "DocumentReference", "id": "n", "description": " ".join(sentences)}
    return {item["title"]: item for item in note_sections([note])}


@pytest.mark.parametrize(
    "sentence",
    [
        "Bloods every four hours, next at 11:00.",
        "Diabetes nurse will visit today.",
        "Needs a repeat potassium at noon.",
        "Kidney team to see him this morning.",
        "Plan to review fluids and repeat lactate this morning.",
        "Morning blood results to be reviewed by the day team.",
        "Please chase the CT report.",
        "Awaiting blood cultures.",
        "Echo booked for tomorrow.",
        "Wound check due on Friday.",
        "Repeat ECG at 14:00.",
        "For physio review this afternoon.",
        "Daughter to be called with an update.",
        "Pharmacist will check the doses before discharge.",
        "Follow-up with cardiology in two weeks.",
        "Physio to assess stairs tomorrow.",
        "Will need a chest X-ray before going home.",
        "Dressing needs changing tonight.",
    ],
)
def test_a_task_in_a_note_reaches_the_to_do_list(sentence):
    sections = _sections("Slept well.", sentence)
    assert sections["To do"]["text"] == sentence and sections["To do"]["evidence_refs"] == ["n"]
    assert "Slept well." in sections["Assessment"]["text"]


@pytest.mark.parametrize(
    "sentence",
    [
        "Second night on antibiotics.",
        "Walked 10 m with a frame and one helper.",
        "Still short of breath walking to the bathroom.",
        "Weight is 2.1 kg lower than on admission.",
        "Ramipril was stopped on admission.",
        "Drank water and ate toast at 06:30.",
        "Light-headed on first standing, settled after sitting.",
        "Repeat lactate was 1.8.",
        "Responding to treatment.",
        "Needs one helper to stand.",
        "No longer needs oxygen.",
        "Confused due to infection.",
        "Pain is worse when moving to the chair.",
        "Seen by the kidney team this morning.",
        "Unable to walk to the toilet.",
        "Next of kin is her son.",
    ],
)
def test_how_the_patient_is_stays_out_of_the_to_do_list(sentence):
    sections = _sections(sentence)
    assert sections["To do"]["text"] == NO_TASK_FOUND
    assert sentence in sections["Assessment"]["text"]
