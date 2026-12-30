"""Tests for coupon validation, GST slabs, CGST/SGST vs IGST, and tax-inclusive pricing."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from pricing_engine import (
    Cart,
    CartItem,
    CouponError,
    PricingEngine,
    StudentProfile,
    load_config,
    parse_config_dict,
)

YAML_CONFIG = Path(__file__).resolve().parents[1] / "config" / "pricing_rules.yaml"


def test_coupon_case_insensitive_and_capped():
    cfg = load_config(YAML_CONFIG)
    cart = Cart(
        items=(
            CartItem(
                item_id="CAT-1",
                name="UPSC Prelims Foundation",
                exam="CAT",
                course_type="crash_course",
                category="online_coaching",
                unit_price=Decimal("50000.00"),
            ),
        ),
        student=StudentProfile(student_id="STU-10", is_first_time_buyer=True),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("  welcome10  ",),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    # 10% of 50,000 = 5,000, capped at max_discount = 3,000.
    welcome = next(a for a in quote.applied_adjustments if a.coupon_code == "WELCOME10")
    assert welcome.discount_amount == Decimal("3000.00")


def test_expired_and_unknown_coupons_graceful_vs_strict():
    cfg = load_config(YAML_CONFIG)
    engine = PricingEngine(cfg)
    cart = Cart(
        items=(
            CartItem(
                item_id="C1",
                name="GATE CS Batch",
                exam="GATE",
                course_type="full_course",
                category="online_coaching",
                unit_price=Decimal("10000.00"),
            ),
        ),
        student=StudentProfile(student_id="S1"),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("OLD2025", "NO_SUCH_CODE"),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    quote = engine.quote(cart)
    reasons = {r.coupon_code: r.reason_code for r in quote.rejected_rules if r.rule_type == "COUPON"}
    assert reasons["OLD2025"] == "EXPIRED"
    assert reasons["NO_SUCH_CODE"] == "UNKNOWN_COUPON"

    with pytest.raises(CouponError, match="expired"):
        engine.quote(cart, strict_coupons=True)


def test_coupon_not_yet_valid():
    cfg = parse_config_dict(
        {
            "schema_version": "1.0",
            "institute_state": "KA",
            "default_gst_slab_id": "g18",
            "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
            "coupon_rules": [
                {
                    "id": "future_cpn",
                    "code": "NEWYEAR27",
                    "name": "Future Offer",
                    "kind": "FLAT",
                    "value": "500",
                    "conditions": {"valid_from": "2027-01-01T00:00:00+05:30"},
                }
            ],
        }
    )
    cart = Cart(
        items=(CartItem("I1", "Mock", "JEE", "test_series", "test_series", Decimal("2000.00")),),
        student=StudentProfile("S1"),
        billing_state="KA",
        requested_coupons=("NEWYEAR27",),
        quoted_at=datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    assert quote.applied_adjustments == ()
    assert quote.rejected_rules[0].reason_code == "NOT_YET_VALID"


def test_exact_min_cart_subtotal_boundary():
    cfg = load_config(YAML_CONFIG)
    engine = PricingEngine(cfg)

    def make_cart(amount):
        return Cart(
            items=(
                CartItem("I1", "Test", "GATE", "test_series", "test_series", Decimal(amount)),
            ),
            student=StudentProfile("S1", is_first_time_buyer=True),
            billing_state="KA",
            payment_mode="CARD",
            requested_coupons=("WELCOME10",),
            quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
        )

    below = engine.quote(make_cart("1999.99"))
    assert any(r.reason_code == "MIN_CART_VALUE_NOT_MET" for r in below.rejected_rules)

    exact = engine.quote(make_cart("2000.00"))
    assert any(a.coupon_code == "WELCOME10" for a in exact.applied_adjustments)


def test_coupon_first_time_buyer_and_usage_limits():
    cfg = load_config(YAML_CONFIG)
    engine = PricingEngine(cfg)
    base_item = (CartItem("I1", "Mock", "GATE", "test_series", "test_series", Decimal("5000.00")),)

    returning_cart = Cart(
        items=base_item,
        student=StudentProfile("S2", is_first_time_buyer=False),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("WELCOME10",),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    q_ret = engine.quote(returning_cart)
    assert any(r.reason_code == "FIRST_TIME_BUYER_ONLY" for r in q_ret.rejected_rules)

    reused_cart = Cart(
        items=base_item,
        student=StudentProfile("S3", is_first_time_buyer=True, coupon_usage_counts={"WELCOME10": 1}),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("WELCOME10",),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    q_reused = engine.quote(reused_cart)
    assert any(r.reason_code == "STUDENT_USAGE_LIMIT_REACHED" for r in q_reused.rejected_rules)

    exhausted_cart = Cart(
        items=base_item,
        student=StudentProfile("S4", is_first_time_buyer=True),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=("WELCOME10",),
        global_coupon_usage={"WELCOME10": 10000},
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    q_exh = engine.quote(exhausted_cart)
    assert any(r.reason_code == "GLOBAL_USAGE_LIMIT_REACHED" for r in q_exh.rejected_rules)


def test_multiple_coupons_same_group_and_different_groups():
    cfg = load_config(YAML_CONFIG)
    cart = Cart(
        items=(
            CartItem("U1", "UPSC GS", "UPSC", "full_course", "online_coaching", Decimal("30000.00")),
            CartItem("B1", "Printed Atlas", "UPSC", "study_material", "printed_books", Decimal("1500.00")),
        ),
        student=StudentProfile("S1", is_first_time_buyer=True),
        billing_state="KA",
        payment_mode="CARD",
        # UPSC5000 (P55) and WELCOME10 (P60) share group promo_coupon -> UPSC5000 wins.
        # BOOKS200 is in book_coupon -> stacks cleanly!
        requested_coupons=("WELCOME10", "UPSC5000", "BOOKS200"),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    applied_coupons = {a.coupon_code for a in quote.applied_adjustments if a.coupon_code}
    assert applied_coupons == {"UPSC5000", "BOOKS200"}
    assert any(
        r.coupon_code == "WELCOME10" and r.reason_code == "EXCLUSIVITY_GROUP_CONFLICT"
        for r in quote.rejected_rules
    )


def test_intra_state_cgst_sgst_vs_inter_state_igst():
    cfg = load_config(YAML_CONFIG)
    engine = PricingEngine(cfg)
    item = (CartItem("G1", "GATE Mock", "GATE", "test_series", "test_series", Decimal("1000.00")),)

    intra = engine.quote(Cart(item, StudentProfile("S1"), billing_state="KA", payment_mode="CARD"))
    assert intra.is_intra_state is True
    assert intra.total_cgst == Decimal("90.00")
    assert intra.total_sgst == Decimal("90.00")
    assert intra.total_igst == Decimal("0.00")
    assert intra.grand_total == Decimal("1180.00")

    inter = engine.quote(Cart(item, StudentProfile("S1"), billing_state="MH", payment_mode="CARD"))
    assert inter.is_intra_state is False
    assert inter.total_cgst == Decimal("0.00")
    assert inter.total_sgst == Decimal("0.00")
    assert inter.total_igst == Decimal("180.00")
    assert inter.grand_total == Decimal("1180.00")


def test_mixed_gst_cart_pro_rata_discount_allocation():
    cfg = parse_config_dict(
        {
            "schema_version": "1.0",
            "institute_state": "KA",
            "default_gst_slab_id": "g18",
            "gst_slabs": [
                {"id": "g0", "name": "Books 0%", "hsn_sac": "4901", "rate_percent": "0", "categories": ["printed_books"]},
                {"id": "g5", "name": "Notes 5%", "hsn_sac": "490199", "rate_percent": "5", "categories": ["ebooks"]},
                {"id": "g18", "name": "Coaching 18%", "hsn_sac": "999293", "rate_percent": "18", "categories": ["online_coaching"]},
            ],
            "discount_rules": [
                {"id": "cart_flat_900", "name": "Cart Flat 900", "kind": "FLAT", "value": "900", "scope": "CART", "priority": 10}
            ],
        }
    )
    cart = Cart(
        items=(
            CartItem("B", "Printed Books", "JEE", "book", "printed_books", Decimal("1000.00")),
            CartItem("E", "E-Books", "JEE", "notes", "ebooks", Decimal("2000.00")),
            CartItem("C", "Live Batch", "JEE", "full_course", "online_coaching", Decimal("6000.00")),
        ),
        student=StudentProfile("S1"),
        billing_state="DL",
    )
    quote = PricingEngine(cfg).quote(cart)
    by_id = {li.item_id: li for li in quote.line_items}
    # 900 allocated across 1000 : 2000 : 6000 (1:2:6) -> 100, 200, 600.
    assert by_id["B"].discount_total == Decimal("100.00")
    assert by_id["B"].tax_total == Decimal("0.00")
    assert by_id["E"].discount_total == Decimal("200.00")
    assert by_id["E"].tax_total == Decimal("90.00")  # 5% of 1800
    assert by_id["C"].discount_total == Decimal("600.00")
    assert by_id["C"].tax_total == Decimal("972.00")  # 18% of 5400
    assert quote.total_discount == Decimal("900.00")
    assert quote.total_igst == Decimal("1062.00")


def test_post_discount_threshold_gst_slab_drops_from_18_to_5():
    cfg = load_config(YAML_CONFIG)
    cart = Cart(
        items=(
            CartItem(
                item_id="WS-1",
                name="Weekend Strategy Workshop",
                exam="GATE",
                course_type="workshop",
                category="workshop",
                unit_price=Decimal("550.00"),
            ),
        ),
        student=StudentProfile("S1", is_first_time_buyer=True),
        billing_state="KA",
        payment_mode="CARD",
        requested_coupons=(),
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    # Without discount: Rs 550 > 500 -> 18% GST slab.
    q_full = PricingEngine(cfg).quote(cart)
    assert q_full.line_items[0].gst_rate_percent == Decimal("18")

    # Add a 20% discount via config -> post-discount unit price Rs 440 <= 500 -> 5% GST slab!
    cfg_with_disc = parse_config_dict(
        {
            "schema_version": "1.0",
            "institute_state": "KA",
            "default_gst_slab_id": "g18",
            "gst_slabs": [
                {
                    "id": "ws_5",
                    "name": "Budget Workshop",
                    "hsn_sac": "999293",
                    "rate_percent": "5",
                    "categories": ["workshop"],
                    "max_unit_price": "500.00",
                    "evaluate_on_discounted_price": True,
                },
                {
                    "id": "ws_18",
                    "name": "Standard Workshop",
                    "hsn_sac": "999293",
                    "rate_percent": "18",
                    "categories": ["workshop"],
                    "min_unit_price": "500.01",
                    "evaluate_on_discounted_price": True,
                },
                {"id": "g18", "name": "Default", "hsn_sac": "999293", "rate_percent": "18"},
            ],
            "discount_rules": [
                {"id": "ws_20", "name": "20% Workshop Off", "kind": "PERCENT", "value": "20", "priority": 10}
            ],
        }
    )
    q_disc = PricingEngine(cfg_with_disc).quote(cart)
    assert q_disc.line_items[0].taxable_value == Decimal("440.00")
    assert q_disc.line_items[0].gst_rate_percent == Decimal("5")
    assert q_disc.line_items[0].tax_total == Decimal("22.00")


def test_tax_inclusive_reverse_gst_exact_round_trip():
    cfg = parse_config_dict(
        {
            "schema_version": "1.0",
            "institute_state": "KA",
            "default_gst_slab_id": "g18",
            "gst_slabs": [
                {
                    "id": "g18",
                    "name": "Online Coaching & Test Series",
                    "hsn_sac": "999293",
                    "rate_percent": "18",
                    "categories": ["online_coaching", "test_series"],
                }
            ],
            "discount_rules": [],
            "coupon_rules": [],
        }
    )
    cart = Cart(
        items=(
            CartItem(
                item_id="MRP-1",
                name="All-Inclusive Test Series",
                exam="GATE",
                course_type="test_series",
                category="test_series",
                unit_price=Decimal("1180.00"),
                quantity=1,
                tax_inclusive=True,
            ),
            CartItem(
                item_id="MRP-2",
                name="Odd MRP Bundle",
                exam="GATE",
                course_type="test_series",
                category="test_series",
                unit_price=Decimal("1000.00"),
                quantity=1,
                tax_inclusive=True,
            ),
        ),
        student=StudentProfile("S1"),
        billing_state="MH",
        payment_mode="CARD",
        quoted_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    quote = PricingEngine(cfg).quote(cart)
    by_id = {li.item_id: li for li in quote.line_items}
    assert by_id["MRP-1"].gross_ex_tax == Decimal("1000.00")
    assert by_id["MRP-1"].tax_total == Decimal("180.00")
    assert by_id["MRP-1"].line_total == Decimal("1180.00")
    # Even for Rs 1000.00 inclusive of 18% GST (847.4576...), taxable + tax must equal exactly Rs 1000.00.
    assert by_id["MRP-2"].line_total == Decimal("1000.00")
