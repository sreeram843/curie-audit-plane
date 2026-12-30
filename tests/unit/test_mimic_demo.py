import json

import pytest

from curie_audit_plane.fhir.mimic_demo import MAX_LABS, DemoDatasetError, MimicDemo, describe
from tests.mimic_demo_fixture import ENCOUNTER, PATIENT, write_demo


def _resources(selection, kind):
    rows = [entry["resource"] for entry in selection.bundle["entry"]]
    return [row for row in rows if row["resourceType"] == kind]


def test_lists_encounters_without_source_identifiers(tmp_path):
    rows = MimicDemo(write_demo(tmp_path)).list_encounters()
    assert len(rows) == 1
    assert rows[0]["encounter_id"] == ENCOUNTER
    assert rows[0]["counts"] == {"Condition": 1, "MedicationRequest": 2, "Observation": 3}
    assert rows[0]["label"] == "Female, 63"
    assert "10009999" not in json.dumps(rows)


def test_selection_resolves_drugs_and_drops_names_and_identifiers(tmp_path):
    selection = MimicDemo(write_demo(tmp_path)).select(ENCOUNTER)
    text = json.dumps(selection.bundle)
    assert "10009999" not in text and "22599999" not in text
    meds = _resources(selection, "MedicationRequest")
    assert meds[0]["medicationCodeableConcept"]["text"] == "Furosemide"
    assert _resources(selection, "Patient")[0]["id"] == "patient-aaaaaaaa"
    assert selection.bundle["entry"][0]["fullUrl"] == f"urn:uuid:{PATIENT}"


def test_labs_keep_first_and_latest_per_test_so_change_stays_visible(tmp_path):
    selection = MimicDemo(write_demo(tmp_path)).select(ENCOUNTER)
    values = [row["valueQuantity"]["value"] for row in _resources(selection, "Observation")]
    assert sorted(values) == [1.0, 2.4, 140]


def test_caps_are_reported_and_abnormal_results_come_first(tmp_path):
    selection = MimicDemo(write_demo(tmp_path, extra_labs=MAX_LABS + 20)).select(ENCOUNTER)
    labs = _resources(selection, "Observation")
    assert len(labs) == MAX_LABS
    assert any(row["valueQuantity"]["value"] == 2.4 for row in labs)
    assert selection.available["Observation"] == MAX_LABS + 23
    assert selection.included["Observation"] == MAX_LABS


def test_short_ids_are_unique_within_a_selection(tmp_path):
    selection = MimicDemo(write_demo(tmp_path, extra_labs=20)).select(ENCOUNTER)
    ids = [entry["resource"]["id"] for entry in selection.bundle["entry"]]
    assert len(ids) == len(set(ids))


def test_refuses_a_dataset_larger_than_the_open_demo(tmp_path):
    with pytest.raises(DemoDatasetError, match="100"):
        MimicDemo(write_demo(tmp_path, patients=101)).list_encounters()


def test_unknown_encounter_and_missing_folder_are_errors(tmp_path):
    with pytest.raises(KeyError):
        MimicDemo(write_demo(tmp_path)).select("nope")
    with pytest.raises(DemoDatasetError):
        MimicDemo(tmp_path / "missing").list_encounters()


def _names(selection):
    return [row["code"]["text"] for row in _resources(selection, "Observation")]


def test_core_labs_survive_the_cap_ahead_of_alphabetical_order(tmp_path):
    root = write_demo(tmp_path, extra_labs=MAX_LABS + 20, extra_abnormal=True)
    assert {"Creatinine", "Sodium"} <= set(_names(MimicDemo(root).select(ENCOUNTER)))


def test_a_lab_named_in_the_question_is_always_included(tmp_path):
    root = write_demo(tmp_path, extra_labs=MAX_LABS + 20, extra_abnormal=True)
    last = f"Test {MAX_LABS + 19:02d}"
    assert last not in _names(MimicDemo(root).select(ENCOUNTER))
    assert last in _names(MimicDemo(root).select(ENCOUNTER, f"What was {last.lower()}?"))


def test_description_states_high_and_low():
    lab = {
        "resourceType": "Observation",
        "code": {"text": "Creatinine"},
        "valueQuantity": {"value": 2.4, "unit": "mg/dL"},
        "referenceRange": [{"low": {"value": 0.4}, "high": {"value": 1.1}}],
        "effectiveDateTime": "2146-05-07T06:00:00-04:00",
    }
    assert describe(lab) == "Creatinine 2.4 mg/dL (high, reference 0.4 to 1.1), 2146-05-07"
