import json
import sqlite3
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from curie_audit_plane.models.enums import TransactionStatus
from curie_audit_plane.models.event import AuditEventRecord


class AuditStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._unit_depth = 0
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._finalizer = weakref.finalize(self, sqlite3.Connection.close, self._conn)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                transaction_id TEXT PRIMARY KEY,
                purpose TEXT NOT NULL,
                subject_ref TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                ended_at TEXT
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                transaction_id TEXT NOT NULL,
                sequence_number INTEGER NOT NULL,
                event_json TEXT NOT NULL,
                UNIQUE (transaction_id, sequence_number)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS access_events (
                event_id TEXT PRIMARY KEY,
                transaction_id TEXT NOT NULL,
                sequence_number INTEGER NOT NULL,
                event_json TEXT NOT NULL,
                UNIQUE (transaction_id, sequence_number)
            )
            """
        )
        self._conn.commit()

    def locked(self) -> threading.RLock:
        return self._lock

    @contextmanager
    def unit_of_work(self) -> Iterator[None]:
        """Commit every write in the block together, or none of them.

        The write lock is taken before the first read, so what the block reads
        cannot change under it, including from another process.
        """
        with self._lock:
            if self._unit_depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
            self._unit_depth += 1
            try:
                yield
                if self._unit_depth == 1:
                    self._conn.commit()
            except BaseException:
                if self._unit_depth == 1:
                    self._conn.rollback()
                raise
            finally:
                self._unit_depth -= 1

    def close(self) -> None:
        with self._lock:
            if self._finalizer.alive:
                self._finalizer()

    def __enter__(self) -> "AuditStore":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def create_transaction(self, transaction_id: str, purpose: str, subject_ref: str) -> None:
        with self.unit_of_work():
            self._conn.execute(
                "INSERT INTO transactions(transaction_id, purpose, subject_ref, status, created_at) VALUES (?,?,?,?,?)",
                (
                    transaction_id,
                    purpose,
                    subject_ref,
                    TransactionStatus.STARTED.value,
                    datetime.now(UTC).isoformat(),
                ),
            )

    def set_status(
        self,
        transaction_id: str,
        status: TransactionStatus,
        ended_at: datetime | None = None,
    ) -> None:
        with self.unit_of_work():
            self._conn.execute(
                "UPDATE transactions SET status = ?, ended_at = COALESCE(?, ended_at) WHERE transaction_id = ?",
                (status.value, ended_at.isoformat() if ended_at else None, transaction_id),
            )

    def append_event(self, event: AuditEventRecord) -> None:
        payload = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
        with self.unit_of_work():
            existing = self.list_events(event.transaction_id)
            if existing and existing[-1].event_type.value == "integrity.proof_committed":
                raise ValueError("cannot append to a sealed transaction")
            self._conn.execute(
                "INSERT INTO events(event_id, transaction_id, sequence_number, event_json) VALUES (?,?,?,?)",
                (event.event_id, event.transaction_id, event.sequence_number, payload),
            )

    def append_access_event(self, event: AuditEventRecord) -> None:
        payload = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
        with self.unit_of_work():
            self._conn.execute(
                "INSERT INTO access_events(event_id, transaction_id, sequence_number, event_json) VALUES (?,?,?,?)",
                (event.event_id, event.transaction_id, event.sequence_number, payload),
            )

    def list_events(self, transaction_id: str) -> list[AuditEventRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_json FROM events WHERE transaction_id = ? ORDER BY sequence_number ASC",
                (transaction_id,),
            ).fetchall()
        return [AuditEventRecord.model_validate_json(row[0]) for row in rows]

    def list_access_events(self, transaction_id: str) -> list[AuditEventRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_json FROM access_events WHERE transaction_id = ? ORDER BY sequence_number ASC",
                (transaction_id,),
            ).fetchall()
        return [AuditEventRecord.model_validate_json(row[0]) for row in rows]

    def streams(self) -> dict[tuple[str, str], list[str]]:
        """Every record and access log as stored, unparsed, so damaged rows can still be reported."""
        found: dict[tuple[str, str], list[str]] = {}
        with self._lock:
            for stream, table in (("record", "events"), ("access", "access_events")):
                for transaction_id, event_json in self._conn.execute(
                    f"SELECT transaction_id, event_json FROM {table} ORDER BY transaction_id, sequence_number"
                ):
                    found.setdefault((stream, transaction_id), []).append(event_json)
        return found

    def last_access_event(self, transaction_id: str) -> AuditEventRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT event_json FROM access_events WHERE transaction_id = ? "
                "ORDER BY sequence_number DESC LIMIT 1",
                (transaction_id,),
            ).fetchone()
        return AuditEventRecord.model_validate_json(row[0]) if row else None

    def transactions_using(self, content_ref: str) -> set[str]:
        """Transactions whose events mention a protected-content reference."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT transaction_id FROM events WHERE instr(event_json, ?) > 0 "
                "UNION SELECT transaction_id FROM access_events WHERE instr(event_json, ?) > 0",
                (content_ref, content_ref),
            ).fetchall()
        return {row[0] for row in rows}

    def get_transaction(self, transaction_id: str) -> dict[str, str | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT transaction_id, purpose, subject_ref, status, created_at, ended_at FROM transactions WHERE transaction_id = ?",
                (transaction_id,),
            ).fetchone()
        if row is None:
            raise KeyError(transaction_id)
        return {
            "transaction_id": row[0],
            "purpose": row[1],
            "subject_ref": row[2],
            "status": row[3],
            "created_at": row[4],
            "ended_at": row[5],
        }

    def list_transactions(self) -> list[dict[str, str | None]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT transaction_id, purpose, subject_ref, status, created_at, ended_at FROM transactions ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                "transaction_id": row[0],
                "purpose": row[1],
                "subject_ref": row[2],
                "status": row[3],
                "created_at": row[4],
                "ended_at": row[5],
            }
            for row in rows
        ]
