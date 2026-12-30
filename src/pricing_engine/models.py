"""Immutable domain models for pricing configs, carts, quotes, and retention records."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any


class DiscountKind(str, Enum):
    PERCENT = "PERCENT"
    FLAT = "FLAT"
    TIERED = "TIERED"


class RuleScope(str, Enum):
    CART = "CART"
    LINE_ITEM = "LINE_ITEM"


class StackingMode(str, Enum):
    COMPOUND = "COMPOUND"
    ADDITIVE = "ADDITIVE"


class ConflictStrategy(str, Enum):
    PRIORITY = "PRIORITY"
    BEST_FOR_CUSTOMER = "BEST_FOR_CUSTOMER"


@dataclass(frozen=True)
class DiscountTier:
    min_amount: Decimal
    kind: DiscountKind
    value: Decimal


@dataclass(frozen=True)
class RuleConditions:
    exams: frozenset[str] = frozenset()
    course_types: frozenset[str] = frozenset()
    categories: frozenset[str] = frozenset()
    item_ids: frozenset[str] = frozenset()
    student_segments: frozenset[str] = frozenset()
    payment_modes: frozenset[str] = frozenset()
    min_cart_subtotal: Decimal | None = None
    min_items: int | None = None
    min_unit_price: Decimal | None = None
    first_time_buyer: bool | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None


@dataclass(frozen=True)
class GstSlab:
    id: str
    name: str
    hsn_sac: str
    rate_percent: Decimal
    categories: frozenset[str] = frozenset()
    min_unit_price: Decimal | None = None
    max_unit_price: Decimal | None = None
    evaluate_on_discounted_price: bool = False


@dataclass(frozen=True)
class DiscountRule:
    id: str
    name: str
    kind: DiscountKind
    scope: RuleScope
    priority: int
    value: Decimal | None = None
    tiers: tuple[DiscountTier, ...] = ()
    stackable: bool = True
    exclusivity_group: str | None = None
    max_discount: Decimal | None = None
    conditions: RuleConditions = field(default_factory=RuleConditions)
    active: bool = True
    is_deleted: bool = False


@dataclass(frozen=True)
class CouponRule(DiscountRule):
    code: str = ""
    usage_limit_global: int | None = None
    usage_limit_per_student: int | None = None


@dataclass(frozen=True)
class PricingConfig:
    schema_version: str
    currency: str
    institute_state: str
    stacking_mode: StackingMode
    conflict_strategy: ConflictStrategy
    round_final_to_rupee: bool
    default_gst_slab_id: str
    gst_slabs: tuple[GstSlab, ...]
    discount_rules: tuple[DiscountRule, ...]
    coupon_rules: tuple[CouponRule, ...]
    max_total_discount_percent: Decimal | None = None
    max_total_discount_amount: Decimal | None = None
    source_checksum: str = ""


@dataclass(frozen=True)
class StudentProfile:
    student_id: str
    segments: frozenset[str] = frozenset()
    is_first_time_buyer: bool = False
    coupon_usage_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CartItem:
    item_id: str
    name: str
    exam: str
    course_type: str
    category: str
    unit_price: Decimal
    quantity: int = 1
    tax_inclusive: bool = False
    gst_slab_id: str | None = None


@dataclass(frozen=True)
class Cart:
    items: tuple[CartItem, ...]
    student: StudentProfile
    billing_state: str
    payment_mode: str = "UPI"
    requested_coupons: tuple[str, ...] = ()
    quoted_at: datetime | None = None
    global_coupon_usage: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class AppliedAdjustment:
    rule_id: str
    rule_name: str
    rule_type: str  # "DISCOUNT" or "COUPON"
    coupon_code: str | None
    scope: RuleScope
    priority: int
    exclusivity_group: str | None
    stackable: bool
    base_amount: Decimal
    discount_amount: Decimal
    line_allocations: dict[str, Decimal]


@dataclass(frozen=True)
class RejectedRule:
    rule_id: str
    rule_name: str
    rule_type: str  # "DISCOUNT" or "COUPON"
    coupon_code: str | None
    reason_code: str
    reason: str


@dataclass(frozen=True)
class LineItemBreakdown:
    line_id: str
    item_id: str
    name: str
    exam: str
    course_type: str
    category: str
    quantity: int
    unit_price_input: Decimal
    tax_inclusive: bool
    gross_ex_tax: Decimal
    discount_total: Decimal
    taxable_value: Decimal
    gst_slab_id: str
    hsn_sac: str
    gst_rate_percent: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    tax_total: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class PriceQuote:
    quote_id: str
    quoted_at: datetime
    currency: str
    institute_state: str
    billing_state: str
    is_intra_state: bool
    stacking_mode: StackingMode
    conflict_strategy: ConflictStrategy
    config_checksum: str
    subtotal_ex_tax: Decimal
    total_discount: Decimal
    taxable_value: Decimal
    total_cgst: Decimal
    total_sgst: Decimal
    total_igst: Decimal
    total_tax: Decimal
    round_off: Decimal
    grand_total: Decimal
    line_items: tuple[LineItemBreakdown, ...]
    applied_adjustments: tuple[AppliedAdjustment, ...]
    rejected_rules: tuple[RejectedRule, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize quote cleanly with exact decimal strings (no floats)."""
        return {
            "quote_id": self.quote_id,
            "quoted_at": self.quoted_at.isoformat(),
            "currency": self.currency,
            "institute_state": self.institute_state,
            "billing_state": self.billing_state,
            "is_intra_state": self.is_intra_state,
            "stacking_mode": self.stacking_mode.value,
            "conflict_strategy": self.conflict_strategy.value,
            "config_checksum": self.config_checksum,
            "subtotal_ex_tax": f"{self.subtotal_ex_tax:.2f}",
            "total_discount": f"{self.total_discount:.2f}",
            "taxable_value": f"{self.taxable_value:.2f}",
            "total_cgst": f"{self.total_cgst:.2f}",
            "total_sgst": f"{self.total_sgst:.2f}",
            "total_igst": f"{self.total_igst:.2f}",
            "total_tax": f"{self.total_tax:.2f}",
            "round_off": f"{self.round_off:.2f}",
            "grand_total": f"{self.grand_total:.2f}",
            "line_items": [
                {
                    "line_id": li.line_id,
                    "item_id": li.item_id,
                    "name": li.name,
                    "exam": li.exam,
                    "course_type": li.course_type,
                    "category": li.category,
                    "quantity": li.quantity,
                    "unit_price_input": f"{li.unit_price_input:.2f}",
                    "tax_inclusive": li.tax_inclusive,
                    "gross_ex_tax": f"{li.gross_ex_tax:.2f}",
                    "discount_total": f"{li.discount_total:.2f}",
                    "taxable_value": f"{li.taxable_value:.2f}",
                    "gst_slab_id": li.gst_slab_id,
                    "hsn_sac": li.hsn_sac,
                    "gst_rate_percent": str(li.gst_rate_percent),
                    "cgst_amount": f"{li.cgst_amount:.2f}",
                    "sgst_amount": f"{li.sgst_amount:.2f}",
                    "igst_amount": f"{li.igst_amount:.2f}",
                    "tax_total": f"{li.tax_total:.2f}",
                    "line_total": f"{li.line_total:.2f}",
                }
                for li in self.line_items
            ],
            "applied_adjustments": [
                {
                    "rule_id": adj.rule_id,
                    "rule_name": adj.rule_name,
                    "rule_type": adj.rule_type,
                    "coupon_code": adj.coupon_code,
                    "scope": adj.scope.value,
                    "priority": adj.priority,
                    "exclusivity_group": adj.exclusivity_group,
                    "stackable": adj.stackable,
                    "base_amount": f"{adj.base_amount:.2f}",
                    "discount_amount": f"{adj.discount_amount:.2f}",
                    "line_allocations": {
                        k: f"{v:.2f}" for k, v in adj.line_allocations.items()
                    },
                }
                for adj in self.applied_adjustments
            ],
            "rejected_rules": [
                {
                    "rule_id": rej.rule_id,
                    "rule_name": rej.rule_name,
                    "rule_type": rej.rule_type,
                    "coupon_code": rej.coupon_code,
                    "reason_code": rej.reason_code,
                    "reason": rej.reason,
                }
                for rej in self.rejected_rules
            ],
        }


@dataclass(frozen=True)
class RetentionRecord:
    entity_type: str
    entity_id: str
    payload: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    retention_until: datetime
    is_deleted: bool
    deleted_at: datetime | None = None
    deleted_by: str | None = None
    delete_reason: str | None = None
    restored_at: datetime | None = None
    restored_by: str | None = None
    restore_reason: str | None = None


@dataclass(frozen=True)
class AuditEvent:
    event_id: int
    entity_type: str
    entity_id: str
    action: str
    actor: str
    reason: str
    occurred_at: datetime
    snapshot_before: dict[str, Any] | None
    snapshot_after: dict[str, Any] | None
    prev_hash: str
    event_hash: str
