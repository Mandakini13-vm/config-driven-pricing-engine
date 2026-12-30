"""Tests for rule priority, exclusivity groups, non-stackable rules, and stacking modes."""

from decimal import Decimal

from pricing_engine import (
    Cart,
    CartItem,
    PricingEngine,
    StudentProfile,
    parse_config_dict,
)


def _base_config(**overrides):
    data = {
        "schema_version": "1.0",
        "currency": "INR",
        "institute_state": "KA",
        "stacking_mode": "COMPOUND",
        "conflict_strategy": "PRIORITY",
        "default_gst_slab_id": "gst_18",
        "gst_slabs": [
            {
                "id": "gst_18",
                "name": "Online Coaching",
                "hsn_sac": "999293",
                "rate_percent": "18",
                "categories": ["online_coaching"],
            }
        ],
        "discount_rules": [],
        "coupon_rules": [],
    }
    data.update(overrides)
    return parse_config_dict(data)


def _single_cart(price="10000.00", coupons=()):
    return Cart(
        items=(
            CartItem(
                item_id="JEE-FULL",
                name="JEE Advanced 2027",
                exam="JEE",
                course_type="full_course",
                category="online_coaching",
                unit_price=Decimal(price),
                quantity=1,
            ),
        ),
        student=StudentProfile(student_id="STU-1"),
        billing_state="KA",
        requested_coupons=coupons,
    )


def test_priority_order_and_id_tie_breaker():
    cfg = _base_config(
        discount_rules=[
            {"id": "b_flat", "name": "Flat 1000", "kind": "FLAT", "value": "1000", "priority": 10},
            {"id": "a_pct", "name": "Pct 10", "kind": "PERCENT", "value": "10", "priority": 10},
        ]
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    # Same priority 10 -> "a_pct" runs first (10% of 10000 = 1000 -> 9000), then "b_flat" (1000 -> 8000).
    assert [a.rule_id for a in quote.applied_adjustments] == ["a_pct", "b_flat"]
    assert quote.total_discount == Decimal("2000.00")
    assert quote.taxable_value == Decimal("8000.00")


def test_compound_vs_additive_stacking():
    rules = [
        {"id": "r1", "name": "20% off", "kind": "PERCENT", "value": "20", "priority": 10},
        {"id": "r2", "name": "10% off", "kind": "PERCENT", "value": "10", "priority": 20},
    ]
    q_compound = PricingEngine(_base_config(stacking_mode="COMPOUND", discount_rules=rules)).quote(
        _single_cart("10000.00")
    )
    # Compound: 10000 * 0.20 = 2000 (rem 8000), then 8000 * 0.10 = 800 -> total 2800
    assert q_compound.total_discount == Decimal("2800.00")

    q_additive = PricingEngine(_base_config(stacking_mode="ADDITIVE", discount_rules=rules)).quote(
        _single_cart("10000.00")
    )
    # Additive: 10000 * 0.20 = 2000 + 10000 * 0.10 = 1000 -> total 3000
    assert q_additive.total_discount == Decimal("3000.00")


def test_exclusivity_group_priority_strategy():
    cfg = _base_config(
        conflict_strategy="PRIORITY",
        discount_rules=[
            {
                "id": "seasonal_small",
                "name": "Early Bird 10%",
                "kind": "PERCENT",
                "value": "10",
                "priority": 10,
                "exclusivity_group": "seasonal",
            },
            {
                "id": "seasonal_big",
                "name": "Festive 25%",
                "kind": "PERCENT",
                "value": "25",
                "priority": 20,
                "exclusivity_group": "seasonal",
            },
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert [a.rule_id for a in quote.applied_adjustments] == ["seasonal_small"]
    assert quote.total_discount == Decimal("1000.00")
    assert any(
        r.rule_id == "seasonal_big" and r.reason_code == "EXCLUSIVITY_GROUP_CONFLICT"
        for r in quote.rejected_rules
    )


def test_exclusivity_group_best_for_customer_strategy():
    cfg = _base_config(
        conflict_strategy="BEST_FOR_CUSTOMER",
        discount_rules=[
            {
                "id": "seasonal_small",
                "name": "Early Bird 10%",
                "kind": "PERCENT",
                "value": "10",
                "priority": 10,
                "exclusivity_group": "seasonal",
            },
            {
                "id": "seasonal_big",
                "name": "Festive 25%",
                "kind": "PERCENT",
                "value": "25",
                "priority": 20,
                "exclusivity_group": "seasonal",
            },
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert [a.rule_id for a in quote.applied_adjustments] == ["seasonal_big"]
    assert quote.total_discount == Decimal("2500.00")


def test_high_priority_non_stackable_blocks_all_others():
    cfg = _base_config(
        conflict_strategy="PRIORITY",
        discount_rules=[
            {
                "id": "excl_scholarship",
                "name": "Exclusive 30%",
                "kind": "PERCENT",
                "value": "30",
                "priority": 5,
                "stackable": False,
            },
            {
                "id": "promo_10",
                "name": "Promo 10%",
                "kind": "PERCENT",
                "value": "10",
                "priority": 15,
                "stackable": True,
            },
        ],
        coupon_rules=[
            {
                "id": "cpn_extra",
                "code": "EXTRA500",
                "name": "Extra 500",
                "kind": "FLAT",
                "value": "500",
                "priority": 30,
                "stackable": True,
            }
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00", coupons=("EXTRA500",)))
    assert [a.rule_id for a in quote.applied_adjustments] == ["excl_scholarship"]
    assert quote.total_discount == Decimal("3000.00")
    codes = {r.rule_id: r.reason_code for r in quote.rejected_rules}
    assert codes["promo_10"] == "BLOCKED_BY_EXCLUSIVE_RULE"
    assert codes["cpn_extra"] == "BLOCKED_BY_EXCLUSIVE_RULE"


def test_lower_priority_non_stackable_skipped_under_priority():
    cfg = _base_config(
        conflict_strategy="PRIORITY",
        discount_rules=[
            {
                "id": "auto_10",
                "name": "Auto 10%",
                "kind": "PERCENT",
                "value": "10",
                "priority": 10,
                "stackable": True,
            },
            {
                "id": "excl_40",
                "name": "Exclusive 40%",
                "kind": "PERCENT",
                "value": "40",
                "priority": 20,
                "stackable": False,
            },
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert [a.rule_id for a in quote.applied_adjustments] == ["auto_10"]
    assert quote.total_discount == Decimal("1000.00")
    assert any(
        r.rule_id == "excl_40" and r.reason_code == "NON_STACKABLE_SKIPPED"
        for r in quote.rejected_rules
    )


def test_best_for_customer_picks_better_standalone_exclusive_over_stack():
    cfg = _base_config(
        conflict_strategy="BEST_FOR_CUSTOMER",
        discount_rules=[
            {"id": "s1", "name": "10%", "kind": "PERCENT", "value": "10", "priority": 10, "stackable": True},
            {"id": "s2", "name": "10%", "kind": "PERCENT", "value": "10", "priority": 20, "stackable": True},
            {"id": "excl_35", "name": "35% Exclusive", "kind": "PERCENT", "value": "35", "priority": 30, "stackable": False},
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert [a.rule_id for a in quote.applied_adjustments] == ["excl_35"]
    assert quote.total_discount == Decimal("3500.00")


def test_best_for_customer_keeps_stack_when_stack_beats_exclusive():
    cfg = _base_config(
        conflict_strategy="BEST_FOR_CUSTOMER",
        stacking_mode="ADDITIVE",
        discount_rules=[
            {"id": "s1", "name": "20%", "kind": "PERCENT", "value": "20", "priority": 10, "stackable": True},
            {"id": "s2", "name": "20%", "kind": "PERCENT", "value": "20", "priority": 20, "stackable": True},
            {"id": "excl_35", "name": "35% Exclusive", "kind": "PERCENT", "value": "35", "priority": 30, "stackable": False},
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert [a.rule_id for a in quote.applied_adjustments] == ["s1", "s2"]
    assert quote.total_discount == Decimal("4000.00")


def test_global_discount_caps_and_floor_at_zero():
    cfg = _base_config(
        stacking_mode="ADDITIVE",
        max_total_discount_percent="50",
        max_total_discount_amount="4500.00",
        discount_rules=[
            {"id": "r1", "name": "Flat 6000", "kind": "FLAT", "value": "6000", "priority": 10},
            {"id": "r2", "name": "Flat 5000", "kind": "FLAT", "value": "5000", "priority": 20},
        ],
    )
    quote = PricingEngine(cfg).quote(_single_cart("10000.00"))
    assert quote.total_discount == Decimal("4500.00")
    assert quote.taxable_value == Decimal("5500.00")
    assert any(
        r.rule_id == "r2" and r.reason_code == "GLOBAL_DISCOUNT_CAP_REACHED"
        for r in quote.rejected_rules
    )
