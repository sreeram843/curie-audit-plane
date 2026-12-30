"""Public chat over invented patients: queue, limits, privacy, and the visitor's audit view.

Every turn is an ordinary audit transaction recorded without human review. This module
adds only what an open, no-login page needs around it.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from uuid import uuid4

from curie_audit_plane.fhir.context import context_records
from curie_audit_plane.fhir.synthetic import SyntheticPatients
from curie_audit_plane.integrity.chain import per_event_hash_statuses
from curie_audit_plane.integrity.verifier import verify_transaction
from curie_audit_plane.models.enums import (
    HUMAN_REVIEW_NOT_REQUIRED,
    EventType,
    GuardrailStatus,
    TransactionStatus,
    VerificationStatus,
)
from curie_audit_plane.models.event import AuditEventRecord
from curie_audit_plane.models.manifests import StructuredRationale
from curie_audit_plane.models.report import VerificationReport
from curie_audit_plane.pipeline import Pipeline, TransactionResult

RETENTION = timedelta(days=7)
WINDOW = timedelta(hours=1)
LIST_LIMIT = 50
_SAMPLE = "sample"
_PERSONAL_DETAILS = (
    ("an email address", re.compile(r"[\w.+-]+@[\w-]+\.\w+")),
    ("a social security number", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("a phone number", re.compile(r"(?:\(?\b\d{3}\)?[ .-]?)?\b\d{3}[ .-]\d{4}\b")),
    ("a date of birth", re.compile(r"\b(?:dob|born|birth\w*)\b[^.?!]{0,20}\d", re.IGNORECASE)),
    ("a record number", re.compile(r"\bMRN\W{0,3}\w*\d|\b\d{7,}\b", re.IGNORECASE)),
)
# Only these reach the visitor; the rest of an event stays in the downloadable record.
_PUBLIC_METADATA = (
    "operation_name",
    "item_count",
    "included_counts",
    "model_id",
    "requested_model",
    "provider_id",
    "model_details",
    "decoding_params",
    "token_usage",
    "reply",
    "prompt_version",
    "requested_at",
    "responded_at",
    "finding_count",
    "rule_id",
    "result",
    "message",
    "error_code",
    "output_withheld",
    "key_id",
)
_TEXT_EVENTS = {
    EventType.CONTEXT_MANIFEST_CREATED,
    EventType.MODEL_RESPONDED,
    EventType.STRUCTURED_OUTPUT_VALIDATED,
    EventType.REPLAY_RECORDED,
}


@dataclass(frozen=True)
class Workflow:
    purpose: str
    prompt_version: str
    title: str = ""
    request: str = ""
    scope: str = "all"
    # Heading for the part the model writes when code fills the rest.
    opening: str = ""


WORKFLOWS = {
    "question": Workflow("chart-question", "chart-question.v3"),
    "summary": Workflow(
        "chart-summary", "chart-summary.v4", "Summarize chart", "Summarize this patient's chart.",
        scope="summary", opening="Overview",
    ),
    "vitals": Workflow(
        "vitals-review", "vitals-review.v1", "Review vitals trends", "How have the vital signs changed?",
        scope="vitals",
    ),
    "handoff": Workflow(
        "handoff-note", "handoff-note.v2", "Draft handoff note", "Draft a shift handoff note.",
        scope="handoff", opening="Situation",
    ),
}
# No longer offered. Records made before it was removed still open under this name.
_RETIRED_TITLES = {"medications": "Check medications"}


@dataclass(frozen=True)
class ChatLimits:
    per_visitor: int = 20
    # Clearing cookies makes a new visitor, not a new network.
    per_network: int = 40
    per_hour: int = 200
    max_waiting: int = 5


@dataclass(frozen=True)
class ChatModel:
    """One model a visitor can choose. Questions never move between models by themselves."""

    id: str
    name: str
    pipeline: Pipeline
    available: Callable[[], bool]
    outside_service: str | None = None


class ChatRefused(Exception):
    def __init__(
        self, status: int, code: str, message: str, retry_at: datetime | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_at = retry_at


def personal_detail(text: str) -> str | None:
    """Kind of personal detail a question seems to hold. Cannot recognise names."""
    return next((kind for kind, pattern in _PERSONAL_DETAILS if pattern.search(text)), None)


def visitor_key(cookie: str) -> str:
    return hashlib.sha256(cookie.encode("utf-8")).hexdigest()


def _not_found() -> ChatRefused:
    return ChatRefused(404, "not_found", "no such record in this browser")


class ChatService:
    def __init__(
        self,
        pipeline: Pipeline,
        db_path: Path,
        *,
        models: Sequence[ChatModel] = (),
        available: Callable[[], bool] = lambda: False,
        limits: ChatLimits | None = None,
        patients: SyntheticPatients | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.pipeline = pipeline
        self.limits = limits or ChatLimits()
        self.patients = patients or SyntheticPatients()
        self._now = clock
        # The first is used when a question names none.
        chosen = models or [ChatModel("local", "Local model", pipeline, available)]
        self.models = {model.id: model for model in chosen}
        self._probed: dict[str, tuple[float, bool]] = {}
        self._lock = threading.RLock()
        # Scrambled network marks, in memory only.
        self._networks: dict[str, list[datetime]] = {}
        # Question text lives here only until the pipeline stores it as protected content.
        self._waiting_text: dict[str, str] = {}
        # One line per model, so a stuck one does not hold up the others.
        self._workers = {
            key: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"chat-{key}") for key in self.models
        }
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY,
                visitor TEXT NOT NULL,
                patient_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                text_deleted INTEGER NOT NULL DEFAULT 0,
                altered INTEGER NOT NULL DEFAULT 0,
                model TEXT
            )
            """
        )
        if "model" not in {row["name"] for row in self._db.execute("PRAGMA table_info(turns)")}:
            self._db.execute("ALTER TABLE turns ADD COLUMN model TEXT")
        self._db.execute("CREATE INDEX IF NOT EXISTS turns_visitor ON turns(visitor, created_at)")
        # Nothing is running yet, so anything still open was cut off by a restart.
        self._db.execute("UPDATE turns SET state = 'FAILED' WHERE state IN ('QUEUED', 'RUNNING')")

    def close(self) -> None:
        for worker in self._workers.values():
            worker.shutdown(wait=True, cancel_futures=True)
        with self._lock:
            self._db.close()

    # Asking

    def available(self, model: ChatModel) -> bool:
        seen = self._probed.get(model.id)
        if seen is None or monotonic() - seen[0] > 5:
            up = model.available()
            seen = self._probed[model.id] = (monotonic(), up)
        return seen[1]

    def status(self, visitor: str | None) -> dict[str, object]:
        used = self._recent(visitor) if visitor else []
        remaining = max(0, self.limits.per_visitor - len(used))
        return {
            "models": [
                {
                    "id": model.id,
                    "name": model.name,
                    "outside_service": model.outside_service,
                    "available": self.available(model),
                }
                for model in self.models.values()
            ],
            "limit": self.limits.per_visitor,
            "remaining": remaining,
            "retry_at": None if remaining else self._retry_at(used),
        }

    def ask(
        self, visitor: str, patient_id: str, kind: str, question: str | None, model_id: str | None = None,
        network: str | None = None,
    ) -> str:
        workflow = WORKFLOWS[kind]
        model = self.models.get(model_id or next(iter(self.models)))
        if model is None:
            raise ChatRefused(422, "unknown_model", "That model isn’t offered here.")
        if patient_id not in self.patients:
            raise ChatRefused(404, "not_found", "no such patient")
        text = question or workflow.request
        found = personal_detail(text)
        if found:
            raise ChatRefused(
                422, "personal_details", f"This looks like it has {found}. Remove it to send your question."
            )
        if not self.available(model):
            raise ChatRefused(
                503, "model_unavailable", f"{model.name} can’t be reached right now. Your question wasn’t sent."
            )
        self._delete_expired_text()
        with self._lock:
            used = self._recent(visitor)
            if len(used) >= self.limits.per_visitor:
                raise ChatRefused(
                    429,
                    "limit_reached",
                    f"You’ve asked {len(used)} questions this hour.",
                    retry_at=self._retry_at(used),
                )
            waiting = self._db.execute(
                "SELECT count(*) FROM turns WHERE state = 'QUEUED' AND model = ?", (model.id,)
            ).fetchone()[0]
            if len(self._recent()) >= self.limits.per_hour or waiting >= self.limits.max_waiting:
                raise ChatRefused(503, "busy", "Too many people are asking right now. Try again soon.")
            since = self._now() - WINDOW
            self._networks = {
                key: kept for key, times in self._networks.items() if (kept := [at for at in times if at > since])
            }
            asked = self._networks.get(network, []) if network else []
            if len(asked) >= self.limits.per_network:
                raise ChatRefused(
                    429,
                    "limit_reached",
                    f"Your network has asked {len(asked)} questions this hour.",
                    retry_at=asked[len(asked) - self.limits.per_network] + WINDOW,
                )
            turn_id = self._insert(visitor, patient_id, kind, model, expires=True)
            if network:
                self._networks[network] = [*asked, self._now()]
            self._waiting_text[turn_id] = text
        self._workers[model.id].submit(self._run, turn_id)
        return turn_id

    def cancel(self, visitor: str | None, turn_id: str) -> None:
        with self._lock:
            row = self._row(visitor, turn_id, samples=False)
            if row["state"] != "QUEUED":
                raise ChatRefused(409, "already_started", "The model is already working on this.")
            self._db.execute("UPDATE turns SET state = 'CANCELLED' WHERE id = ?", (turn_id,))
            self._waiting_text.pop(turn_id, None)

    def create_samples(self) -> list[str]:
        """Record the samples every visitor can open. Replaces the earlier ones in the list."""
        created = []
        model = next(iter(self.models.values()))
        for patient_id, kind, altered in (
            ("elena-marsh", "vitals", False),
            ("ruth-okafor", "summary", True),
        ):
            with self._lock:
                turn_id = self._insert(
                    "pending-sample", patient_id, kind, model, expires=False, altered=altered
                )
                self._waiting_text[turn_id] = WORKFLOWS[kind].request
            self._run(turn_id)
            if self.state_of(turn_id) != "DONE":
                raise RuntimeError(f"sample {kind} ended {self.state_of(turn_id)}; run it again")
            created.append(turn_id)
        with self._lock:
            self._db.execute("UPDATE turns SET visitor = 'old-sample' WHERE visitor = ?", (_SAMPLE,))
            self._db.executemany(
                "UPDATE turns SET visitor = ? WHERE id = ?", [(_SAMPLE, turn_id) for turn_id in created]
            )
        return created

    def _insert(
        self, visitor: str, patient_id: str, kind: str, model: ChatModel, *, expires: bool, altered: bool = False
    ) -> str:
        turn_id = str(uuid4())
        now = self._now()
        self._db.execute(
            "INSERT INTO turns(id, visitor, patient_id, kind, state, created_at, expires_at, altered, model) "
            "VALUES (?, ?, ?, ?, 'QUEUED', ?, ?, ?, ?)",
            (
                turn_id,
                visitor,
                patient_id,
                kind,
                now.isoformat(),
                (now + RETENTION).isoformat() if expires else None,
                int(altered),
                model.id,
            ),
        )
        return turn_id

    def _run(self, turn_id: str) -> None:
        with self._lock:
            row = self._db.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
            text = self._waiting_text.get(turn_id)
            if row["state"] != "QUEUED" or text is None:
                return
            self._db.execute("UPDATE turns SET state = 'RUNNING' WHERE id = ?", (turn_id,))
        state = "FAILED"
        try:
            workflow = WORKFLOWS[row["kind"]]
            result = self.models[row["model"]].pipeline.run_transaction(
                purpose=workflow.purpose,
                prompt_version=workflow.prompt_version,
                selection=self.patients.select(row["patient_id"], workflow.scope),
                question=text,
                human_review=False,
                transaction_id=turn_id,
            )
            state = {
                TransactionStatus.COMPLETED: "DONE",
                TransactionStatus.BLOCKED: "BLOCKED",
            }.get(result.transaction.status, "FAILED")
            self._log(row["visitor"], turn_id, "run")
        finally:
            with self._lock:
                self._db.execute("UPDATE turns SET state = ? WHERE id = ?", (state, turn_id))
                self._waiting_text.pop(turn_id, None)

    def _recent(self, visitor: str | None = None) -> list[datetime]:
        since = (self._now() - WINDOW).isoformat()
        with self._lock:
            rows = self._db.execute(
                "SELECT created_at FROM turns WHERE created_at > ? AND (? IS NULL OR visitor = ?) "
                "ORDER BY created_at",
                (since, visitor, visitor),
            ).fetchall()
        return [datetime.fromisoformat(row["created_at"]) for row in rows]

    def _retry_at(self, used: list[datetime]) -> datetime:
        return used[len(used) - self.limits.per_visitor] + WINDOW

    # Reading

    def state_of(self, turn_id: str) -> str:
        with self._lock:
            return str(self._db.execute("SELECT state FROM turns WHERE id = ?", (turn_id,)).fetchone()[0])

    def turn(self, visitor: str | None, turn_id: str) -> dict[str, object]:
        self._delete_expired_text()
        row = self._row(visitor, turn_id)
        body = self._summary(row)
        if row["state"] == "QUEUED":
            with self._lock:
                body["position"] = self._db.execute(
                    "SELECT count(*) FROM turns WHERE state = 'QUEUED' AND model = ? AND rowid <= "
                    "(SELECT rowid FROM turns WHERE id = ?)",
                    (row["model"], turn_id),
                ).fetchone()[0]
        body["output"] = body["note"] = None
        if row["state"] in {"DONE", "BLOCKED"}:
            result = self.pipeline.load_result(turn_id)
            body["step_count"] = len(result.events)
            body["warnings"] = [
                event.payload_metadata["rule_id"]
                for event in result.events
                if event.event_type == EventType.GUARDRAIL_COMPLETED
                and event.payload_metadata.get("result") == GuardrailStatus.WARN.value
            ]
            if row["state"] == "DONE" and not row["text_deleted"]:
                body["output"] = _visible(result.output)
                body["note"] = _filled_note(
                    self.pipeline.load_question_context(turn_id), result.output, row["kind"]
                )
                self._log(visitor, turn_id, "output")
        return body

    def turns(self, visitor: str | None) -> dict[str, object]:
        self._delete_expired_text()
        with self._lock:
            own, samples = (
                self._db.execute(
                    "SELECT * FROM turns WHERE visitor = ? AND state != 'CANCELLED' "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (key, LIST_LIMIT),
                ).fetchall()
                for key in (visitor or "", _SAMPLE)
            )
        return {
            "turns": [self._listed(row) for row in own],
            "samples": [self._listed(row) for row in samples],
        }

    def audit(self, visitor: str | None, turn_id: str) -> dict[str, object]:
        self._delete_expired_text()
        row = self._row(visitor, turn_id)
        result, verification = self._checked(row)
        self._log(visitor, turn_id, "access")
        context = None if row["text_deleted"] else self.pipeline.load_question_context(turn_id)
        sources = [{"id": item["id"], "label": item["text"]} for item in context_records(context)]
        statuses = per_event_hash_statuses(result.events)
        withheld = result.transaction.status == TransactionStatus.BLOCKED
        shown = None if withheld or row["text_deleted"] else _visible(result.output)
        if shown is not None:
            self._log(visitor, turn_id, "output")
        return {
            **self._summary(row),
            "status": result.transaction.status.value,
            "human_review": HUMAN_REVIEW_NOT_REQUIRED,
            "question": context["question"] if context else None,
            "sources": sources,
            "facts": (context or {}).get("facts") or [],
            "note": _filled_note(context, result.output, row["kind"]) if shown else None,
            "output": shown,
            "withheld": withheld,
            "steps": [
                {
                    "sequence": event.sequence_number,
                    "event_type": event.event_type.value,
                    "occurred_at": event.occurred_at.isoformat(),
                    "digest": event.payload_digest,
                    "intact": statuses.get(event.event_id) == VerificationStatus.VERIFIED.value,
                    "details": {
                        key: event.payload_metadata[key]
                        for key in _PUBLIC_METADATA
                        if event.payload_metadata.get(key) is not None
                    },
                }
                for event in result.events
            ],
            "verification": verification.model_dump(mode="json"),
        }

    def record(self, visitor: str | None, turn_id: str) -> dict[str, object]:
        """Everything needed to check the chain and signature elsewhere. Holds no chat text."""
        row = self._row(visitor, turn_id)
        result, verification = self._checked(row)
        self._log(visitor, turn_id, "export")
        return {
            "record_id": turn_id,
            "altered_sample": bool(row["altered"]),
            "public_key_hex": self.pipeline.services.public_key.hex(),
            "verification": verification.model_dump(mode="json"),
            "events": [event.model_dump(mode="json") for event in result.events],
        }

    def _row(self, visitor: str | None, turn_id: str, *, samples: bool = True) -> sqlite3.Row:
        with self._lock:
            row = self._db.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        allowed = {visitor, _SAMPLE} if samples else {visitor}
        if row is None or row["visitor"] not in allowed:
            raise _not_found()
        return row

    def _summary(self, row: sqlite3.Row) -> dict[str, object]:
        model = self.models.get(row["model"])
        return {
            "id": row["id"],
            "model": model.name if model else None,
            "patient_id": row["patient_id"],
            "kind": row["kind"],
            "title": self._title(row),
            "state": row["state"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "text_deleted": bool(row["text_deleted"]),
            "sample": row["visitor"] == _SAMPLE,
            "altered": bool(row["altered"]),
        }

    def _title(self, row: sqlite3.Row) -> str | None:
        if row["kind"] != "question":
            return _RETIRED_TITLES.get(row["kind"]) or WORKFLOWS[row["kind"]].title
        if row["text_deleted"]:
            return None
        waiting = self._waiting_text.get(row["id"])
        if waiting is not None:
            return waiting
        asked = self.pipeline.load_question(row["id"])
        return asked[0] if asked else None

    def _listed(self, row: sqlite3.Row) -> dict[str, object]:
        body = self._summary(row)
        try:
            result, verification = self._checked(row)
        except ChatRefused:
            return {**body, "verification_status": VerificationStatus.NOT_RUN.value, "checks": None}
        results = [
            str(event.payload_metadata.get("result"))
            for event in result.events
            if event.event_type == EventType.GUARDRAIL_COMPLETED
        ]
        return {
            **body,
            "verification_status": verification.status.value,
            "checks": {
                "total": len(results),
                "passed": results.count(GuardrailStatus.PASS.value),
                "warnings": results.count(GuardrailStatus.WARN.value),
            },
        }

    def _checked(self, row: sqlite3.Row) -> tuple[TransactionResult, VerificationReport]:
        try:
            result = self.pipeline.load_result(row["id"])
        except KeyError as exc:
            raise ChatRefused(404, "not_recorded", "nothing was recorded for this yet") from exc
        if not row["altered"] and not row["text_deleted"]:
            return result, result.verification
        if row["altered"]:
            result.events = _altered_copy(result.events)
        services = self.pipeline.services
        verification = verify_transaction(
            result.events,
            result.batch,
            services.public_key,
            expected_key_id=services.key_id,
            transaction_id=row["id"],
            # Deleted on schedule, so there is nothing to compare: that check reads NOT_RUN.
            content_store=None if row["text_deleted"] else services.content,
        )
        return result, verification

    def _log(self, visitor: str | None, turn_id: str, action: str) -> None:
        self.pipeline.record_access(
            turn_id,
            actor=f"visitor:{(visitor or 'none')[:12]}",
            role="chat-visitor",
            action=action,
            endpoint="chat",
        )

    # Forgetting

    def _delete_expired_text(self) -> None:
        with self._lock:
            expired = [
                row["id"]
                for row in self._db.execute(
                    "SELECT id FROM turns WHERE text_deleted = 0 AND expires_at <= ? "
                    "AND state NOT IN ('QUEUED', 'RUNNING')",
                    (self._now().isoformat(),),
                )
            ]
            if not expired:
                return
            gone = {row["id"] for row in self._db.execute("SELECT id FROM turns WHERE text_deleted = 1")}
            gone.update(expired)
            services = self.pipeline.services
            for turn_id in expired:
                events = services.audit.list_events(turn_id) + services.audit.list_access_events(turn_id)
                refs = {event.payload_ref for event in events if event.event_type in _TEXT_EVENTS}
                for ref in refs - {None}:
                    # Same question, same patient, same bytes: keep them while another record needs them.
                    if services.audit.transactions_using(ref) <= gone:
                        services.content.delete(ref)
                self._db.execute("UPDATE turns SET text_deleted = 1 WHERE id = ?", (turn_id,))


def _visible(output: StructuredRationale | None) -> dict[str, object] | None:
    if output is None:
        return None
    return output.model_dump(mode="json", include={"summary", "findings", "uncertainty", "missing_data"})


def _filled_note(
    context: dict[str, object] | None, output: StructuredRationale | None, kind: str
) -> list[dict[str, object]] | None:
    """The model's opening followed by the sections code filled from the chart before the model ran."""
    sections = (context or {}).get("note")
    if not sections or output is None or not output.findings:
        return None
    opening = output.findings[0]
    title = WORKFLOWS[kind].opening
    written = {
        "title": title,
        "text": re.sub(rf"^{title}:\s*", "", opening.text, flags=re.IGNORECASE),
        "evidence_refs": opening.evidence_refs,
    }
    return [{**written, "source": "model"}, *({**section, "source": "chart"} for section in sections)]


def _altered_copy(events: list[AuditEventRecord]) -> list[AuditEventRecord]:
    """Change one recorded number after sealing, in memory only, to show what verification does."""
    return [
        event.model_copy(
            update={
                "payload_metadata": {
                    **event.payload_metadata,
                    "finding_count": int(event.payload_metadata.get("finding_count", 0)) + 1,
                }
            }
        )
        if event.event_type == EventType.STRUCTURED_OUTPUT_VALIDATED
        else event
        for event in events
    ]
