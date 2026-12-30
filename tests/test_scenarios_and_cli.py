"""End-to-end Indian EdTech checkout scenarios, tiered discounts, and CLI tests."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pricing_engine import (
    Cart,
    CartItem,
    PricingEngine,
    RetentionStore,
    StudentProfile,
    load_config,
)
from pricing_engine.cli import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]
YAML_CONFIG = REPO_ROOT / "config" / "pricing_rules.yaml"


def test_e2e_jee_combo_stacked_discounts_and_mixed_gst():
    cfg = load_config(YAML_CONFIG)
    cart = Cart(
        items=(
            CartItem(
                item_id="JEE-2027-LIVE",
                name="JEE Advanced 2027 Live Batch",
                exam="JEE",
                course_type="full_course",
                category="online_coaching",
                unit_price=Decimal("45000.00"),
            ),
            CartItem(
                item_id="JEE-BOOKS",
                name="JEE Printed Study Modules (12 Vols)",
                exam="JEE",
                course_type="study_material",
                category="printed_books",
                unit_price=Decimal("5000.00"),
            ),
        ),
        student=StudentProfile(student_id="STU-JEE-01", is_first_time_buyer=True),
        billing_state="RJ",
        payment_mode="UPI",
        requested_coupons=("WELCOME10", "BOOKS200"),
        quoted_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    applied_ids = [a.rule_id for a in quote.applied_adjustments]
    assert "early_bird_jee_neet" in applied_ids
    assert "bulk_tiered_cart" in applied_ids
    assert "upi_full_payment_bonus" in applied_ids
    assert "coupon_welcome10" in applied_ids
    assert "coupon_books200" in applied_ids
    assert quote.is_intra_state is False
    assert quote.subtotal_ex_tax == Decimal("50000.00")
    assert quote.grand_total == quote.taxable_value + quote.total_tax
    assert quote.total_tax == quote.total_igst
    assert quote.line_items[1].gst_rate_percent == Decimal("0")
    assert quote.line_items[1].tax_total == Decimal("0.00")


def test_e2e_exclusive_topper_coupon_and_quote_retention():
    cfg = load_config(YAML_CONFIG)
    store = RetentionStore(":memory:")
    store.sync_config(cfg)
    engine = PricingEngine(cfg, retention_store=store)
    cart = Cart(
        items=(
            CartItem(
                item_id="NEET-DROPPER",
                name="NEET UG Dropper Batch",
                exam="NEET",
                course_type="full_course",
                category="online_coaching",
                unit_price=Decimal("60000.00"),
            ),
        ),
        student=StudentProfile(
            student_id="STU-AIR-42",
            segments=frozenset({"air_top_500"}),
            is_first_time_buyer=True,
        ),
        billing_state="KA",
        payment_mode="UPI",
        requested_coupons=("RANKER50", "WELCOME10"),
        quoted_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
    )
    quote = engine.quote_and_record(cart, actor="checkout_api", quote_id="QT-NEET-001")
    # RANKER50 (priority 15, non-stackable, cap 25,000) beats early_bird (priority 20) & all others!
    assert [a.coupon_code for a in quote.applied_adjustments] == ["RANKER50"]
    assert quote.total_discount == Decimal("25000.00")
    assert quote.taxable_value == Decimal("35000.00")
    assert quote.total_cgst == Decimal("3150.00")
    assert quote.total_sgst == Decimal("3150.00")
    assert quote.grand_total == Decimal("41300.00")

    stored = store.get_record("quote", "QT-NEET-001")
    assert stored.payload["grand_total"] == "41300.00"
    assert stored.retention_until.year == 2033
    assert store.verify_audit_chain() is True


def test_tiered_discount_selects_highest_matching_tier():
    cfg = load_config(YAML_CONFIG)
    cart = Cart(
        items=(
            CartItem(
                item_id="GATE-MEGA",
                name="GATE Mega Pack",
                exam="GATE",
                course_type="full_course",
                category="online_coaching",
                unit_price=Decimal("80000.00"),
            ),
        ),
        student=StudentProfile("STU-TIER"),
        billing_state="KA",
        payment_mode="CARD",
        quoted_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    tier_adj = next(a for a in quote.applied_adjustments if a.rule_id == "bulk_tiered_cart")
    # 15% of 80,000 = 12,000 (hits max_discount cap 12,000.00)
    assert tier_adj.discount_amount == Decimal("12000.00")


def test_cli_validate_config_and_quote_json(tmp_path, capsys):
    rc = cli_main(["validate-config", "--config", str(YAML_CONFIG)])
    assert rc == 0
    assert "OK:" in capsys.readouterr().out

    cart_file = tmp_path / "cart.json"
    cart_file.write_text(
        json.dumps(
            {
                "billing_state": "MH",
                "payment_mode": "UPI",
                "coupons": ["CAT20"],
                "items": [
                    {
                        "item_id": "CAT-27",
                        "name": "CAT 2027 Complete Prep",
                        "exam": "CAT",
                        "course_type": "full_course",
                        "category": "online_coaching",
                        "unit_price": "15000.00",
                        "quantity": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    json_cfg = REPO_ROOT / "config" / "pricing_rules.json"
    rc_q = cli_main(["quote", "--config", str(json_cfg), "--cart", str(cart_file), "--json"])
    assert rc_q == 0
    out = json.loads(capsys.readouterr().out)
    # 15000 - 500 (UPI flat) = 14500; 20% CAT20 of 14500 = 2900 -> taxable 11600; 18% IGST = 2088 -> 13688
    assert out["total_discount"] == "3400.00"
    assert out["taxable_value"] == "11600.00"
    assert out["total_igst"] == "2088.00"
    assert out["grand_total"] == "13688.00"
