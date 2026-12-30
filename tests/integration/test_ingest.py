"""External transaction ingest from curie-prediction-pipeline (live adapter)."""

import copy

from tests.integration.test_api import ADMIN, INVESTIGATOR, REVIEWER, _client, _headers


def _envelope(**overrides) -> dict:
    body = {
        "source_system": "curie-prediction-pipeline",
        "workflow": "alert-narrative",
        "subject": "Patient/SYN-MAYA-001",
        "correlation_id": "alert-demo-critical-001",
        "inputs": [
            {"resource_type": "Observation", "resource_id": "obs-lactate-1"},
            {"resource_type": "Observation", "resource_id": "obs-platelets-1"},
        ],
        "model_context": {"alert_id": "alert-demo-critical-001", "score": 11, "tier": "critical"},
        "model": {
            "model_id": "medgemma-4b-it-mlx",
            "provider_id": "lm-studio",
            "endpoint": "http://127.0.0.1:1234/v1",
            "model_version": "medgemma-4b-it-mlx",
            "prompt_version": "grp-alert-narrative.v1",
            "decoding_params": {"temperature": 0.0, "max_tokens": 400},
            "runtime": "openai-compatible",
        },
        "model_status": "ok",
        "output": {
            "summary": "SOFA 11 driven by lactate and platelets.",
            "findings": [{"text": "Lactate is elevated.", "evidence_refs": ["obs-lactate-1"]}],
            "evidence_references": ["obs-lactate-1"],
            "uncertainty": "",
            "assumptions": [],
            "missing_data": [],
            "follow_up_questions": [],
        },
        "guardrails": [
            {
                "rule_id": "grp.claim_grounding",
                "rule_version": "1",
                "result": "PASS",
                "severity": "info",
                "message": "3/3 claims cite evidence in context",
            }
        ],
    }
    body.update(overrides)
    return body


def test_ingest_seals_external_transaction_waiting_for_review(tmp_path):
    client = _client(tmp_path)
    res = client.post("/transactions/ingest", json=_envelope(), headers=_headers(REVIEWER))
    assert res.status_code == 200, res.text
    body = res.json()
    tx_id = body["transaction"]["transaction_id"]
    assert body["transaction"]["status"] == "WAITING_FOR_REVIEW"
    assert body["transaction"]["purpose"] == "alert-narrative"
    assert body["transaction"]["subject_ref"].startswith("tok_")

    events = client.get(f"/transactions/{tx_id}/events", headers=_headers()).json()["events"]
    types = [e["event_type"] for e in events]
    assert types[:7] == [
        "transaction.started",
        "input.manifest.created",
        "transformation.applied",
        "context.manifest.created",
        "model.requested",
        "model.responded",
        "structured_output.validated",
    ]
    assert "guardrail.completed" in types
    assert all(e["actor_service"] == "curie-prediction-pipeline" for e in events)
    started = events[0]["payload_metadata"]
    assert started["external"] is True
    assert started["correlation_ref"].startswith("tok_")
    assert "SYN-MAYA-001" not in res.text
    assert "SYN-MAYA-001" not in str(events)


def test_ingested_transaction_accepts_review_and_verifies(tmp_path):
    client = _client(tmp_path)
    tx_id = client.post(
        "/transactions/ingest", json=_envelope(), headers=_headers(REVIEWER)
    ).json()["transaction"]["transaction_id"]
    reviewed = client.post(
        f"/transactions/{tx_id}/review",
        json={"action": "ACCEPT", "comment": "True positive"},
        headers=_headers(REVIEWER),
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["transaction"]["status"] == "COMPLETED"
    verified = client.post(f"/transactions/{tx_id}/verify", headers=_headers(INVESTIGATOR))
    assert verified.json()["status"] == "VERIFIED"
    assert verified.json()["missing_events"] == []


def test_blocked_guardrail_marks_transaction_blocked_and_reject_completes(tmp_path):
    client = _client(tmp_path)
    env = _envelope()
    env["guardrails"][0]["result"] = "BLOCK"
    env["guardrails"][0]["message"] = "ungrounded claim quarantined"
    tx = client.post("/transactions/ingest", json=env, headers=_headers(REVIEWER)).json()
    assert tx["transaction"]["status"] == "BLOCKED"
    tx_id = tx["transaction"]["transaction_id"]
    rejected = client.post(
        f"/transactions/{tx_id}/review", json={"action": "REJECT"}, headers=_headers(REVIEWER)
    )
    assert rejected.json()["transaction"]["status"] == "COMPLETED"
    assert rejected.json()["transaction"]["human_action"] == "REJECT"


def test_model_error_records_failed_transaction(tmp_path):
    client = _client(tmp_path)
    env = _envelope(model_status="error")
    env["guardrails"][0]["result"] = "ERROR"
    res = client.post("/transactions/ingest", json=env, headers=_headers(REVIEWER))
    assert res.status_code == 200
    assert res.json()["transaction"]["status"] == "FAILED"


def test_ingest_rejects_unknown_workflow_source_and_prompt(tmp_path):
    client = _client(tmp_path)
    for override in (
        {"workflow": "free-text-anything"},
        {"source_system": "some-other-system"},
    ):
        res = client.post("/transactions/ingest", json=_envelope(**override), headers=_headers())
        assert res.status_code == 422, override
    env = _envelope()
    env["model"]["prompt_version"] = "not-allowlisted.v9"
    assert client.post("/transactions/ingest", json=env, headers=_headers()).status_code == 422


def test_ingest_rejects_unknown_fields_and_credentialed_endpoints(tmp_path):
    client = _client(tmp_path)
    assert (
        client.post(
            "/transactions/ingest", json=_envelope(prompt="raw prompt"), headers=_headers()
        ).status_code
        == 422
    )
    env = copy.deepcopy(_envelope())
    env["model"]["endpoint"] = "https://user:secret@api.example.com/v1?key=abc"
    res = client.post("/transactions/ingest", json=env, headers=_headers())
    assert res.status_code == 200
    tx_id = res.json()["transaction"]["transaction_id"]
    events = client.get(f"/transactions/{tx_id}/events", headers=_headers()).json()["events"]
    model_event = next(e for e in events if e["event_type"] == "model.requested")
    assert model_event["payload_metadata"]["endpoint"] == "https://api.example.com/v1"
    assert "secret" not in str(events)


def test_ingest_requires_ingest_role(tmp_path):
    client = _client(tmp_path)
    assert client.post("/transactions/ingest", json=_envelope()).status_code == 401
    assert (
        client.post(
            "/transactions/ingest", json=_envelope(), headers=_headers(INVESTIGATOR)
        ).status_code
        == 403
    )
    assert (
        client.post("/transactions/ingest", json=_envelope(), headers=_headers(ADMIN)).status_code
        == 200
    )


def test_ingested_transaction_is_not_replayable(tmp_path):
    client = _client(tmp_path)
    tx_id = client.post(
        "/transactions/ingest", json=_envelope(), headers=_headers(REVIEWER)
    ).json()["transaction"]["transaction_id"]
    res = client.post(f"/transactions/{tx_id}/replay", headers=_headers(INVESTIGATOR))
    assert res.status_code == 409


CALL = {
    "sent_at": "2026-09-30T19:30:00.000+00:00",
    "finished_at": "2026-09-30T19:30:01.250+00:00",
    "latency_ms": 1250.0,
    "http_status": 200,
    "finish_reason": "stop",
    "response_model": "kimi-k3-20260901",
    "response_id": "chatcmpl-abc",
    "system_prompt_sha256": "a" * 64,
    "reasoning_present": True,
    "request_body": {"model": "kimi-k3", "messages": [{"role": "user", "content": "SECRET-PROMPT"}]},
    "raw_output": '{"narrative": "RAW-MODEL-TEXT"}',
}


def test_call_telemetry_is_sealed_with_raw_text_only_in_protected_store(tmp_path):
    client = _client(tmp_path)
    usage = {"prompt_tokens": 900, "completion_tokens": 120, "cached_tokens": 64}
    res = client.post(
        "/transactions/ingest",
        json=_envelope(call=CALL, token_usage=usage),
        headers=_headers(REVIEWER),
    )
    assert res.status_code == 200, res.text
    tx_id = res.json()["transaction"]["transaction_id"]
    events = client.get(f"/transactions/{tx_id}/events", headers=_headers()).json()["events"]
    by_type = {e["event_type"]: e["payload_metadata"] for e in events}

    requested = by_type["model.requested"]
    assert requested["sent_at"].startswith("2026-09-30T19:30:00")
    assert requested["system_prompt_sha256"] == "a" * 64
    responded = by_type["model.responded"]
    assert responded["finish_reason"] == "stop"
    assert responded["response_model"] == "kimi-k3-20260901"
    assert responded["latency_ms"] == 1250.0
    assert responded["reasoning_present"] is True
    assert responded["token_usage"] == usage

    assert "SECRET-PROMPT" not in str(events) and "RAW-MODEL-TEXT" not in str(events)
    protected = tmp_path / "protected"
    raw = (protected / responded["raw_output_digest"]).read_text()
    assert raw == CALL["raw_output"]
    assert responded["raw_output_ref"] == f"sha256:{responded['raw_output_digest']}"
    assert "SECRET-PROMPT" in (protected / requested["request_body_digest"]).read_text()

    review = client.post(
        f"/transactions/{tx_id}/review", json={"action": "ACCEPT"}, headers=_headers(REVIEWER)
    )
    assert review.status_code == 200, review.text
    verified = client.post(f"/transactions/{tx_id}/verify", headers=_headers(INVESTIGATOR))
    assert verified.json()["status"] == "VERIFIED"


def test_call_rejects_reasoning_text_and_naive_timestamps(tmp_path):
    client = _client(tmp_path)
    for bad in ({"reasoning_content": "hidden"}, {"sent_at": "2026-09-30T19:30:00"}):
        res = client.post(
            "/transactions/ingest",
            json=_envelope(call=CALL | bad),
            headers=_headers(REVIEWER),
        )
        assert res.status_code == 422, bad


def test_curie_fhir_draft_is_accepted_and_tagged_with_its_source(tmp_path):
    client = _client(tmp_path)
    body = _envelope(
        source_system="curie-fhir",
        workflow="fhir-draft",
        subject="IngestionInput/3f2c",
        correlation_id="run-1",
        inputs=[{"resource_type": "IngestionInput", "resource_id": "3f2c"}],
    )
    body["model"]["prompt_version"] = "fhir-draft.v1"
    res = client.post("/transactions/ingest", json=body, headers=_headers(REVIEWER))
    assert res.status_code == 200, res.text
    tx = res.json()["transaction"]
    assert tx["purpose"] == "fhir-draft"
    events = client.get(
        f"/transactions/{tx['transaction_id']}/events", headers=_headers()
    ).json()["events"]
    assert {e["actor_service"] for e in events} == {"curie-fhir"}
