import json
import shutil
import sqlite3
from datetime import UTC, datetime

import pytest

from curie_audit_plane import cli
from curie_audit_plane.adapters.timestamp import TimestampError, TimestampService
from curie_audit_plane.config import settings
from curie_audit_plane.integrity.chain import link_chain
from curie_audit_plane.integrity.checkpoint import CheckpointError, Checkpoints
from curie_audit_plane.integrity.signing import generate_keypair, sign_hex
from curie_audit_plane.models.enums import HumanActionStatus
from curie_audit_plane.pipeline import Pipeline, PipelineServices
from curie_audit_plane.store.audit import AuditStore
from curie_audit_plane.store.content import ProtectedContentStore
from tests.timestamp_service import make_authority, running, stamp


@pytest.fixture(scope="session")
def authority(tmp_path_factory):
    root = tmp_path_factory.mktemp("tsa")
    make_authority(root)
    return root


class Env:
    def __init__(self, tmp_path, authority, url, received, override):
        self.received, self.override = received, override
        private_key, public_key = generate_keypair()
        self.db = tmp_path / "audit.sqlite"
        self.store = AuditStore(self.db)
        self.pipeline = Pipeline(
            PipelineServices(self.store, ProtectedContentStore(tmp_path / "protected"), private_key, public_key)
        )
        self.folder = tmp_path / "checkpoints"
        self.service = TimestampService(url, authority / "ca.pem")
        self.checkpoints = Checkpoints(self.folder, self.store, self.service)

    def record(self):
        return self.pipeline.run_transaction(human_action=HumanActionStatus.ACCEPT, actor="r").transaction.transaction_id

    def sql(self, statement, *values):
        db = sqlite3.connect(self.db)
        with db:
            db.execute(statement, values)
        db.close()

    def problems(self, **options):
        return self.checkpoints.verify(**options).problems

    def rewrite_and_reseal(self, transaction_id):
        """What someone holding the signing key can do: change a fact and rebuild every hash and signature."""
        events = self.store.list_events(transaction_id)
        changed = [
            event.model_copy(update={"payload_metadata": {**event.payload_metadata, "model_id": "another-model"}})
            if event.event_type.value == "model.requested" else event
            for event in events
        ]
        chain = link_chain(changed)
        leaf = next(e.event_hash for e in chain if e.event_type.value == "transaction.completed")
        seal = chain[-1]
        proof = {
            **seal.payload_metadata, "merkle_root": leaf, "transaction_roots": [leaf],
            "signature": sign_hex(leaf, self.pipeline.services.private_key),
        }
        chain = link_chain([*chain[:-1], seal.model_copy(update={"payload_metadata": proof})])
        for event in chain:
            self.sql(
                "UPDATE events SET event_json = ? WHERE event_id = ?",
                json.dumps(event.model_dump(mode="json"), ensure_ascii=False), event.event_id,
            )


@pytest.fixture
def env(tmp_path, authority):
    with running(authority) as (url, received, override):
        yield Env(tmp_path, authority, url, received, override)


def test_a_checkpoint_covers_every_record_and_access_log(env):
    first, second = env.record(), env.record()
    env.pipeline.record_access(first, actor="a", role="admin", action="access", endpoint="x")
    made = env.checkpoints.create()
    assert {(entry.stream, entry.id) for entry in made.entries} == {
        ("record", first), ("record", second), ("access", first),
    }
    report = env.checkpoints.verify()
    assert report.status == "VERIFIED" and report.problems == [] and report.uncovered == 0
    assert abs((report.stamped[0][1] - datetime.now(UTC)).total_seconds()) < 60


def test_only_a_fingerprint_leaves(env):
    transaction_id = env.record()
    made = env.checkpoints.create()
    (headers, body), = env.received
    assert bytes.fromhex(made.digest()) in body and len(body) < 100
    sent = body + json.dumps(headers).encode()
    for private in (transaction_id, made.statement.root, "curie", str(env.folder)):
        assert private.encode() not in sent.lower()


def test_a_record_rewritten_with_the_real_key_is_caught(env):
    transaction_id = env.record()
    env.checkpoints.create()
    env.rewrite_and_reseal(transaction_id)
    # The record's own check cannot see it.
    assert env.pipeline.load_result(transaction_id).verification.status == "VERIFIED"
    report = env.checkpoints.verify()
    assert report.status == "TAMPERED"
    assert report.problems == [f"record {transaction_id} was changed after checkpoint 1"]


def test_a_deleted_record_is_caught(env):
    kept, gone = env.record(), env.record()
    env.checkpoints.create()
    env.sql("DELETE FROM events WHERE transaction_id = ?", gone)
    env.sql("DELETE FROM transactions WHERE transaction_id = ?", gone)
    assert env.problems() == [f"record {gone} is missing, but checkpoint 1 covers it"]
    assert kept


def test_a_shortened_access_log_is_caught(env):
    transaction_id = env.record()
    for _ in range(2):
        env.pipeline.record_access(transaction_id, actor="a", role="admin", action="access", endpoint="x")
    env.checkpoints.create()
    env.sql("DELETE FROM access_events WHERE sequence_number = 1")
    assert env.problems() == [f"access log {transaction_id} was cut short after checkpoint 1"]


@pytest.mark.parametrize("damage", ["replace(event_json, 'stub', 'other')", "'not json'"])
def test_an_edit_that_leaves_the_stored_hash_alone_is_caught(env, damage):
    transaction_id = env.record()
    env.checkpoints.create()
    env.sql(f"UPDATE events SET event_json = {damage} WHERE sequence_number > 3")
    assert env.problems() == [f"record {transaction_id} was changed after checkpoint 1"]


def test_a_waiting_record_may_still_get_its_decision(env):
    waiting = env.pipeline.run_transaction(human_action=None).transaction.transaction_id
    env.checkpoints.create()
    env.pipeline.record_human_action(waiting, action=HumanActionStatus.ACCEPT, actor="reviewer")
    new = env.record()
    report = env.checkpoints.verify()
    assert report.status == "VERIFIED" and report.uncovered == 2
    env.checkpoints.create()
    assert env.checkpoints.verify().uncovered == 0 and new


def test_nothing_new_makes_no_new_checkpoint(env):
    env.record()
    assert env.checkpoints.create() is not None
    assert env.checkpoints.create() is None and len(env.received) == 1


def test_damaged_records_are_not_stamped_as_good(env):
    env.record()
    env.sql("UPDATE events SET event_json = replace(event_json, 'stub', 'other')")
    with pytest.raises(CheckpointError, match="already damaged"):
        env.checkpoints.create()
    assert env.received == []


def test_an_earlier_problem_stops_a_new_checkpoint(env):
    transaction_id = env.record()
    env.checkpoints.create()
    env.rewrite_and_reseal(transaction_id)
    with pytest.raises(CheckpointError, match="was changed after checkpoint 1"):
        env.checkpoints.create()


def test_an_edited_checkpoint_is_caught(env):
    gone = env.record()
    env.record()
    env.checkpoints.create()
    env.sql("DELETE FROM events WHERE transaction_id = ?", gone)
    path = env.folder / "000001.json"
    body = json.loads(path.read_text())
    body["entries"] = [entry for entry in body["entries"] if entry["id"] != gone]
    path.write_text(json.dumps(body))
    assert env.problems() == ["checkpoint 1 does not match its own list of records"]
    from curie_audit_plane.integrity.checkpoint import Checkpoint, entries_root

    body["statement"]["entry_count"] = 1
    body["statement"]["root"] = entries_root(Checkpoint.model_validate(body).entries)
    path.write_text(json.dumps(body))
    assert env.problems() == ["checkpoint 1 has a timestamp that does not match it"]


def test_a_stamp_from_another_service_is_not_accepted(env, tmp_path):
    env.record()
    env.checkpoints.create()
    other = make_authority(tmp_path / "other")
    checks = Checkpoints(env.folder, env.store, TimestampService(env.service.url, other))
    assert checks.verify().problems == ["checkpoint 1 has a timestamp that does not match it"]


def test_a_missing_middle_checkpoint_is_caught(env):
    for _ in range(3):
        env.record()
        env.checkpoints.create()
    (env.folder / "000002.json").unlink()
    assert env.problems() == ["checkpoint 2 is missing"]


def test_removing_the_newest_checkpoint_is_caught_only_with_copies(env, tmp_path):
    env.record()
    env.checkpoints.create()
    gone = env.record()
    env.checkpoints.create()
    copies = tmp_path / "elsewhere"
    shutil.copytree(env.folder, copies)
    env.sql("DELETE FROM events WHERE transaction_id = ?", gone)
    (env.folder / "000002.json").unlink()
    assert env.problems() == []
    assert env.problems(copies=copies) == [
        "checkpoint 2 is not the same here as in the copies",
        f"record {gone} is missing, but checkpoint 2 covers it",
    ]
    with pytest.raises(CheckpointError, match="no checkpoints"):
        env.checkpoints.verify(copies=tmp_path / "empty")


def test_a_damaged_checkpoint_file_is_reported(env):
    env.record()
    env.checkpoints.create()
    (env.folder / "000001.json").write_text("{}")
    assert env.problems() == ["checkpoint 1 cannot be read"]


@pytest.mark.parametrize(
    "reply",
    [
        lambda body: (500, b"down"),
        lambda body: (200, b"not a timestamp"),
        lambda body: (200, b"x" * 200_000),
    ],
)
def test_a_bad_answer_saves_nothing(env, reply):
    env.record()
    env.override["reply"] = reply
    with pytest.raises(TimestampError):
        env.checkpoints.create()
    assert not list(env.folder.glob("*"))


def test_an_old_answer_played_back_is_refused(env, authority):
    env.record()
    old = []
    env.override["reply"] = lambda body: (200, old[0]) if old else (200, old.append(stamp(authority, body)) or old[0])
    env.checkpoints.create()
    env.record()
    with pytest.raises(TimestampError):
        env.checkpoints.create()
    assert len(list(env.folder.glob("*.json"))) == 1


def test_an_unreachable_service_saves_nothing(env, authority):
    env.record()
    checks = Checkpoints(env.folder, env.store, TimestampService("http://127.0.0.1:9/", authority / "ca.pem"))
    with pytest.raises(TimestampError, match="could not be reached"):
        checks.create()


@pytest.mark.parametrize("url", ["", "http://timestamp.example.com", "ftp://127.0.0.1/", "http://127.0.0.1.example.com/"])
def test_only_https_or_this_computer_is_allowed(authority, url):
    with pytest.raises(TimestampError):
        TimestampService(url, authority / "ca.pem").stamp("a" * 64)


def test_the_commands(env, authority, tmp_path, monkeypatch, capsys):
    env.record()
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "timestamp_url", "")
    with pytest.raises(SystemExit, match="CAP_TIMESTAMP_URL"):
        cli.main(["checkpoint"])
    assert env.received == []
    monkeypatch.setattr(settings, "timestamp_url", env.service.url)
    monkeypatch.setattr(settings, "timestamp_ca_file", authority / "ca.pem")
    assert cli.main(["checkpoint"]) == 0
    assert cli.main(["verify-checkpoints"]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    env.sql("DELETE FROM events")
    assert cli.main(["verify-checkpoints"]) == 1
    assert "TAMPERED" in capsys.readouterr().out
