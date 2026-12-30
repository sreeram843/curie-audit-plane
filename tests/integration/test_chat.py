import json
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from curie_audit_plane.adapters.completion import complete_stub
from curie_audit_plane.api.app import create_app
from curie_audit_plane.auth import AuthConfig, Role
from curie_audit_plane.chat import ChatLimits, ChatModel, ChatService
from curie_audit_plane.integrity.signing import generate_keypair
from curie_audit_plane.models.manifests import Finding
from curie_audit_plane.pipeline import Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore

TOKENS = {"admin": Role.ADMIN, "chat": Role.CHAT, "reviewer": Role.REVIEWER}
CHAT = {"Authorization": "Bearer chat"}
ADMIN = {"Authorization": "Bearer admin"}
QUESTION = "Is she getting worse?"


class Model:
    def __init__(self, text="Heart rate was 112 /min.", refs=("em-hr",), summary="Yes."):
        self.text, self.refs, self.summary = text, list(refs), summary
        self.requests, self.error = [], None
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, request):
        self.requests.append(request)
        assert self.gate.wait(10)
        if self.error:
            raise self.error
        result = complete_stub(request)
        refs = [ref for ref in self.refs if ref in request.evidence_ids] or request.evidence_ids[:1]
        output = result.output.model_copy(
            update={
                "summary": self.summary,
                "findings": [Finding(text=self.text, evidence_refs=refs)],
                "evidence_references": refs,
            }
        )
        return type(result)(**{**result.__dict__, "output": output})


class Env:
    def __init__(self, tmp_path, model, **options):
        private_key, public_key = generate_keypair()
        self.model = model
        self.now = datetime.now(UTC)
        self.content = ProtectedContentStore(tmp_path / "protected")
        self.pipeline = Pipeline(
            PipelineServices(
                audit=AuditStore(tmp_path / "audit.sqlite"),
                content=self.content,
                private_key=private_key,
                public_key=public_key,
                key_id="test-key",
            ),
            completer=model,
        )
        options.setdefault("available", lambda: True)
        self.db = tmp_path / "chat.sqlite"
        self.chat = ChatService(self.pipeline, self.db, clock=lambda: self.now, **options)
        self.app = create_app(self.pipeline, auth=AuthConfig(accounts=TOKENS), chat=self.chat)

    def visitor(self):
        return TestClient(self.app, headers=CHAT)


@pytest.fixture
def make(tmp_path):
    made = []

    def _make(model=None, **options):
        env = Env(tmp_path, model or Model(), **options)
        made.append(env)
        return env

    yield _make
    for env in made:
        env.model.gate.set()
        env.chat.close()


def ask(client, question=QUESTION, patient="elena-marsh", kind="question", model=None):
    body = {"patient_id": patient, "kind": kind}
    if model is not None:
        body["model"] = model
    if question is not None:
        body["question"] = question
    return client.post("/chat/turns", json=body)


def finish(client, turn_id):
    for _ in range(500):
        body = client.get(f"/chat/turns/{turn_id}").json()
        if body["state"] not in {"QUEUED", "RUNNING"}:
            return body
        time.sleep(0.01)
    raise AssertionError("turn did not finish")


def asked(client, **kwargs):
    response = ask(client, **kwargs)
    assert response.status_code == 202, response.text
    return finish(client, response.json()["id"])


def test_a_question_is_answered_and_sealed_without_a_person(make):
    env = make()
    client = env.visitor()
    turn = asked(client)
    assert turn["state"] == "DONE"
    assert turn["output"]["findings"][0]["text"] == "Heart rate was 112 /min."
    audit = client.get(f"/chat/turns/{turn['id']}/audit").json()
    assert audit["status"] == "COMPLETED"
    assert audit["human_review"] == "NOT_REQUIRED"
    assert audit["question"] == QUESTION
    assert audit["verification"]["status"] == "VERIFIED"
    assert set(audit["verification"]["checks"].values()) == {"VERIFIED"}
    kinds = [step["event_type"] for step in audit["steps"]]
    assert "human.action_recorded" not in kinds
    assert "retrieval.completed" not in kinds
    assert kinds[-2:] == ["transaction.completed", "integrity.proof_committed"]
    assert turn["step_count"] == len(kinds)


def test_the_model_gets_vitals_notes_and_allergies_but_no_name_or_number(make):
    env = make()
    asked(env.visitor())
    records = {r["id"]: r["text"] for r in env.model.requests[0].context["records"]}
    assert records["em-hr"] == (
        "Heart rate rose from 88 /min on 28 Dec 08:00 to 110 /min on 29 Dec 08:00. "
        "Highest was 112 /min on 29 Dec 04:00. Latest is high (reference 60 to 100)."
    )
    assert "fell from 132/78 mmHg" in records["em-bp"] and "Lowest was 104/60 mmHg" in records["em-bp"]
    assert "rose from 0.9 mg/dL" in records["em-creat"]
    assert "Lactate 2.6 mmol/L" in records["em-lactate"]
    assert "Sulfonamides" in records["em-allergy-1"]
    assert "2 L oxygen" in records["em-note-1"]
    blob = json.dumps(env.model.requests[0].context)
    assert "Elena" not in blob and "Marsh" not in blob and "SYN-20417" not in blob


def test_question_text_stays_out_of_the_chain_and_the_chat_database(make):
    env = make()
    turn = asked(env.visitor())
    events = json.dumps([e.model_dump(mode="json") for e in env.pipeline.services.audit.list_events(turn["id"])])
    assert QUESTION not in events and "em-hr" not in events
    raw = b"".join(p.read_bytes() for p in env.db.parent.glob("chat.sqlite*"))
    assert QUESTION.encode() not in raw


def test_removing_the_human_decision_from_a_reviewed_record_is_still_caught(make):
    env = make()
    result = env.pipeline.run_transaction()
    assert "human.action_recorded" in result.verification.missing_events


@pytest.mark.parametrize("kind", ["summary", "vitals", "handoff"])
def test_each_workflow_has_its_own_purpose_and_prompt(make, kind):
    env = make()
    client = env.visitor()
    turn = asked(client, question=None, kind=kind)
    assert turn["state"] == "DONE" and turn["title"]
    prompt = env.model.requests[0].prompt_version
    assert not prompt.startswith("chart-question")
    purpose = env.pipeline.services.audit.get_transaction(turn["id"])["purpose"]
    assert not purpose.startswith("tok_")


def test_the_vitals_review_reads_only_vitals_and_notes(make):
    env = make()
    asked(env.visitor(), question=None, kind="vitals")
    ids = {record["id"] for record in env.model.requests[0].context["records"]}
    assert ids == {"em-patient", "em-stay", "em-note-1", "em-hr", "em-rr", "em-spo2", "em-temp", "em-bp"}


def test_treatment_advice_is_withheld_but_recorded(make):
    env = make(Model(text="You should stop metformin.", refs=["em-med-4"]))
    client = env.visitor()
    turn = asked(client)
    assert turn["state"] == "BLOCKED" and turn["output"] is None
    assert "stop metformin" not in json.dumps(turn)
    audit = client.get(f"/chat/turns/{turn['id']}/audit").json()
    assert audit["output"] is None and audit["withheld"] is True
    assert "stop metformin" not in json.dumps(audit)
    assert audit["verification"]["status"] == "VERIFIED"
    record = client.get(f"/chat/turns/{turn['id']}/record").json()
    assert "stop metformin" not in json.dumps(record)


def test_a_sealed_chat_record_cannot_be_reviewed_later(make):
    env = make(Model(text="You should stop metformin.", refs=["em-med-4"]))
    turn = asked(env.visitor())
    response = TestClient(env.app).post(
        f"/transactions/{turn['id']}/review", json={"action": "REJECT"}, headers=ADMIN
    )
    assert response.status_code == 409


def test_visitors_see_only_their_own_records(make):
    env = make()
    first, second = env.visitor(), env.visitor()
    turn = asked(first)
    assert [t["id"] for t in first.get("/chat/turns").json()["turns"]] == [turn["id"]]
    assert second.get("/chat/turns").json()["turns"] == []
    for path in ("", "/audit", "/record"):
        assert second.get(f"/chat/turns/{turn['id']}{path}").status_code == 404
    assert second.delete(f"/chat/turns/{turn['id']}").status_code == 404


def test_visitor_cookie_is_private_and_not_stored_in_clear(make):
    env = make()
    client = env.visitor()
    response = ask(client)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    value = client.cookies["curie_visitor"]
    finish(client, response.json()["id"])
    raw = b"".join(p.read_bytes() for p in env.db.parent.glob("*.sqlite*"))
    assert value.encode() not in raw
    https = env.visitor().post(
        "/chat/turns",
        json={"patient_id": "elena-marsh", "kind": "summary"},
        headers={"x-forwarded-proto": "https"},
    )
    assert "secure" in https.headers["set-cookie"].lower()


def test_chat_token_opens_only_chat_and_chat_needs_it(make):
    env = make()
    client = TestClient(env.app)
    assert client.get("/chat/status").status_code == 401
    assert client.get("/chat/status", headers=ADMIN).status_code == 403
    for path in ("/transactions", "/encounters", "/content/sha256:" + "0" * 64):
        assert client.get(path, headers=CHAT).status_code == 403


def test_chat_is_off_unless_configured(make):
    env = make()
    app = create_app(env.pipeline, auth=AuthConfig(accounts=TOKENS))
    assert TestClient(app).get("/chat/status", headers=CHAT).status_code == 404


@pytest.mark.parametrize(
    "question",
    ["Compare with John, 555-201-0142", "SSN 123-45-6789", "mail a.b@example.com", "MRN 00482913", "born 04/12/1961"],
)
def test_personal_details_are_refused_and_not_kept(make, question):
    env = make()
    response = ask(env.visitor(), question=question)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "personal_details"
    assert question not in response.text
    assert env.model.requests == [] and env.pipeline.services.audit.list_transactions() == []


@pytest.mark.parametrize("question", ["Is BP 104/60 low?", "What changed since 28/12?", "Is 1.4 mg/dL high?"])
def test_clinical_numbers_are_not_mistaken_for_personal_details(make, question):
    assert ask(make().visitor(), question=question).status_code == 202


@pytest.mark.parametrize(
    "body",
    [
        {"patient_id": "elena-marsh", "kind": "question"},
        {"patient_id": "elena-marsh", "kind": "question", "question": "  "},
        {"patient_id": "elena-marsh", "kind": "question", "question": "x" * 501},
        {"patient_id": "elena-marsh", "kind": "summary", "question": "and more"},
        {"patient_id": "elena-marsh", "kind": "nope"},
    ],
)
def test_malformed_requests_are_rejected(make, body):
    assert make().visitor().post("/chat/turns", json=body).status_code == 422


def test_unknown_patient(make):
    assert ask(make().visitor(), patient="nobody").status_code == 404


def test_hourly_limit_says_when_to_come_back(make):
    env = make(limits=ChatLimits(per_visitor=2))
    client = env.visitor()
    asked(client)
    asked(client)
    refused = ask(client)
    assert refused.status_code == 429
    detail = refused.json()["detail"]
    assert detail["code"] == "limit_reached"
    assert datetime.fromisoformat(detail["retry_at"]) == env.now + timedelta(hours=1)
    assert ask(env.visitor()).status_code == 202
    env.now += timedelta(hours=1, seconds=1)
    assert ask(client).status_code == 202


def test_new_cookies_do_not_escape_the_overall_limit(make):
    env = make(limits=ChatLimits(per_hour=2))
    asked(env.visitor())
    asked(env.visitor())
    refused = ask(env.visitor())
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "busy"


def test_questions_wait_in_line_and_can_be_stopped(make):
    env = make(limits=ChatLimits(max_waiting=2))
    env.model.gate.clear()
    client = env.visitor()
    first, second, third = (ask(client).json()["id"] for _ in range(3))
    for _ in range(200):
        if env.model.requests:
            break
        time.sleep(0.01)
    assert client.get(f"/chat/turns/{first}").json()["state"] == "RUNNING"
    assert client.get(f"/chat/turns/{third}").json()["position"] == 2
    full = ask(client)
    assert full.status_code == 503 and full.json()["detail"]["code"] == "busy"
    assert client.delete(f"/chat/turns/{second}").status_code == 204
    assert client.delete(f"/chat/turns/{first}").status_code == 409
    assert client.get(f"/chat/turns/{third}").json()["position"] == 1
    env.model.gate.set()
    assert finish(client, third)["state"] == "DONE"
    assert client.get(f"/chat/turns/{second}").json()["state"] == "CANCELLED"
    assert len(env.model.requests) == 2


def test_model_down_records_nothing(make):
    env = make(available=lambda: False)
    client = env.visitor()
    assert client.get("/chat/status").json()["models"][0]["available"] is False
    refused = ask(client)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "model_unavailable"
    assert env.pipeline.services.audit.list_transactions() == []


def test_a_model_failure_ends_the_turn_and_is_recorded(make):
    env = make()
    env.model.error = TimeoutError("http://127.0.0.1:1234 timed out")
    client = env.visitor()
    turn = asked(client)
    assert turn["state"] == "FAILED" and turn["output"] is None
    assert "127.0.0.1" not in json.dumps(turn)
    audit = client.get(f"/chat/turns/{turn['id']}/audit").json()
    assert audit["status"] == "FAILED"
    assert audit["verification"]["status"] == "INCOMPLETE"


def test_unfinished_turns_are_failed_after_a_restart(make):
    env = make()
    env.model.gate.clear()
    client = env.visitor()
    turn_id = ask(client).json()["id"]
    restarted = ChatService(env.pipeline, env.db, available=lambda: True)
    assert restarted.state_of(turn_id) == "FAILED"
    restarted.close()


def test_text_is_deleted_after_seven_days_and_the_record_still_verifies(make):
    env = make()
    client = env.visitor()
    turn = asked(client)
    events = env.pipeline.services.audit.list_events(turn["id"])
    refs = {e.payload_ref for e in events if e.event_type.value in {"context.manifest.created", "model.responded"}}
    env.now += timedelta(days=6, hours=23)
    assert client.get(f"/chat/turns/{turn['id']}/audit").json()["question"] == QUESTION
    env.now += timedelta(hours=2)
    audit = client.get(f"/chat/turns/{turn['id']}/audit").json()
    assert audit["question"] is None and audit["output"] is None and audit["sources"] == []
    assert audit["text_deleted"] is True
    assert audit["verification"]["status"] == "VERIFIED"
    assert audit["verification"]["checks"]["content_refs"] == "NOT_RUN"
    for ref in refs:
        with pytest.raises(FileNotFoundError):
            env.content.get(ref)
    assert client.get("/chat/turns").json()["turns"][0]["title"] is None


def test_deletion_keeps_text_another_record_still_needs(make):
    env = make()
    early, late = env.visitor(), env.visitor()
    first = asked(early)
    env.now += timedelta(days=3)
    second = asked(late)
    env.now += timedelta(days=5)
    assert early.get(f"/chat/turns/{first['id']}/audit").json()["text_deleted"] is True
    kept = late.get(f"/chat/turns/{second['id']}/audit").json()
    assert kept["question"] == QUESTION
    assert kept["verification"]["checks"]["content_refs"] == "VERIFIED"


def test_samples_are_public_and_the_altered_copy_fails(make):
    env = make()
    env.chat.create_samples()
    listed = env.visitor().get("/chat/turns").json()
    assert listed["turns"] == [] and len(listed["samples"]) == 2
    results = {s["altered"]: s["verification_status"] for s in listed["samples"]}
    assert results == {False: "VERIFIED", True: "TAMPERED"}
    altered = next(s for s in listed["samples"] if s["altered"])
    client = env.visitor()
    audit = client.get(f"/chat/turns/{altered['id']}/audit").json()
    assert audit["verification"]["status"] == "TAMPERED"
    # The stored record itself is untouched.
    assert env.pipeline.load_result(altered["id"]).verification.status == "VERIFIED"
    assert client.delete(f"/chat/turns/{altered['id']}").status_code == 404


def test_audit_reads_are_logged_without_the_visitor_cookie(make):
    env = make()
    client = env.visitor()
    turn = asked(client)
    client.get(f"/chat/turns/{turn['id']}/audit")
    log = env.pipeline.services.audit.list_access_events(turn["id"])
    assert {"run", "output", "access"} <= {e.payload_metadata["action"] for e in log}
    assert client.cookies["curie_visitor"] not in json.dumps([e.model_dump(mode="json") for e in log])


def test_a_flagged_answer_carries_its_warnings(make):
    env = make()
    env.model.summary = "Heart rate fell overnight."
    turn = asked(env.visitor())
    assert turn["state"] == "DONE"
    assert "trend_direction.v1" in turn["warnings"]


def test_the_handoff_note_marks_what_the_model_wrote(make):
    env = make(Model(text="Situation: Here for pneumonia.", refs=("em-problem-1",)))
    client = env.visitor()
    turn = asked(client, question=None, kind="handoff")
    assert [(part["title"], part["source"]) for part in turn["note"]] == [
        ("Situation", "model"),
        ("Background", "chart"),
        ("Assessment", "chart"),
        ("To do", "chart"),
    ]
    assert turn["note"][0]["text"] == "Here for pneumonia."
    assert "repeat lactate" in turn["note"][3]["text"]
    assert turn["output"]["findings"][0]["text"] == "Situation: Here for pneumonia."
    audit = client.get(f"/chat/turns/{turn['id']}/audit").json()
    assert audit["note"] == turn["note"] and audit["verification"]["status"] == "VERIFIED"
    assert any("out of range now" in fact for fact in audit["facts"])
    assert "Sulfonamides" not in json.dumps(client.get(f"/chat/turns/{turn['id']}/record").json())
    env.now += timedelta(days=8)
    assert client.get(f"/chat/turns/{turn['id']}/audit").json()["note"] is None


def test_a_question_has_facts_but_no_note(make):
    env = make()
    turn = asked(env.visitor())
    assert turn["note"] is None
    context = env.model.requests[0].context
    assert "note" not in context and any("Active medicines" in fact for fact in context["facts"])


def test_a_blocked_handoff_shows_no_note(make):
    env = make(Model(text="Situation: Stop lisinopril now."))
    turn = asked(env.visitor(), question=None, kind="handoff")
    assert turn["state"] == "BLOCKED" and turn["note"] is None


def test_the_summary_marks_what_the_model_wrote(make):
    env = make(Model(text="Here for pneumonia.", refs=("em-problem-1",)))
    client = env.visitor()
    turn = asked(client, question=None, kind="summary")
    assert [(part["title"], part["source"]) for part in turn["note"]] == [
        ("Overview", "model"),
        ("Out of range now", "chart"),
        ("From the notes", "chart"),
        ("Problems, allergies and medicines", "chart"),
    ]
    assert "Creatinine 1.4 mg/dL (high), was 0.9" in turn["note"][1]["text"]
    assert client.get(f"/chat/turns/{turn['id']}/audit").json()["verification"]["status"] == "VERIFIED"


def test_the_medication_check_is_gone_but_old_records_still_open(make):
    env = make()
    client = env.visitor()
    assert ask(client, question=None, kind="medications").status_code == 422
    turn = asked(client)
    with sqlite3.connect(env.db) as db:
        db.execute("UPDATE turns SET kind = 'medications' WHERE id = ?", (turn["id"],))
    assert client.get(f"/chat/turns/{turn['id']}/audit").json()["title"] == "Check medications"
    assert client.get("/chat/turns").json()["turns"][0]["title"] == "Check medications"


@pytest.fixture
def two(make):
    """A chat with a hosted model first and a local one second."""
    hosted, local = Model(summary="From outside."), Model(summary="From the Mac mini.")
    up = {"hosted": True, "local": True}
    env = make(hosted)
    env.chat.close()
    env.local, env.up = local, up
    services = env.pipeline.services
    env.chat = ChatService(
        env.pipeline,
        env.db,
        clock=lambda: env.now,
        limits=ChatLimits(max_waiting=2),
        models=[
            ChatModel("hosted", "DeepSeek", env.pipeline, lambda: up["hosted"], outside_service="DeepSeek"),
            ChatModel("local", "Local Mac mini", Pipeline(services, completer=local), lambda: up["local"]),
        ],
    )
    env.app = create_app(env.pipeline, auth=AuthConfig(accounts=TOKENS), chat=env.chat)
    yield env
    local.gate.set()


def test_the_status_lists_each_model_and_where_questions_go(two):
    two.up["local"] = False
    assert two.visitor().get("/chat/status").json()["models"] == [
        {"id": "hosted", "name": "DeepSeek", "outside_service": "DeepSeek", "available": True},
        {"id": "local", "name": "Local Mac mini", "outside_service": None, "available": False},
    ]


def test_each_question_goes_only_to_the_model_it_names(two):
    client = two.visitor()
    first, second, default = asked(client, model="local"), asked(client, model="hosted"), asked(client)
    assert [turn["output"]["summary"] for turn in (first, second, default)] == [
        "From the Mac mini.", "From outside.", "From outside.",
    ]
    assert [turn["model"] for turn in (first, second, default)] == ["Local Mac mini", "DeepSeek", "DeepSeek"]
    assert len(two.local.requests) == 1 and len(two.model.requests) == 2
    assert client.get(f"/chat/turns/{first['id']}/audit").json()["verification"]["status"] == "VERIFIED"


def test_a_question_is_never_moved_to_another_model(two):
    two.up["local"] = False
    refused = ask(two.visitor(), model="local")
    detail = refused.json()["detail"]
    assert refused.status_code == 503 and detail["code"] == "model_unavailable"
    assert "Local Mac mini" in detail["message"]
    assert two.model.requests == [] and two.pipeline.services.audit.list_transactions() == []
    assert asked(two.visitor(), model="hosted")["state"] == "DONE"


def test_a_local_failure_is_not_sent_outside(two):
    two.local.error = TimeoutError("gone")
    assert asked(two.visitor(), model="local")["state"] == "FAILED"
    assert two.model.requests == []


def test_an_unknown_model_is_refused(two):
    refused = ask(two.visitor(), model="gpt")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "unknown_model"
    assert ask(two.visitor(), model="x" * 65).status_code == 422


def test_a_stuck_model_does_not_hold_up_the_other(two):
    client = two.visitor()
    two.local.gate.clear()
    ids = [ask(client, model="local").json()["id"] for _ in range(3)]
    assert ask(client, model="local").json()["detail"]["code"] == "busy"
    assert client.get(f"/chat/turns/{ids[2]}").json()["position"] == 2
    assert asked(client, model="hosted")["state"] == "DONE"
    two.local.gate.set()
    assert [finish(client, one)["state"] for one in ids] == ["DONE"] * 3


def test_a_chat_file_from_before_the_switch_still_opens(tmp_path, make):
    env = make()
    turn = asked(env.visitor())
    env.chat.close()
    db = sqlite3.connect(env.db)
    db.execute("ALTER TABLE turns DROP COLUMN model")
    db.commit()
    db.close()
    env.chat = ChatService(env.pipeline, env.db, available=lambda: True)
    with env.chat._lock:
        visitor = env.chat._db.execute("SELECT visitor FROM turns").fetchone()[0]
    opened = env.chat.turn(visitor, turn["id"])
    assert opened["state"] == "DONE" and opened["model"] is None


def test_the_audit_shows_what_is_known_about_the_model(make):
    class Described(Model):
        def __call__(self, request):
            result = super().__call__(request)
            manifest = result.manifest.model_copy(
                update={
                    "requested_model": "deepseek-flash",
                    "details": {"name": "DeepSeek-V4.1-Flash", "not_provided": ["weights_sha256"]},
                    "reply": {"id": "reply-1", "finish_reason": "stop", "system_fingerprint": "73542ed2"},
                }
            )
            return type(result)(**{**result.__dict__, "manifest": manifest})

    env = make(model=Described())
    visitor = env.visitor()
    turn = asked(visitor)
    audit = visitor.get(f"/chat/turns/{turn['id']}/audit").json()
    steps = {step["event_type"]: step["details"] for step in audit["steps"]}
    assert steps["model.requested"]["model_details"]["name"] == "DeepSeek-V4.1-Flash"
    assert steps["model.requested"]["requested_model"] == "deepseek-flash"
    assert steps["model.requested"]["decoding_params"] is not None
    assert steps["model.responded"]["reply"]["system_fingerprint"] == "73542ed2"
    assert steps["model.responded"]["token_usage"]["prompt_tokens"] == 0
    assert audit["verification"]["status"] == "VERIFIED"
