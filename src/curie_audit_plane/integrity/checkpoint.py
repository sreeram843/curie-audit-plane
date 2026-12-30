"""One fingerprint over every record, timestamped by an outside service.

A record's own seal cannot show that the key holder rewrote or deleted it. A checkpoint can, as long as the
service, or a copy kept elsewhere, is out of the key holder's reach. See docs/design/outside-timestamp.md.
"""

from __future__ import annotations

import os
from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, Protocol

from pydantic import AwareDatetime, Base64Bytes, BaseModel, ConfigDict, Field, ValidationError

from curie_audit_plane.integrity.canonical import canonicalize
from curie_audit_plane.integrity.hashing import GENESIS_HASH, hash_event, sha256_hex
from curie_audit_plane.integrity.merkle import merkle_root
from curie_audit_plane.models.enums import VerificationStatus
from curie_audit_plane.models.event import AuditEventRecord
from curie_audit_plane.store.audit import AuditStore

_SHA256 = r"^[0-9a-f]{64}$"
_NAMES = {"record": "record", "access": "access log"}


class CheckpointError(Exception):
    pass


class TimestampError(Exception):
    """The service could not be used, or a receipt does not hold."""


class Stamper(Protocol):
    def stamp(self, digest: str) -> bytes: ...

    def check(self, digest: str, receipt: bytes) -> datetime: ...


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Entry(_Strict):
    """One record or access log as it stood: how many events, and the hash of the last."""

    stream: Literal["record", "access"]
    id: str = Field(min_length=1, max_length=200)
    events: int = Field(ge=1)
    head: str = Field(pattern=_SHA256)


class Statement(_Strict):
    """What gets stamped, as a digest."""

    version: Literal[1] = 1
    number: int = Field(ge=1)
    created_at: AwareDatetime
    previous: str = Field(pattern=_SHA256)
    entry_count: int = Field(ge=1)
    root: str = Field(pattern=_SHA256)


class Checkpoint(_Strict):
    statement: Statement
    entries: list[Entry]
    receipt: Base64Bytes

    def digest(self) -> str:
        return _digest(self.statement)


@dataclass
class CheckpointReport:
    status: VerificationStatus
    problems: list[str] = field(default_factory=list)
    stamped: list[tuple[int, datetime]] = field(default_factory=list)
    # Records and access logs that are new or have grown since the last checkpoint.
    uncovered: int = 0


def _digest(statement: Statement) -> str:
    return sha256_hex(canonicalize(statement.model_dump(mode="json")))


def entries_root(entries: list[Entry]) -> str:
    return merkle_root([sha256_hex(canonicalize(entry.model_dump(mode="json"))) for entry in entries])


def _sound_hashes(stream_id: str, rows: list[str]) -> list[str]:
    """Recomputed event hashes, up to the first event that does not hold together."""
    hashes: list[str] = []
    previous = GENESIS_HASH
    for index, row in enumerate(rows):
        try:
            event = AuditEventRecord.model_validate_json(row)
        except ValidationError:
            break
        digest = hash_event(event.model_dump(mode="json"))
        if (
            event.transaction_id != stream_id
            or event.sequence_number != index
            or event.previous_event_hash != previous
            or event.event_hash != digest
        ):
            break
        hashes.append(digest)
        previous = digest
    return hashes


class Checkpoints:
    def __init__(
        self,
        folder: Path,
        store: AuditStore,
        service: Stamper,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.folder = Path(folder)
        self.store = store
        self.service = service
        self._now = clock

    def create(self) -> Checkpoint | None:
        """Stamp and save a checkpoint. None when nothing has changed since the last one."""
        found = self.verify().problems
        if found:
            raise CheckpointError("Not stamped. " + "; ".join(found))
        entries = []
        for (stream, stream_id), rows in sorted(self.store.streams().items()):
            hashes = _sound_hashes(stream_id, rows)
            if len(hashes) != len(rows):
                raise CheckpointError(f"Not stamped. {_NAMES[stream]} {stream_id} is already damaged")
            entries.append(Entry(stream=stream, id=stream_id, events=len(rows), head=hashes[-1]))
        saved = _files(self.folder)
        last = _read(saved[max(saved)], max(saved)) if saved else None
        if not entries or (last and last.entries == entries):
            return None
        statement = Statement(
            number=last.statement.number + 1 if last else 1,
            created_at=self._now(),
            previous=last.digest() if last else GENESIS_HASH,
            entry_count=len(entries),
            root=entries_root(entries),
        )
        receipt = self.service.stamp(_digest(statement))
        made = Checkpoint.model_validate(
            {"statement": statement.model_dump(), "entries": [e.model_dump() for e in entries], "receipt": b64encode(receipt)}
        )
        self._save(made)
        return made

    def verify(self, copies: Path | None = None) -> CheckpointReport:
        """Compare today's records with every checkpoint. Copies kept elsewhere win over the files here."""
        files = _files(self.folder)
        problems: list[str] = []
        if copies is not None:
            kept = _files(copies)
            if not kept:
                raise CheckpointError(f"There are no checkpoints in {copies}.")
            for number, path in kept.items():
                if number not in files or files[number].read_bytes() != path.read_bytes():
                    problems.append(f"checkpoint {number} is not the same here as in the copies")
            files = files | kept
        streams = self.store.streams()
        sound = {key: _sound_hashes(key[1], rows) for key, rows in streams.items()}
        stamped: list[tuple[int, datetime]] = []
        covered: dict[tuple[str, str], int] = {}
        reported: set[tuple[str, str]] = set()
        earlier: Checkpoint | None = None
        for number in range(1, max(files, default=0) + 1):
            if number not in files:
                problems.append(f"checkpoint {number} is missing")
                earlier = None
                continue
            made = _read(files[number], number)
            if made is None:
                problems.append(f"checkpoint {number} cannot be read")
                earlier = None
                continue
            before, earlier = earlier, made
            if made.statement.entry_count != len(made.entries) or (
                not made.entries or entries_root(made.entries) != made.statement.root
            ):
                problems.append(f"checkpoint {number} does not match its own list of records")
                continue
            try:
                at = self.service.check(made.digest(), made.receipt)
            except TimestampError:
                problems.append(f"checkpoint {number} has a timestamp that does not match it")
                continue
            if stamped and at < stamped[-1][1]:
                problems.append(f"checkpoint {number} was stamped before the one it follows")
            stamped.append((number, at))
            if number == 1 and made.statement.previous != GENESIS_HASH or (
                before and made.statement.previous != before.digest()
            ):
                problems.append(f"checkpoint {number} does not follow checkpoint {number - 1}")
            for entry in made.entries:
                key = (entry.stream, entry.id)
                covered[key] = max(covered.get(key, 0), entry.events)
                if key in reported:
                    continue
                name = f"{_NAMES[entry.stream]} {entry.id}"
                if key not in streams:
                    problems.append(f"{name} is missing, but checkpoint {number} covers it")
                elif len(streams[key]) < entry.events:
                    problems.append(f"{name} was cut short after checkpoint {number}")
                elif len(sound[key]) < entry.events or sound[key][entry.events - 1] != entry.head:
                    problems.append(f"{name} was changed after checkpoint {number}")
                else:
                    continue
                reported.add(key)
        if problems:
            status = VerificationStatus.TAMPERED
        else:
            status = VerificationStatus.VERIFIED if stamped else VerificationStatus.NOT_RUN
        return CheckpointReport(
            status=status,
            problems=problems,
            stamped=stamped,
            uncovered=sum(len(rows) > covered.get(key, 0) for key, rows in streams.items()),
        )

    def _save(self, made: Checkpoint) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.folder, suffix=".tmp") as draft:
            draft.write(made.model_dump_json(indent=1).encode() + b"\n")
            draft.flush()
            os.fsync(draft.fileno())
            try:
                # A link fails if the name is taken, so two runs at once cannot overwrite each other.
                os.link(draft.name, self.folder / f"{made.statement.number:06d}.json")
            except FileExistsError as exc:
                raise CheckpointError("Another checkpoint was saved at the same moment. Run it again.") from exc


def _files(folder: Path) -> dict[int, Path]:
    return {int(path.stem): path for path in Path(folder).glob("*.json") if path.stem.isdecimal()}


def _read(path: Path, number: int) -> Checkpoint | None:
    try:
        made = Checkpoint.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None
    return made if made.statement.number == number else None
