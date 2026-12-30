"""GST slab selection, rule eligibility checks, and exact discount computation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from .models import (
    Cart,
    CartItem,
    CouponRule,
    DiscountKind,
    DiscountRule,
    GstSlab,
    PricingConfig,
    RuleConditions,
    RuleScope,
)
from .money import HUNDRED, ZERO, quantize_money


@dataclass
class LineWorkingState:
    line_id: str
    item: CartItem
    gross_ex_tax: Decimal
    original_unit_ex_tax: Decimal
    remaining_ex_tax: Decimal
    initial_slab: GstSlab


def ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def select_gst_slab(
    config: PricingConfig,
    item: CartItem,
    unit_price_for_threshold: Decimal,
    *,
    post_discount: bool = False,
) -> GstSlab:
    """Resolve the matching GST slab for a cart line item.

    Order of precedence:
    1. Explicit item.gst_slab_id (unless a post-discount threshold rule overrides category).
    2. Category-specific slab matching unit price threshold bounds.
    3. Default GST slab from config.
    """
    slabs_by_id = {s.id: s for s in config.gst_slabs}
    if item.gst_slab_id is not None:
        slab = slabs_by_id.get(item.gst_slab_id)
        if slab is None:
            raise ValueError(f"Unknown explicit gst_slab_id {item.gst_slab_id!r} on item {item.item_id!r}.")
        return slab

    price = quantize_money(unit_price_for_threshold)
    category_matches = [s for s in config.gst_slabs if item.category in s.categories]

    if post_discount and category_matches:
        # Only re-evaluate if at least one slab in this category opts into post-discount thresholds.
        if not any(s.evaluate_on_discounted_price for s in category_matches):
            return select_gst_slab(config, item, unit_price_for_threshold, post_discount=False)

    for slab in category_matches:
        if slab.min_unit_price is not None and price < slab.min_unit_price:
            continue
        if slab.max_unit_price is not None and price > slab.max_unit_price:
            continue
        return slab

    return slabs_by_id[config.default_gst_slab_id]


def _item_matches_conditions(item: CartItem, cond: RuleConditions, unit_ex_tax: Decimal) -> bool:
    if cond.exams and item.exam.upper() not in cond.exams:
        return False
    if cond.course_types and item.course_type not in cond.course_types:
        return False
    if cond.categories and item.category not in cond.categories:
        return False
    if cond.item_ids and item.item_id not in cond.item_ids:
        return False
    if cond.min_unit_price is not None and unit_ex_tax < cond.min_unit_price:
        return False
    return True


def matching_lines(lines: list[LineWorkingState], rule: DiscountRule) -> list[LineWorkingState]:
    """Return line items eligible for a rule based on item-level conditions."""
    return [
        line
        for line in lines
        if _item_matches_conditions(line.item, rule.conditions, line.original_unit_ex_tax)
    ]


def check_rule_eligibility(
    rule: DiscountRule,
    cart: Cart,
    lines: list[LineWorkingState],
    quoted_at: datetime,
    *,
    is_deleted: bool = False,
) -> tuple[bool, str, str]:
    """Evaluate whether a discount rule or coupon is eligible for the given cart.

    Returns (eligible, reason_code, reason_message).
    """
    if is_deleted or rule.is_deleted:
        return False, "SOFT_DELETED", f"Rule {rule.id!r} has been soft-deleted."
    if not rule.active:
        return False, "INACTIVE", f"Rule {rule.id!r} is inactive."

    cond = rule.conditions
    now_utc = ensure_utc(quoted_at)
    if cond.valid_from is not None and now_utc < ensure_utc(cond.valid_from):
        return (
            False,
            "NOT_YET_VALID",
            f"Rule is not valid until {cond.valid_from.isoformat()}.",
        )
    if cond.valid_until is not None and now_utc > ensure_utc(cond.valid_until):
        return (
            False,
            "EXPIRED",
            f"Rule expired at {cond.valid_until.isoformat()}.",
        )

    cart_subtotal = sum((line.gross_ex_tax for line in lines), ZERO)
    if cond.min_cart_subtotal is not None and cart_subtotal < cond.min_cart_subtotal:
        return (
            False,
            "MIN_CART_VALUE_NOT_MET",
            f"Cart subtotal Rs {cart_subtotal:.2f} is below required minimum Rs {cond.min_cart_subtotal:.2f}.",
        )

    total_qty = sum(line.item.quantity for line in lines)
    if cond.min_items is not None and total_qty < cond.min_items:
        return (
            False,
            "MIN_ITEMS_NOT_MET",
            f"Cart has {total_qty} item(s); minimum required is {cond.min_items}.",
        )

    if cond.first_time_buyer is True and not cart.student.is_first_time_buyer:
        return False, "FIRST_TIME_BUYER_ONLY", "Offer is valid only for first-time students."

    if cond.student_segments and not (cond.student_segments & cart.student.segments):
        return (
            False,
            "SEGMENT_MISMATCH",
            f"Student is not in required segment(s): {sorted(cond.student_segments)}.",
        )

    if cond.payment_modes and cart.payment_mode.upper() not in cond.payment_modes:
        return (
            False,
            "PAYMENT_MODE_MISMATCH",
            f"Payment mode {cart.payment_mode!r} not in allowed modes {sorted(cond.payment_modes)}.",
        )

    if isinstance(rule, CouponRule):
        code = rule.code.upper()
        global_used = cart.global_coupon_usage.get(code, 0)
        if rule.usage_limit_global is not None and global_used >= rule.usage_limit_global:
            return (
                False,
                "GLOBAL_USAGE_LIMIT_REACHED",
                f"Coupon {code} reached its global redemption limit ({rule.usage_limit_global}).",
            )
        student_used = cart.student.coupon_usage_counts.get(code, 0)
        if rule.usage_limit_per_student is not None and student_used >= rule.usage_limit_per_student:
            return (
                False,
                "STUDENT_USAGE_LIMIT_REACHED",
                f"Student has already used coupon {code} {student_used}/{rule.usage_limit_per_student} time(s).",
            )

    if not matching_lines(lines, rule):
        return (
            False,
            "NO_MATCHING_ITEMS",
            "No cart items match the rule's exam, course type, category, or item criteria.",
        )

    return True, "ELIGIBLE", "Eligible."


def compute_raw_discount(rule: DiscountRule, base_amount: Decimal) -> Decimal:
    """Compute exact paisa-quantized discount for a rule against base_amount."""
    base = quantize_money(base_amount)
    if base <= ZERO:
        return ZERO

    discount = ZERO
    if rule.kind == DiscountKind.PERCENT:
        assert rule.value is not None
        discount = quantize_money((base * rule.value) / HUNDRED)
    elif rule.kind == DiscountKind.FLAT:
        assert rule.value is not None
        discount = quantize_money(rule.value)
    elif rule.kind == DiscountKind.TIERED:
        applicable_tier = None
        for tier in rule.tiers:
            if base >= tier.min_amount:
                applicable_tier = tier
        if applicable_tier is not None:
            if applicable_tier.kind == DiscountKind.PERCENT:
                discount = quantize_money((base * applicable_tier.value) / HUNDRED)
            else:
                discount = quantize_money(applicable_tier.value)

    if rule.max_discount is not None:
        discount = min(discount, quantize_money(rule.max_discount))

    return min(discount, base)


def discount_for_lines(
    rule: DiscountRule,
    eligible_lines: list[LineWorkingState],
    *,
    use_remaining: bool,
) -> tuple[Decimal, Decimal]:
    """Compute (base_amount, discount_amount) for a rule over eligible lines."""
    if not eligible_lines:
        return ZERO, ZERO

    if rule.scope == RuleScope.LINE_ITEM:
        total_base = ZERO
        total_disc = ZERO
        for line in eligible_lines:
            base = line.remaining_ex_tax if use_remaining else line.gross_ex_tax
            if base <= ZERO:
                continue
            total_base += base
            if rule.kind == DiscountKind.FLAT and rule.value is not None:
                # Flat line-item discount applies per unit or capped at line base.
                per_line = quantize_money(rule.value)
                total_disc += min(per_line, line.remaining_ex_tax)
            else:
                total_disc += compute_raw_discount(rule, base)
        if rule.max_discount is not None:
            total_disc = min(total_disc, quantize_money(rule.max_discount))
        max_remaining = sum((line.remaining_ex_tax for line in eligible_lines), ZERO)
        return quantize_money(total_base), quantize_money(min(total_disc, max_remaining))

    # CART scope
    base = sum(
        (line.remaining_ex_tax if use_remaining else line.gross_ex_tax for line in eligible_lines),
        ZERO,
    )
    max_remaining = sum((line.remaining_ex_tax for line in eligible_lines), ZERO)
    raw = compute_raw_discount(rule, base)
    return quantize_money(base), quantize_money(min(raw, max_remaining))
