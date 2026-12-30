"""Phase 1 of docs/design/console-and-backend-v2.md: what the record and the API must not misreport."""

import threading

import pytest

from curie_audit_plane.integrity.signing import generate_keypair
from curie_audit_plane.models.enums import (
    EventType,
    GuardrailStatus,
    HumanActionStatus,
    TransactionStatus,
)
from curie_audit_plane.pipeline import DispositionConflictError, Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore
from tests.integration.test_api import INVESTIGATOR, REVIEWER, _client, _headers
from tests.integration.test_ingest import _envelope

SEAL_EVENTS = [
    EventType.HUMAN_ACTION_RECORDED,
    EventType.TRANSACTION_COMPLETED,
    EventType.INTEGRITY_PROOF_COMMITTED,
]


def _guardrail(rule_id: str, result: str, message: str) -> dict:
    return {
        "rule_id": rule_id,
        "rule_version": "1",
        "result": result,
        "severity": "info",
        "message": message,
    }


def _ingest(client, *guardrails: dict) -> dict:
    body = _envelope(guardrails=list(guardrails)) if guardrails else _envelope()
    response = client.post("/transactions/ingest", json=body, headers=_headers(REVIEWER))
    assert response.status_code == 200, response.text
    return response.json()


def _tx_id(body: dict) -> str:
    return body["transaction"]["transaction_id"]


def _run(client) -> str:
    return _tx_id(client.post("/transactions/run", json={}, headers=_headers()).json())


def _pipeline(client) -> Pipeline:
    return client.app.state.pipeline


# Worst guardrail


@pytest.mark.parametrize(
    ("results", "worst"),
    [
        (["PASS", "PASS"], "PASS"),
        (["WARN", "PASS"], "WARN"),
        (["WARN", "BLOCK", "PASS"], "BLOCK"),
        (["BLOCK", "ERROR", "WARN", "PASS"], "ERROR"),
    ],
)
def test_overview_reports_the_worst_guardrail_not_the_last(tmp_path, results, worst):
    client = _client(tmp_path)
    created = _ingest(
        client, *[_guardrail(f"rule.{n}", result, f"message {n}") for n, result in enumerate(results)]
    )
    overview = client.get(f"/transactions/{_tx_id(created)}", headers=_headers()).json()["overview"]
    index = results.index(worst)
    assert overview["worst_guardrail"] == {
        "rule_id": f"rule.{index}",
        "result": worst,
        "message": f"message {index}",
        "result_count": results.count(worst),
        "check_count": len(results),
    }


def test_overview_has_no_worst_guardrail_before_any_check_ran(tmp_path):
    client = _client(tmp_path)
    pipeline = _pipeline(client)
    pipeline.completer = lambda _request: (_ for _ in ()).throw(RuntimeError("model unavailable"))
    overview = client.get(f"/transactions/{_run(client)}", headers=_headers()).json()["overview"]
    assert overview["worst_guardrail"] is None


# Replay output gate


def test_replay_withholds_output_from_roles_without_output_permission(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)
    replay = client.post(f"/transactions/{tx_id}/replay", headers=_headers(INVESTIGATOR))
    assert replay.status_code == 200
    body = replay.json()
    assert body["result"] == "EXACT_MATCH"
    assert body["original_digest"] == body["replay_digest"]
    assert body["output_withheld"] is True
    assert body["original_output"] is body["modified_output"] is body["replay_output"] is None
    output = client.get(f"/transactions/{tx_id}/output", headers=_headers(REVIEWER)).json()["output"]
    assert output["summary"] not in replay.text
    assert output["findings"][0]["text"] not in replay.text


def test_replay_withholds_human_modified_output(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)
    output = client.get(f"/transactions/{tx_id}/output", headers=_headers(REVIEWER)).json()["output"]
    client.post(
        f"/transactions/{tx_id}/review",
        json={"action": "MODIFY", "modified_output": {**output, "summary": "Clinician wrote this."}},
        headers=_headers(REVIEWER),
    )
    replay = client.post(f"/transactions/{tx_id}/replay", headers=_headers(INVESTIGATOR))
    assert "Clinician wrote this." not in replay.text
    assert replay.json()["modified_event_id"]


def test_replay_that_returns_output_is_audited_as_an_output_read(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)

    def output_reads() -> list[str]:
        return [
            str(event.payload_metadata["actor"])
            for event in _pipeline(client).services.audit.list_access_events(tx_id)
            if event.payload_metadata["action"] == "output"
        ]

    client.post(f"/transactions/{tx_id}/replay", headers=_headers(INVESTIGATOR))
    assert output_reads() == []
    admin = client.post(f"/transactions/{tx_id}/replay", headers=_headers()).json()
    assert admin["original_output"]["summary"]
    assert admin["output_withheld"] is False
    assert output_reads() == ["admin@curie.local"]


# All-or-nothing decisions


@pytest.mark.parametrize("failing", SEAL_EVENTS)
def test_failure_while_sealing_leaves_nothing_and_can_be_retried(tmp_path, monkeypatch, failing):
    client = _client(tmp_path)
    tx_id = _run(client)
    pipeline = _pipeline(client)
    audit = pipeline.services.audit
    before = audit.list_events(tx_id)
    real_append = audit.append_event

    def crash_after_write(event):
        real_append(event)
        if event.event_type == failing:
            raise RuntimeError("crash while sealing")

    monkeypatch.setattr(audit, "append_event", crash_after_write)
    with pytest.raises(RuntimeError, match="crash while sealing"):
        pipeline.record_human_action(tx_id, action=HumanActionStatus.ACCEPT, actor="r")
    assert audit.list_events(tx_id) == before
    assert audit.get_transaction(tx_id)["status"] == "WAITING_FOR_REVIEW"

    monkeypatch.setattr(audit, "append_event", real_append)
    retried = pipeline.record_human_action(tx_id, action=HumanActionStatus.ACCEPT, actor="r")
    assert retried.transaction.status == TransactionStatus.COMPLETED
    assert retried.verification.status.value == "VERIFIED"


def test_failure_writing_final_status_rolls_the_decision_back(tmp_path, monkeypatch):
    client = _client(tmp_path)
    tx_id = _run(client)
    pipeline = _pipeline(client)
    audit = pipeline.services.audit
    before = audit.list_events(tx_id)

    def crash(*_args, **_kwargs):
        raise RuntimeError("crash")

    monkeypatch.setattr(audit, "set_status", crash)
    with pytest.raises(RuntimeError):
        pipeline.record_human_action(tx_id, action=HumanActionStatus.REJECT, actor="r")
    assert audit.list_events(tx_id) == before


# One decision per transaction


def _race(pipelines: list[Pipeline], tx_id: str) -> list[object]:
    barrier = threading.Barrier(len(pipelines))
    outcomes: list[object] = []

    def decide(pipeline: Pipeline, action: HumanActionStatus) -> None:
        barrier.wait()
        try:
            outcomes.append(pipeline.record_human_action(tx_id, action=action, actor=action.value))
        except Exception as exc:  # noqa: BLE001 - the outcome type is what is under test
            outcomes.append(exc)

    threads = [
        threading.Thread(target=decide, args=(pipeline, action))
        for pipeline, action in zip(
            pipelines, [HumanActionStatus.ACCEPT, HumanActionStatus.REJECT], strict=True
        )
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


@pytest.mark.parametrize("separate_connections", [False, True])
def test_simultaneous_decisions_record_one_and_report_a_conflict(tmp_path, separate_connections):
    private_key, public_key = generate_keypair()

    def build() -> Pipeline:
        return Pipeline(
            PipelineServices(
                audit=AuditStore(tmp_path / "audit.sqlite"),
                content=ProtectedContentStore(tmp_path / "protected"),
                private_key=private_key,
                public_key=public_key,
                key_id="test-key",
            )
        )

    first = build()
    second = build() if separate_connections else first
    for _ in range(10):
        tx_id = first.run_transaction(human_action=None).transaction.transaction_id
        outcomes = _race([first, second], tx_id)
        conflicts = [item for item in outcomes if isinstance(item, DispositionConflictError)]
        assert len(conflicts) == 1, outcomes
        recorded = first.load_result(tx_id)
        assert conflicts[0].recorded_action == recorded.transaction.human_action.value
        assert recorded.verification.status.value == "VERIFIED"


def test_second_review_returns_409_with_the_recorded_decision(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)
    url = f"/transactions/{tx_id}/review"
    assert client.post(url, json={"action": "REJECT"}, headers=_headers(REVIEWER)).status_code == 200
    second = client.post(
        url, json={"action": "ACCEPT", "comment": "private note"}, headers=_headers(REVIEWER)
    )
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["code"] == "already_reviewed"
    assert detail["human_action"] == "REJECT"
    assert detail["recorded_at"]
    assert "private note" not in second.text
    results = [
        event.payload_metadata["result"]
        for event in _pipeline(client).services.audit.list_access_events(tx_id)
        if event.payload_metadata["action"] == "review"
    ]
    assert results == ["ok", "conflict"]


def test_failed_transaction_cannot_be_reviewed(tmp_path):
    client = _client(tmp_path)
    failed = _ingest(client, _guardrail("rule.0", "ERROR", "checker crashed"))
    assert failed["transaction"]["status"] == "FAILED"
    tx_id = _tx_id(failed)
    before = _pipeline(client).services.audit.list_events(tx_id)
    response = client.post(
        f"/transactions/{tx_id}/review", json={"action": "ACCEPT"}, headers=_headers(REVIEWER)
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_awaiting_review"
    assert _pipeline(client).services.audit.list_events(tx_id) == before


def test_review_of_unknown_transaction_is_404(tmp_path):
    client = _client(tmp_path)
    response = client.post(
        "/transactions/nope/review", json={"action": "ACCEPT"}, headers=_headers(REVIEWER)
    )
    assert response.status_code == 404


# Blocked output


def test_accepting_blocked_output_without_override_is_refused(tmp_path):
    client = _client(tmp_path)
    tx_id = _tx_id(_ingest(client, _guardrail("rule.0", "BLOCK", "no evidence")))
    before = _pipeline(client).services.audit.list_events(tx_id)
    refused = client.post(
        f"/transactions/{tx_id}/review", json={"action": "ACCEPT"}, headers=_headers(REVIEWER)
    )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "override_required"
    assert _pipeline(client).services.audit.list_events(tx_id) == before


def test_accepting_blocked_output_with_override_records_the_policy(tmp_path):
    client = _client(tmp_path)
    tx_id = _tx_id(_ingest(client, _guardrail("rule.0", "BLOCK", "no evidence")))
    accepted = client.post(
        f"/transactions/{tx_id}/review",
        json={"action": "ACCEPT", "override_policy_version": "override.v1"},
        headers=_headers(REVIEWER),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["transaction"]["status"] == "COMPLETED"
    events = client.get(f"/transactions/{tx_id}/events", headers=_headers()).json()["events"]
    human = next(event for event in events if event["event_type"] == "human.action_recorded")
    assert human["payload_metadata"]["override_policy_version"] == "override.v1"
    overview = client.get(f"/transactions/{tx_id}", headers=_headers()).json()["overview"]
    assert overview["worst_guardrail"]["result"] == GuardrailStatus.BLOCK.value


# Checks that did not run


def test_unsealed_record_reports_proof_checks_as_not_run(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)
    report = client.post(f"/transactions/{tx_id}/verify", headers=_headers()).json()
    assert report["checks"] == {
        "chain": "VERIFIED",
        "merkle": "NOT_RUN",
        "signature": "NOT_RUN",
        "content_refs": "VERIFIED",
        "required_events": "INCOMPLETE",
    }
    research = client.get(f"/transactions/{tx_id}/research-export", headers=_headers()).json()
    assert research["integrity"]["checks"] == report["checks"]


def test_sealed_record_reports_every_check_verified(tmp_path):
    client = _client(tmp_path)
    tx_id = _run(client)
    client.post(f"/transactions/{tx_id}/review", json={"action": "ACCEPT"}, headers=_headers())
    report = client.post(f"/transactions/{tx_id}/verify", headers=_headers()).json()
    assert set(report["checks"].values()) == {"VERIFIED"}
