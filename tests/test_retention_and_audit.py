"""Tests for 7-year soft-delete retention policy, restore path, and tamper-evident audit log."""

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from pricing_engine import (
    AuditIntegrityError,
    Cart,
    CartItem,
    PricingEngine,
    RecordAlreadyDeletedError,
    RecordNotDeletedError,
    RecordNotFoundError,
    RetentionStore,
    StudentProfile,
    calculate_retention_until,
    load_config,
)

YAML_CONFIG = Path(__file__).resolve().parents[1] / "config" / "pricing_rules.yaml"


def test_retention_horizon_is_seven_years_including_leap_day():
    normal = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
    assert calculate_retention_until(normal) == datetime(2033, 12, 30, 10, 0, tzinfo=timezone.utc)

    leap = datetime(2024, 2, 29, 8, 30, tzinfo=timezone.utc)
    assert calculate_retention_until(leap) == datetime(2031, 2, 28, 8, 30, tzinfo=timezone.utc)


def test_soft_delete_hides_from_active_and_preserves_in_audit_view():
    store = RetentionStore(":memory:")
    rec = store.upsert_record("coupon", "coupon_welcome10", {"code": "WELCOME10"}, actor="admin")
    assert rec.is_deleted is False
    assert (rec.retention_until.year - rec.created_at.year) == 7

    deleted = store.soft_delete(
        "coupon", "coupon_welcome10", actor="ops_lead", reason="campaign paused"
    )
    assert deleted.is_deleted is True
    assert deleted.deleted_by == "ops_lead"
    assert deleted.delete_reason == "campaign paused"

    with pytest.raises(RecordNotFoundError):
        store.get_record("coupon", "coupon_welcome10", include_deleted=False)

    audit_rec = store.get_record("coupon", "coupon_welcome10", include_deleted=True)
    assert audit_rec.payload == {"code": "WELCOME10"}
    assert store.list_records("coupon", include_deleted=False) == []
    assert len(store.list_deleted("coupon")) == 1


def test_restore_path_brings_soft_deleted_record_back():
    store = RetentionStore(":memory:")
    store.upsert_record("discount_rule", "r1", {"name": "Early Bird"}, actor="admin")
    store.soft_delete("discount_rule", "r1", actor="admin", reason="mistake")
    restored = store.restore("discount_rule", "r1", actor="vp_growth", reason="re-enable promo")
    assert restored.is_deleted is False
    assert restored.restored_by == "vp_growth"
    assert restored.restore_reason == "re-enable promo"
    assert store.get_record("discount_rule", "r1", include_deleted=False).payload == {
        "name": "Early Bird"
    }
    assert store.list_deleted("discount_rule") == []


def test_soft_deleted_coupon_blocked_at_checkout_then_works_after_restore():
    cfg = load_config(YAML_CONFIG)
    store = RetentionStore(":memory:")
    store.sync_config(cfg)
    engine = PricingEngine(cfg, retention_store=store)

    cart = Cart(
        items=(CartItem("C1", "GATE Course", "GATE", "test_series", "test_series", Decimal("5000.00")),),
        student=StudentProfile("S1", is_first_time_buyer=True),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("WELCOME10",),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )

    q_active = engine.quote(cart)
    assert any(a.coupon_code == "WELCOME10" for a in q_active.applied_adjustments)

    store.soft_delete("coupon", "coupon_welcome10", actor="ops", reason="budget exhausted")
    q_deleted = engine.quote(cart)
    assert not any(a.coupon_code == "WELCOME10" for a in q_deleted.applied_adjustments)
    assert any(
        r.coupon_code == "WELCOME10" and r.reason_code == "SOFT_DELETED"
        for r in q_deleted.rejected_rules
    )

    store.restore("coupon", "coupon_welcome10", actor="ops", reason="budget replenished")
    q_restored = engine.quote(cart)
    assert any(a.coupon_code == "WELCOME10" for a in q_restored.applied_adjustments)


def test_double_soft_delete_and_restore_active_raise_errors():
    store = RetentionStore(":memory:")
    store.upsert_record("coupon", "c1", {"code": "X"}, actor="admin")

    with pytest.raises(RecordNotDeletedError):
        store.restore("coupon", "c1", actor="admin", reason="not deleted")

    store.soft_delete("coupon", "c1", actor="admin", reason="sunset")
    with pytest.raises(RecordAlreadyDeletedError):
        store.soft_delete("coupon", "c1", actor="admin", reason="again")


def test_sqlite_triggers_block_hard_deletes_and_audit_updates():
    store = RetentionStore(":memory:")
    store.upsert_record("quote", "QT-1", {"total": "100.00"}, actor="engine")

    with pytest.raises(sqlite3.IntegrityError, match="Hard deletes are forbidden"):
        store._conn.execute("DELETE FROM retention_records WHERE entity_id = 'QT-1'")

    with pytest.raises(sqlite3.IntegrityError, match="Audit events are immutable"):
        store._conn.execute("DELETE FROM audit_events")

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._conn.execute("UPDATE audit_events SET actor = 'mallory'")


def test_find_past_retention_reports_only_without_deleting():
    store = RetentionStore(":memory:")
    created = datetime(2020, 1, 1, tzinfo=timezone.utc)
    store.upsert_record("quote", "QT-OLD", {"total": "500.00"}, actor="engine", timestamp=created)

    before_cutoff = store.find_past_retention(as_of=datetime(2026, 12, 31, tzinfo=timezone.utc))
    assert before_cutoff == []

    after_cutoff = store.find_past_retention(as_of=datetime(2027, 1, 2, tzinfo=timezone.utc))
    assert [r.entity_id for r in after_cutoff] == ["QT-OLD"]
    # Record is still retained — never auto-purged.
    assert store.get_record("quote", "QT-OLD", include_deleted=True).entity_id == "QT-OLD"


def test_audit_hash_chain_verifies_and_detects_tampering():
    store = RetentionStore(":memory:")
    store.upsert_record("coupon", "c1", {"code": "A"}, actor="admin")
    store.soft_delete("coupon", "c1", actor="ops", reason="pause")
    store.restore("coupon", "c1", actor="ops", reason="resume")
    assert store.verify_audit_chain() is True

    # Simulate an out-of-band DB corruption bypassing triggers by dropping trigger in test.
    store._conn.execute("DROP TRIGGER prevent_update_audit")
    store._conn.execute("UPDATE audit_events SET actor = 'tampered' WHERE event_id = 2")
    with pytest.raises(AuditIntegrityError, match="Tampered audit event"):
        store.verify_audit_chain()
