"""7-year soft-delete retention store with restore path and tamper-evident audit log.

Special constraint:
    Data MUST be retained for 7 years — soft deletes only, with a restore path.

Safeguards enforced:
1. No hard-delete method exists on RetentionStore.
2. SQLite BEFORE DELETE triggers block even accidental raw SQL DELETE statements.
3. Every mutation (CREATE, UPDATE, SOFT_DELETE, RESTORE, QUOTE_ISSUED) writes an
   append-only SHA-256 hash-chained AuditEvent.
4. retention_until defaults to created_at + 7 calendar years (Feb 29 -> Feb 28 safe).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .exceptions import (
    AuditIntegrityError,
    RecordAlreadyDeletedError,
    RecordNotDeletedError,
    RecordNotFoundError,
)
from .models import AuditEvent, PriceQuote, PricingConfig, RetentionRecord

RETENTION_YEARS = 7
_GENESIS_HASH = "0" * 64


def calculate_retention_until(created_at: datetime, years: int = RETENTION_YEARS) -> datetime:
    """Return created_at + `years` calendar years, handling Feb 29 leap days safely."""
    utc_dt = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    utc_dt = utc_dt.astimezone(timezone.utc)
    target_year = utc_dt.year + years
    try:
        return utc_dt.replace(year=target_year)
    except ValueError:
        # Leap day Feb 29 -> Feb 28 on non-leap target year.
        return utc_dt.replace(year=target_year, month=2, day=28)


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _compute_event_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    material = f"{prev_hash}|{_canonical_json(payload)}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _parse_iso(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


class RetentionStore:
    """SQLite-backed retention store enforcing soft deletes, restores, and 7-year retention."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> RetentionStore:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS retention_records (
                    entity_type     TEXT NOT NULL,
                    entity_id       TEXT NOT NULL,
                    payload_json    TEXT NOT NULL,
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    retention_until TEXT NOT NULL,
                    is_deleted      INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
                    deleted_at      TEXT,
                    deleted_by      TEXT,
                    delete_reason   TEXT,
                    restored_at     TEXT,
                    restored_by     TEXT,
                    restore_reason  TEXT,
                    PRIMARY KEY (entity_type, entity_id)
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_type     TEXT NOT NULL,
                    entity_id       TEXT NOT NULL,
                    action          TEXT NOT NULL,
                    actor           TEXT NOT NULL,
                    reason          TEXT NOT NULL,
                    occurred_at     TEXT NOT NULL,
                    snapshot_before TEXT,
                    snapshot_after  TEXT,
                    prev_hash       TEXT NOT NULL,
                    event_hash      TEXT NOT NULL
                );

                CREATE TRIGGER IF NOT EXISTS prevent_hard_delete_records
                BEFORE DELETE ON retention_records
                BEGIN
                    SELECT RAISE(ABORT, 'Hard deletes are forbidden: 7-year retention policy (use soft_delete)');
                END;

                CREATE TRIGGER IF NOT EXISTS prevent_hard_delete_audit
                BEFORE DELETE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Audit events are immutable and cannot be deleted (7-year retention policy)');
                END;

                CREATE TRIGGER IF NOT EXISTS prevent_update_audit
                BEFORE UPDATE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Audit events are append-only and cannot be modified');
                END;
                """
            )

    def _last_audit_hash(self) -> str:
        row = self._conn.execute(
            "SELECT event_hash FROM audit_events ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        return row["event_hash"] if row else _GENESIS_HASH

    def _append_audit(
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor: str,
        reason: str,
        occurred_at: datetime,
        snapshot_before: dict[str, Any] | None,
        snapshot_after: dict[str, Any] | None,
    ) -> None:
        prev_hash = self._last_audit_hash()
        occurred_iso = occurred_at.isoformat()
        payload = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "actor": actor,
            "reason": reason,
            "occurred_at": occurred_iso,
            "snapshot_before": snapshot_before,
            "snapshot_after": snapshot_after,
        }
        event_hash = _compute_event_hash(prev_hash, payload)
        self._conn.execute(
            """
            INSERT INTO audit_events (
                entity_type, entity_id, action, actor, reason, occurred_at,
                snapshot_before, snapshot_after, prev_hash, event_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entity_type,
                entity_id,
                action,
                actor,
                reason,
                occurred_iso,
                _canonical_json(snapshot_before) if snapshot_before is not None else None,
                _canonical_json(snapshot_after) if snapshot_after is not None else None,
                prev_hash,
                event_hash,
            ),
        )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RetentionRecord:
        return RetentionRecord(
            entity_type=row["entity_type"],
            entity_id=row["entity_id"],
            payload=json.loads(row["payload_json"]),
            created_at=_parse_iso(row["created_at"]),  # type: ignore[arg-type]
            updated_at=_parse_iso(row["updated_at"]),  # type: ignore[arg-type]
            retention_until=_parse_iso(row["retention_until"]),  # type: ignore[arg-type]
            is_deleted=bool(row["is_deleted"]),
            deleted_at=_parse_iso(row["deleted_at"]),
            deleted_by=row["deleted_by"],
            delete_reason=row["delete_reason"],
            restored_at=_parse_iso(row["restored_at"]),
            restored_by=row["restored_by"],
            restore_reason=row["restore_reason"],
        )

    def upsert_record(
        self,
        entity_type: str,
        entity_id: str,
        payload: dict[str, Any],
        *,
        actor: str = "system",
        reason: str = "upsert",
        timestamp: datetime | None = None,
        action: str | None = None,
    ) -> RetentionRecord:
        """Create or update a retained entity while preserving its 7-year retention horizon."""
        now = _now_utc(timestamp)
        now_iso = now.isoformat()
        payload_json = _canonical_json(payload)

        with self._conn:
            existing = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            if existing is None:
                retention_until = calculate_retention_until(now)
                self._conn.execute(
                    """
                    INSERT INTO retention_records (
                        entity_type, entity_id, payload_json, created_at, updated_at,
                        retention_until, is_deleted
                    ) VALUES (?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        entity_type,
                        entity_id,
                        payload_json,
                        now_iso,
                        now_iso,
                        retention_until.isoformat(),
                    ),
                )
                self._append_audit(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    action=action or "CREATE",
                    actor=actor,
                    reason=reason,
                    occurred_at=now,
                    snapshot_before=None,
                    snapshot_after=payload,
                )
            else:
                before = json.loads(existing["payload_json"])
                self._conn.execute(
                    """
                    UPDATE retention_records
                    SET payload_json = ?, updated_at = ?
                    WHERE entity_type = ? AND entity_id = ?
                    """,
                    (payload_json, now_iso, entity_type, entity_id),
                )
                self._append_audit(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    action=action or "UPDATE",
                    actor=actor,
                    reason=reason,
                    occurred_at=now,
                    snapshot_before=before,
                    snapshot_after=payload,
                )

            row = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            return self._row_to_record(row)

    def get_optional(
        self, entity_type: str, entity_id: str, *, include_deleted: bool = True
    ) -> RetentionRecord | None:
        row = self._conn.execute(
            "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        ).fetchone()
        if row is None:
            return None
        record = self._row_to_record(row)
        if record.is_deleted and not include_deleted:
            return None
        return record

    def get_record(
        self, entity_type: str, entity_id: str, *, include_deleted: bool = False
    ) -> RetentionRecord:
        record = self.get_optional(entity_type, entity_id, include_deleted=include_deleted)
        if record is None:
            raise RecordNotFoundError(
                f"{entity_type}:{entity_id} not found (include_deleted={include_deleted})."
            )
        return record

    def soft_delete(
        self,
        entity_type: str,
        entity_id: str,
        *,
        actor: str,
        reason: str,
        timestamp: datetime | None = None,
    ) -> RetentionRecord:
        """Soft-delete a record (data remains intact and auditable for at least 7 years)."""
        if not actor.strip() or not reason.strip():
            raise ValueError("actor and reason are required for soft_delete.")
        now = _now_utc(timestamp)
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            if row is None:
                raise RecordNotFoundError(f"{entity_type}:{entity_id} not found.")
            if bool(row["is_deleted"]):
                raise RecordAlreadyDeletedError(
                    f"{entity_type}:{entity_id} is already soft-deleted."
                )

            payload = json.loads(row["payload_json"])
            self._conn.execute(
                """
                UPDATE retention_records
                SET is_deleted = 1, deleted_at = ?, deleted_by = ?, delete_reason = ?, updated_at = ?
                WHERE entity_type = ? AND entity_id = ?
                """,
                (now.isoformat(), actor, reason, now.isoformat(), entity_type, entity_id),
            )
            self._append_audit(
                entity_type=entity_type,
                entity_id=entity_id,
                action="SOFT_DELETE",
                actor=actor,
                reason=reason,
                occurred_at=now,
                snapshot_before={"is_deleted": False, "payload": payload},
                snapshot_after={"is_deleted": True, "payload": payload},
            )
            updated = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            return self._row_to_record(updated)

    def restore(
        self,
        entity_type: str,
        entity_id: str,
        *,
        actor: str,
        reason: str,
        timestamp: datetime | None = None,
    ) -> RetentionRecord:
        """Restore a soft-deleted record back to active status."""
        if not actor.strip() or not reason.strip():
            raise ValueError("actor and reason are required for restore.")
        now = _now_utc(timestamp)
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            if row is None:
                raise RecordNotFoundError(f"{entity_type}:{entity_id} not found.")
            if not bool(row["is_deleted"]):
                raise RecordNotDeletedError(
                    f"{entity_type}:{entity_id} is active and not soft-deleted."
                )

            payload = json.loads(row["payload_json"])
            self._conn.execute(
                """
                UPDATE retention_records
                SET is_deleted = 0, restored_at = ?, restored_by = ?, restore_reason = ?, updated_at = ?
                WHERE entity_type = ? AND entity_id = ?
                """,
                (now.isoformat(), actor, reason, now.isoformat(), entity_type, entity_id),
            )
            self._append_audit(
                entity_type=entity_type,
                entity_id=entity_id,
                action="RESTORE",
                actor=actor,
                reason=reason,
                occurred_at=now,
                snapshot_before={"is_deleted": True, "payload": payload},
                snapshot_after={"is_deleted": False, "payload": payload},
            )
            updated = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            ).fetchone()
            return self._row_to_record(updated)

    def list_records(
        self, entity_type: str | None = None, *, include_deleted: bool = False
    ) -> list[RetentionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_type is not None:
            clauses.append("entity_type = ?")
            params.append(entity_type)
        if not include_deleted:
            clauses.append("is_deleted = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM retention_records {where} ORDER BY entity_type, entity_id",
            params,
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def list_deleted(self, entity_type: str | None = None) -> list[RetentionRecord]:
        if entity_type is None:
            rows = self._conn.execute(
                "SELECT * FROM retention_records WHERE is_deleted = 1 ORDER BY deleted_at DESC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM retention_records WHERE entity_type = ? AND is_deleted = 1 ORDER BY deleted_at DESC",
                (entity_type,),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def find_past_retention(self, as_of: datetime | None = None) -> list[RetentionRecord]:
        """Return records whose 7-year retention window has elapsed (report only; never deletes)."""
        cutoff = _now_utc(as_of)
        all_records = self.list_records(include_deleted=True)
        return [r for r in all_records if cutoff >= r.retention_until]

    def sync_config(self, config: PricingConfig, *, actor: str = "config_sync") -> None:
        """Persist discount rules and coupons from a PricingConfig into the retention store."""
        for rule in config.discount_rules:
            if self.get_optional("discount_rule", rule.id) is None:
                self.upsert_record(
                    "discount_rule",
                    rule.id,
                    {"id": rule.id, "name": rule.name, "kind": rule.kind.value, "priority": rule.priority},
                    actor=actor,
                    reason="initial config sync",
                )
        for coupon in config.coupon_rules:
            if self.get_optional("coupon", coupon.id) is None:
                self.upsert_record(
                    "coupon",
                    coupon.id,
                    {
                        "id": coupon.id,
                        "code": coupon.code,
                        "name": coupon.name,
                        "kind": coupon.kind.value,
                        "priority": coupon.priority,
                    },
                    actor=actor,
                    reason="initial config sync",
                )

    def record_quote(self, quote: PriceQuote, *, actor: str = "pricing_engine") -> RetentionRecord:
        return self.upsert_record(
            "quote",
            quote.quote_id,
            quote.to_dict(),
            actor=actor,
            reason="quote issued",
            timestamp=quote.quoted_at,
            action="QUOTE_ISSUED",
        )

    def get_audit_trail(
        self, entity_type: str | None = None, entity_id: str | None = None
    ) -> list[AuditEvent]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_type is not None:
            clauses.append("entity_type = ?")
            params.append(entity_type)
        if entity_id is not None:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM audit_events {where} ORDER BY event_id ASC", params
        ).fetchall()
        return [
            AuditEvent(
                event_id=row["event_id"],
                entity_type=row["entity_type"],
                entity_id=row["entity_id"],
                action=row["action"],
                actor=row["actor"],
                reason=row["reason"],
                occurred_at=_parse_iso(row["occurred_at"]),  # type: ignore[arg-type]
                snapshot_before=json.loads(row["snapshot_before"]) if row["snapshot_before"] else None,
                snapshot_after=json.loads(row["snapshot_after"]) if row["snapshot_after"] else None,
                prev_hash=row["prev_hash"],
                event_hash=row["event_hash"],
            )
            for row in rows
        ]

    def verify_audit_chain(self) -> bool:
        """Verify the entire SHA-256 hash chain; raises AuditIntegrityError on tampering."""
        expected_prev = _GENESIS_HASH
        for event in self.get_audit_trail():
            if event.prev_hash != expected_prev:
                raise AuditIntegrityError(
                    f"Broken audit hash chain at event_id={event.event_id}: "
                    f"expected prev_hash={expected_prev}, got {event.prev_hash}."
                )
            payload = {
                "entity_type": event.entity_type,
                "entity_id": event.entity_id,
                "action": event.action,
                "actor": event.actor,
                "reason": event.reason,
                "occurred_at": event.occurred_at.isoformat(),
                "snapshot_before": event.snapshot_before,
                "snapshot_after": event.snapshot_after,
            }
            computed = _compute_event_hash(expected_prev, payload)
            if event.event_hash != computed:
                raise AuditIntegrityError(
                    f"Tampered audit event at event_id={event.event_id}: "
                    f"expected hash={computed}, got {event.event_hash}."
                )
            expected_prev = event.event_hash
        return True
