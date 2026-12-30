import json

import pytest
from fastapi.testclient import TestClient

from curie_audit_plane.adapters.completion import complete_stub
from curie_audit_plane.adapters.openai_compatible import complete_openai_compatible
from curie_audit_plane.api.app import create_app
from curie_audit_plane.auth import AuthConfig, Role
from curie_audit_plane.fhir.mimic_demo import MimicDemo
from curie_audit_plane.integrity.signing import generate_keypair
from curie_audit_plane.pipeline import Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore
from tests.mimic_demo_fixture import ENCOUNTER, write_demo

QUESTION = "Did kidney function recover during this stay?"
TOKENS = {"admin": Role.ADMIN, "reviewer": Role.REVIEWER, "investigator": Role.INVESTIGATOR}


def _auth(token="admin"):
    return {"Authorization": f"Bearer {token}"}


class Recorder:
    def __init__(self, cite=None, text="A finding."):
        self.requests = []
        self.text = text
        self.cite = cite

    def __call__(self, request):
        self.requests.append(request)
        result = complete_stub(request)
        if self.cite is None:
            return result
        output = result.output.model_copy(
            update={
                "findings": [result.output.findings[0].model_copy(update={"evidence_refs": self.cite, "text": self.text})],
                "evidence_references": self.cite,
            }
        )
        return type(result)(**{**result.__dict__, "output": output})


@pytest.fixture
def make(tmp_path):
    def _make(completer=None, demo=True):
        private_key, public_key = generate_keypair()
        pipeline = Pipeline(
            PipelineServices(
                audit=AuditStore(tmp_path / "audit.sqlite"),
                content=ProtectedContentStore(tmp_path / "protected"),
                private_key=private_key,
                public_key=public_key,
                key_id="test-key",
            ),
            completer=completer,
        )
        source = MimicDemo(write_demo(tmp_path / "demo")) if demo else None
        return TestClient(create_app(pipeline, auth=AuthConfig(accounts=TOKENS), demo=source))

    return _make


def _ask(client, question=QUESTION, encounter=ENCOUNTER, token="admin"):
    return client.post(
        "/transactions/ask", json={"encounter_id": encounter, "question": question}, headers=_auth(token)
    )


def test_question_and_records_reach_the_model_and_the_audit_trail(make):
    model = Recorder()
    client = make(model)
    response = _ask(client)
    assert response.status_code == 200, response.text
    tx = response.json()["transaction"]
    assert tx["purpose"] == "encounter-question"
    assert tx["status"] in {"WAITING_FOR_REVIEW", "BLOCKED"}
    request = model.requests[0]
    assert request.context["question"] == QUESTION
    assert "obs-00000001" in request.evidence_ids
    supplied = {record["id"] for record in request.context["records"]}
    assert set(request.evidence_ids) == supplied
    assert request.prompt_version == "encounter-question.v1"

    events = client.get(f"/transactions/{tx['transaction_id']}/events", headers=_auth()).json()["events"]
    by_type = {event["event_type"]: event for event in events}
    context = by_type["context.manifest.created"]["payload_metadata"]
    assert context["source"] == "mimic-iv-fhir-demo"
    assert context["available_counts"]["Observation"] == 3
    assert context["included_counts"]["Observation"] == 3
    operations = [
        event["payload_metadata"]["operation_name"]
        for event in events
        if event["event_type"] == "transformation.applied"
    ]
    assert "bind_question" in operations


def test_question_text_and_source_ids_never_reach_the_chain(make):
    client = make(Recorder())
    tx_id = _ask(client).json()["transaction"]["transaction_id"]
    blob = json.dumps(client.get(f"/transactions/{tx_id}/events", headers=_auth()).json())
    for secret in (QUESTION, ENCOUNTER, "obs-00000001", "patient-aaaaaaaa", "Creatinine"):
        assert secret not in blob


def test_output_returns_question_and_readable_sources_to_reviewers_only(make):
    client = make(Recorder())
    tx_id = _ask(client).json()["transaction"]["transaction_id"]
    body = client.get(f"/transactions/{tx_id}/output", headers=_auth("reviewer")).json()
    assert body["question"] == QUESTION
    sources = {item["id"]: item for item in body["sources"]}
    assert "Creatinine 2.4 mg/dL" in sources["obs-00000001"]["label"]
    assert "Furosemide" in sources["med-00000008"]["label"]
    assert client.get(f"/transactions/{tx_id}/output", headers=_auth("investigator")).status_code == 403


@pytest.mark.parametrize(
    ("cite", "result"),
    [(["obs-00000001"], "PASS"), (["obs-00000001", "obs-made-up"], "WARN"), (["obs-made-up"], "BLOCK")],
)
def test_citations_are_checked_against_supplied_records(make, cite, result):
    client = make(Recorder(cite=cite))
    tx = _ask(client).json()["transaction"]
    events = client.get(f"/transactions/{tx['transaction_id']}/events", headers=_auth()).json()["events"]
    check = next(e for e in events if e["payload_metadata"].get("rule_id") == "citation_known.v1")
    assert check["payload_metadata"]["result"] == result
    assert (tx["status"] == "BLOCKED") is (result == "BLOCK")
    assert "obs-made-up" not in json.dumps(events)


def test_records_reach_the_model_as_short_text_not_raw_fhir(make):
    model = Recorder()
    _ask(make(model))
    record = next(item for item in model.requests[0].context["records"] if item["id"] == "obs-00000001")
    assert set(record) == {"id", "type", "text"}
    assert "Creatinine 2.4 mg/dL (high" in record["text"]


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("Creatinine was 2.4 mg/dL on 2146-05-07.", "PASS"),
        ("Creatinine was 5.5 mg/dL.", "WARN"),
        ("Creatinine was high.", "PASS"),
    ],
)
def test_numbers_in_findings_are_checked_against_the_cited_record(make, text, result):
    client = make(Recorder(cite=["obs-00000001"], text=text))
    tx_id = _ask(client).json()["transaction"]["transaction_id"]
    events = client.get(f"/transactions/{tx_id}/events", headers=_auth()).json()["events"]
    check = next(e for e in events if e["payload_metadata"].get("rule_id") == "citation_values.v1")
    assert check["payload_metadata"]["result"] == result
    assert "5.5" not in check["payload_metadata"]["message"]


def test_accept_seals_and_replay_sends_the_same_request(make):
    model = Recorder(cite=["obs-00000001"])
    client = make(model)
    tx_id = _ask(client).json()["transaction"]["transaction_id"]
    done = client.post(f"/transactions/{tx_id}/review", json={"action": "ACCEPT"}, headers=_auth())
    assert done.json()["transaction"]["status"] == "COMPLETED"
    verified = client.post(f"/transactions/{tx_id}/verify", headers=_auth()).json()
    assert verified["status"] == "VERIFIED"


def test_replay_request_matches_original(make, monkeypatch):
    original, replayed = Recorder(), Recorder()
    client = make(original)
    monkeypatch.setattr("curie_audit_plane.pipeline.complete_stub", replayed)
    tx_id = _ask(client).json()["transaction"]["transaction_id"]
    assert client.post(f"/transactions/{tx_id}/replay", headers=_auth()).status_code == 200
    assert replayed.requests[0].context == original.requests[0].context
    assert replayed.requests[0].evidence_ids == original.requests[0].evidence_ids


@pytest.mark.parametrize("question", ["", "  ", "x" * 501])
def test_bad_questions_are_rejected(make, question):
    assert _ask(make(), question=question).status_code == 422


def test_unknown_encounter_and_disabled_demo(make, tmp_path):
    client = make()
    assert _ask(client, encounter="nope").status_code == 404
    assert client.get("/encounters", headers=_auth()).json()["encounters"][0]["encounter_id"] == ENCOUNTER
    assert client.get("/encounters").status_code == 401


def test_demo_is_off_unless_configured(make):
    client = make(demo=False)
    assert client.get("/encounters", headers=_auth()).json() == {"enabled": False, "encounters": []}
    assert _ask(client).status_code == 404


def test_question_prompt_answers_the_question_and_does_not_claim_synthetic_data():
    import httpx

    from curie_audit_plane.adapters.completion import CompletionRequest

    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        output = complete_stub(CompletionRequest("d", {}, ["a"], "encounter-question.v1")).output
        return httpx.Response(
            200, json={"model": "m", "choices": [{"message": {"content": output.model_dump_json()}}]}
        )

    complete_openai_compatible(
        CompletionRequest("d", {"question": QUESTION, "records": [{"id": "a", "type": "Condition", "text": "Anemia"}]}, ["a"], "encounter-question.v1"),
        base_url="http://127.0.0.1:1",
        model="m",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    system, user = (message["content"] for message in seen["messages"])
    assert seen["max_tokens"] == 1500
    schema = seen["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["findings"]["maxItems"] == 6
    assert "synthetic" not in system
    assert "question" in system
    assert user == f"Records:\n[a] Condition: Anemia\n\nQuestion: {QUESTION}"
