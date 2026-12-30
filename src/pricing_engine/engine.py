"""Core config-driven PricingEngine orchestrating discounts, exclusivity, and GST."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

from .exceptions import CartValidationError, CouponError, InvalidMoneyError
from .models import (
    AppliedAdjustment,
    Cart,
    ConflictStrategy,
    CouponRule,
    DiscountRule,
    LineItemBreakdown,
    PriceQuote,
    PricingConfig,
    RejectedRule,
    RuleScope,
    StackingMode,
)
from .money import (
    HUNDRED,
    ZERO,
    allocate_pro_rata,
    quantize_money,
    round_to_rupee,
    split_gst_half,
    sum_money,
    to_money,
)
from .rules import (
    LineWorkingState,
    check_rule_eligibility,
    discount_for_lines,
    ensure_utc,
    matching_lines,
    select_gst_slab,
)

if TYPE_CHECKING:
    from .retention import RetentionStore


class PricingEngine:
    """Stateless quote calculator driven entirely by a PricingConfig (and optional RetentionStore)."""

    def __init__(
        self,
        config: PricingConfig,
        *,
        retention_store: RetentionStore | None = None,
    ) -> None:
        self.config = config
        self.retention_store = retention_store

    def _is_soft_deleted(self, entity_type: str, rule_id: str) -> bool:
        if self.retention_store is None:
            return False
        record = self.retention_store.get_optional(entity_type, rule_id)
        return bool(record is not None and record.is_deleted)

    def _build_working_lines(self, cart: Cart) -> list[LineWorkingState]:
        if not cart.items:
            raise CartValidationError("Cart must contain at least one item.")
        if not cart.billing_state or not cart.billing_state.strip():
            raise CartValidationError("Cart billing_state is required.")

        working: list[LineWorkingState] = []
        for idx, item in enumerate(cart.items, start=1):
            if item.quantity <= 0 or isinstance(item.quantity, bool):
                raise CartValidationError(
                    f"Item {item.item_id!r}: quantity must be a positive integer."
                )
            try:
                unit_price = to_money(item.unit_price, field_name=f"items[{idx - 1}].unit_price")
            except InvalidMoneyError as exc:
                raise CartValidationError(str(exc)) from exc
            if unit_price < ZERO:
                raise CartValidationError(
                    f"Item {item.item_id!r}: unit_price cannot be negative ({unit_price})."
                )

            line_gross_input = quantize_money(unit_price * Decimal(item.quantity))
            if item.tax_inclusive:
                # Reverse-calculate ex-tax unit price from GST-inclusive MRP.
                approx_slab = select_gst_slab(self.config, item, unit_price)
                divisor = Decimal("1") + (approx_slab.rate_percent / HUNDRED)
                gross_ex_tax = quantize_money(line_gross_input / divisor)
                # Ensure exact round-trip if no discount applies later.
                check_tax = quantize_money(gross_ex_tax * approx_slab.rate_percent / HUNDRED)
                residual = line_gross_input - (gross_ex_tax + check_tax)
                if residual != ZERO:
                    gross_ex_tax = quantize_money(gross_ex_tax + residual)
                unit_ex_tax = quantize_money(gross_ex_tax / Decimal(item.quantity))
            else:
                gross_ex_tax = line_gross_input
                unit_ex_tax = unit_price

            initial_slab = select_gst_slab(self.config, item, unit_ex_tax)
            working.append(
                LineWorkingState(
                    line_id=f"L{idx}",
                    item=item,
                    gross_ex_tax=gross_ex_tax,
                    original_unit_ex_tax=unit_ex_tax,
                    remaining_ex_tax=gross_ex_tax,
                    initial_slab=initial_slab,
                )
            )
        return working

    def _gather_candidates(
        self,
        cart: Cart,
        lines: list[LineWorkingState],
        quoted_at,
        *,
        strict_coupons: bool,
    ) -> tuple[list[DiscountRule], list[RejectedRule]]:
        candidates: list[DiscountRule] = []
        rejected: list[RejectedRule] = []

        # Automatic discount rules
        for rule in self.config.discount_rules:
            is_del = self._is_soft_deleted("discount_rule", rule.id)
            eligible, code, reason = check_rule_eligibility(
                rule, cart, lines, quoted_at, is_deleted=is_del
            )
            if eligible:
                candidates.append(rule)
            elif not is_del and rule.active:
                rejected.append(
                    RejectedRule(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        rule_type="DISCOUNT",
                        coupon_code=None,
                        reason_code=code,
                        reason=reason,
                    )
                )
            elif is_del:
                rejected.append(
                    RejectedRule(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        rule_type="DISCOUNT",
                        coupon_code=None,
                        reason_code=code,
                        reason=reason,
                    )
                )

        # Requested coupons (deduplicated preserving order, normalized uppercase)
        coupons_by_code = {c.code.upper(): c for c in self.config.coupon_rules}
        seen_codes: set[str] = set()
        for raw_code in cart.requested_coupons:
            code = raw_code.strip().upper()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            coupon = coupons_by_code.get(code)
            if coupon is None:
                msg = f"Coupon code {code!r} does not exist."
                if strict_coupons:
                    raise CouponError(msg)
                rejected.append(
                    RejectedRule(
                        rule_id=f"unknown:{code}",
                        rule_name=code,
                        rule_type="COUPON",
                        coupon_code=code,
                        reason_code="UNKNOWN_COUPON",
                        reason=msg,
                    )
                )
                continue

            is_del = self._is_soft_deleted("coupon", coupon.id)
            eligible, r_code, reason = check_rule_eligibility(
                coupon, cart, lines, quoted_at, is_deleted=is_del
            )
            if eligible:
                candidates.append(coupon)
            else:
                if strict_coupons:
                    raise CouponError(f"Coupon {code}: {reason}")
                rejected.append(
                    RejectedRule(
                        rule_id=coupon.id,
                        rule_name=coupon.name,
                        rule_type="COUPON",
                        coupon_code=coupon.code,
                        reason_code=r_code,
                        reason=reason,
                    )
                )

        return candidates, rejected

    def _resolve_exclusivity_groups(
        self,
        candidates: list[DiscountRule],
        lines: list[LineWorkingState],
        rejected: list[RejectedRule],
    ) -> list[DiscountRule]:
        ordered = sorted(candidates, key=lambda r: (r.priority, r.id))
        grouped: dict[str, list[DiscountRule]] = {}
        ungrouped: list[DiscountRule] = []
        for rule in ordered:
            if rule.exclusivity_group:
                grouped.setdefault(rule.exclusivity_group, []).append(rule)
            else:
                ungrouped.append(rule)

        winners: list[DiscountRule] = list(ungrouped)
        for group_name, rules in grouped.items():
            if len(rules) == 1:
                winners.append(rules[0])
                continue

            if self.config.conflict_strategy == ConflictStrategy.BEST_FOR_CUSTOMER:
                scored = [
                    (
                        -discount_for_lines(r, matching_lines(lines, r), use_remaining=False)[1],
                        r.priority,
                        r.id,
                        r,
                    )
                    for r in rules
                ]
                scored.sort(key=lambda t: (t[0], t[1], t[2]))
                winner = scored[0][3]
            else:
                winner = rules[0]

            winners.append(winner)
            for rule in rules:
                if rule.id == winner.id:
                    continue
                rejected.append(
                    RejectedRule(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        rule_type="COUPON" if isinstance(rule, CouponRule) else "DISCOUNT",
                        coupon_code=rule.code if isinstance(rule, CouponRule) else None,
                        reason_code="EXCLUSIVITY_GROUP_CONFLICT",
                        reason=(
                            f"Excluded by exclusivity group {group_name!r}; "
                            f"winner was {winner.id!r}."
                        ),
                    )
                )

        return sorted(winners, key=lambda r: (r.priority, r.id))

    def _simulate_plan(
        self,
        ordered_rules: list[DiscountRule],
        base_lines: list[LineWorkingState],
    ) -> tuple[Decimal, list[AppliedAdjustment], list[LineWorkingState]]:
        """Run stacking + global cap + pro-rata allocation on a fresh copy of working lines."""
        lines = [
            LineWorkingState(
                line_id=lw.line_id,
                item=lw.item,
                gross_ex_tax=lw.gross_ex_tax,
                original_unit_ex_tax=lw.original_unit_ex_tax,
                remaining_ex_tax=lw.remaining_ex_tax,
                initial_slab=lw.initial_slab,
            )
            for lw in base_lines
        ]
        subtotal = sum_money(lw.gross_ex_tax for lw in lines)
        max_total_disc = subtotal
        if self.config.max_total_discount_percent is not None:
            pct_cap = quantize_money((subtotal * self.config.max_total_discount_percent) / HUNDRED)
            max_total_disc = min(max_total_disc, pct_cap)
        if self.config.max_total_discount_amount is not None:
            max_total_disc = min(max_total_disc, quantize_money(self.config.max_total_discount_amount))

        use_remaining = self.config.stacking_mode == StackingMode.COMPOUND
        applied: list[AppliedAdjustment] = []
        running_total_disc = ZERO

        for rule in ordered_rules:
            budget = quantize_money(max_total_disc - running_total_disc)
            if budget <= ZERO:
                break

            elig_lines = matching_lines(lines, rule)
            base_amt, raw_disc = discount_for_lines(rule, elig_lines, use_remaining=use_remaining)
            disc_amt = quantize_money(min(raw_disc, budget))
            if disc_amt <= ZERO:
                continue

            # Allocate discount down to exact paisa across eligible line items.
            if rule.scope == RuleScope.LINE_ITEM and self.config.stacking_mode == StackingMode.COMPOUND:
                # Compute per-line amounts first then reconcile via pro-rata if capped.
                raw_per_line: list[tuple[str, Decimal]] = []
                for lw in elig_lines:
                    _, line_raw = discount_for_lines(rule, [lw], use_remaining=True)
                    raw_per_line.append((lw.line_id, line_raw))
                raw_sum = sum_money(v for _, v in raw_per_line)
                if raw_sum == disc_amt:
                    allocations = {lid: val for lid, val in raw_per_line if val > ZERO}
                else:
                    allocations = {
                        k: v
                        for k, v in allocate_pro_rata(disc_amt, raw_per_line).items()
                        if v > ZERO
                    }
            else:
                weights = [(lw.line_id, lw.remaining_ex_tax) for lw in elig_lines]
                allocations = {
                    k: v for k, v in allocate_pro_rata(disc_amt, weights).items() if v > ZERO
                }

            actual_disc = sum_money(allocations.values())
            if actual_disc <= ZERO:
                continue

            for lw in lines:
                share = allocations.get(lw.line_id, ZERO)
                if share > ZERO:
                    lw.remaining_ex_tax = quantize_money(max(ZERO, lw.remaining_ex_tax - share))

            running_total_disc = quantize_money(running_total_disc + actual_disc)
            applied.append(
                AppliedAdjustment(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    rule_type="COUPON" if isinstance(rule, CouponRule) else "DISCOUNT",
                    coupon_code=rule.code if isinstance(rule, CouponRule) else None,
                    scope=rule.scope,
                    priority=rule.priority,
                    exclusivity_group=rule.exclusivity_group,
                    stackable=rule.stackable,
                    base_amount=base_amt,
                    discount_amount=actual_disc,
                    line_allocations=allocations,
                )
            )

        return running_total_disc, applied, lines

    def _select_stackable_plan(
        self,
        group_winners: list[DiscountRule],
        base_lines: list[LineWorkingState],
        rejected: list[RejectedRule],
    ) -> tuple[list[DiscountRule], Decimal, list[AppliedAdjustment], list[LineWorkingState]]:
        exclusive_rules = [r for r in group_winners if not r.stackable]
        stackable_rules = [r for r in group_winners if r.stackable]

        if not exclusive_rules:
            disc, applied, final_lines = self._simulate_plan(stackable_rules, base_lines)
            self._record_capped_rules(stackable_rules, applied, rejected)
            return stackable_rules, disc, applied, final_lines

        if self.config.conflict_strategy == ConflictStrategy.PRIORITY:
            first_rule = group_winners[0]
            if not first_rule.stackable:
                chosen = [first_rule]
                reason_msg = (
                    f"Blocked by higher-priority non-stackable rule {first_rule.id!r}."
                )
                for other in group_winners[1:]:
                    rejected.append(
                        RejectedRule(
                            rule_id=other.id,
                            rule_name=other.name,
                            rule_type="COUPON" if isinstance(other, CouponRule) else "DISCOUNT",
                            coupon_code=other.code if isinstance(other, CouponRule) else None,
                            reason_code="BLOCKED_BY_EXCLUSIVE_RULE",
                            reason=reason_msg,
                        )
                    )
                disc, applied, final_lines = self._simulate_plan(chosen, base_lines)
                return chosen, disc, applied, final_lines

            # A stackable rule has higher priority than the non-stackable rule(s),
            # so skip the later non-stackable rules.
            for excl in exclusive_rules:
                rejected.append(
                    RejectedRule(
                        rule_id=excl.id,
                        rule_name=excl.name,
                        rule_type="COUPON" if isinstance(excl, CouponRule) else "DISCOUNT",
                        coupon_code=excl.code if isinstance(excl, CouponRule) else None,
                        reason_code="NON_STACKABLE_SKIPPED",
                        reason="Cannot stack non-stackable rule with higher-priority stackable rules.",
                    )
                )
            disc, applied, final_lines = self._simulate_plan(stackable_rules, base_lines)
            self._record_capped_rules(stackable_rules, applied, rejected)
            return stackable_rules, disc, applied, final_lines

        # BEST_FOR_CUSTOMER: compare each standalone exclusive rule vs the full stackable plan.
        best_plan: tuple[Decimal, int, str, list[DiscountRule], list[AppliedAdjustment], list[LineWorkingState]]
        stack_disc, stack_applied, stack_lines = self._simulate_plan(stackable_rules, base_lines)
        stack_min_prio = min((r.priority for r in stackable_rules), default=999999)
        stack_first_id = stackable_rules[0].id if stackable_rules else ""
        best_plan = (stack_disc, -stack_min_prio, stack_first_id, stackable_rules, stack_applied, stack_lines)

        for excl in exclusive_rules:
            e_disc, e_applied, e_lines = self._simulate_plan([excl], base_lines)
            candidate_plan = (e_disc, -excl.priority, excl.id, [excl], e_applied, e_lines)
            if (candidate_plan[0], candidate_plan[1]) > (best_plan[0], best_plan[1]):
                best_plan = candidate_plan

        chosen_rules = best_plan[3]
        chosen_ids = {r.id for r in chosen_rules}
        for rule in group_winners:
            if rule.id not in chosen_ids:
                rejected.append(
                    RejectedRule(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        rule_type="COUPON" if isinstance(rule, CouponRule) else "DISCOUNT",
                        coupon_code=rule.code if isinstance(rule, CouponRule) else None,
                        reason_code="OUTBID_BY_BETTER_PLAN",
                        reason="Another mutually exclusive discount plan saved the student more.",
                    )
                )
        self._record_capped_rules(chosen_rules, best_plan[4], rejected)
        return chosen_rules, best_plan[0], best_plan[4], best_plan[5]

    @staticmethod
    def _record_capped_rules(
        planned: list[DiscountRule],
        applied: list[AppliedAdjustment],
        rejected: list[RejectedRule],
    ) -> None:
        applied_ids = {a.rule_id for a in applied}
        for rule in planned:
            if rule.id not in applied_ids:
                rejected.append(
                    RejectedRule(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        rule_type="COUPON" if isinstance(rule, CouponRule) else "DISCOUNT",
                        coupon_code=rule.code if isinstance(rule, CouponRule) else None,
                        reason_code="GLOBAL_DISCOUNT_CAP_REACHED",
                        reason="Skipped because maximum allowed discount cap was reached.",
                    )
                )

    def quote(
        self,
        cart: Cart,
        *,
        strict_coupons: bool = False,
        quote_id: str | None = None,
    ) -> PriceQuote:
        """Compute a complete, exact, deterministic PriceQuote for the given cart."""
        quoted_at = ensure_utc(cart.quoted_at)
        base_lines = self._build_working_lines(cart)

        candidates, rejected = self._gather_candidates(
            cart, base_lines, quoted_at, strict_coupons=strict_coupons
        )
        group_winners = self._resolve_exclusivity_groups(candidates, base_lines, rejected)
        _, total_discount, applied_adjustments, final_lines = self._select_stackable_plan(
            group_winners, base_lines, rejected
        )

        is_intra_state = cart.billing_state.strip().upper() == self.config.institute_state.upper()
        breakdowns: list[LineItemBreakdown] = []

        for lw in final_lines:
            line_discount = quantize_money(lw.gross_ex_tax - lw.remaining_ex_tax)
            taxable_value = lw.remaining_ex_tax
            post_unit_price = quantize_money(taxable_value / Decimal(lw.item.quantity))
            slab = select_gst_slab(self.config, lw.item, post_unit_price, post_discount=True)

            tax_total = quantize_money((taxable_value * slab.rate_percent) / HUNDRED)
            if is_intra_state:
                cgst, sgst = split_gst_half(tax_total)
                igst = ZERO
            else:
                cgst = ZERO
                sgst = ZERO
                igst = tax_total

            breakdowns.append(
                LineItemBreakdown(
                    line_id=lw.line_id,
                    item_id=lw.item.item_id,
                    name=lw.item.name,
                    exam=lw.item.exam,
                    course_type=lw.item.course_type,
                    category=lw.item.category,
                    quantity=lw.item.quantity,
                    unit_price_input=to_money(lw.item.unit_price),
                    tax_inclusive=lw.item.tax_inclusive,
                    gross_ex_tax=lw.gross_ex_tax,
                    discount_total=line_discount,
                    taxable_value=taxable_value,
                    gst_slab_id=slab.id,
                    hsn_sac=slab.hsn_sac,
                    gst_rate_percent=slab.rate_percent,
                    cgst_amount=cgst,
                    sgst_amount=sgst,
                    igst_amount=igst,
                    tax_total=tax_total,
                    line_total=quantize_money(taxable_value + tax_total),
                )
            )

        subtotal_ex_tax = sum_money(b.gross_ex_tax for b in breakdowns)
        taxable_total = sum_money(b.taxable_value for b in breakdowns)
        total_cgst = sum_money(b.cgst_amount for b in breakdowns)
        total_sgst = sum_money(b.sgst_amount for b in breakdowns)
        total_igst = sum_money(b.igst_amount for b in breakdowns)
        total_tax = sum_money(b.tax_total for b in breakdowns)
        exact_grand = quantize_money(taxable_total + total_tax)

        if self.config.round_final_to_rupee:
            grand_total, round_off = round_to_rupee(exact_grand)
        else:
            grand_total = exact_grand
            round_off = ZERO

        return PriceQuote(
            quote_id=quote_id or f"QT-{uuid.uuid4().hex[:12].upper()}",
            quoted_at=quoted_at,
            currency=self.config.currency,
            institute_state=self.config.institute_state,
            billing_state=cart.billing_state.strip().upper(),
            is_intra_state=is_intra_state,
            stacking_mode=self.config.stacking_mode,
            conflict_strategy=self.config.conflict_strategy,
            config_checksum=self.config.source_checksum,
            subtotal_ex_tax=subtotal_ex_tax,
            total_discount=total_discount,
            taxable_value=taxable_total,
            total_cgst=total_cgst,
            total_sgst=total_sgst,
            total_igst=total_igst,
            total_tax=total_tax,
            round_off=round_off,
            grand_total=grand_total,
            line_items=tuple(breakdowns),
            applied_adjustments=tuple(applied_adjustments),
            rejected_rules=tuple(rejected),
        )

    def quote_and_record(
        self,
        cart: Cart,
        *,
        actor: str = "pricing_engine",
        strict_coupons: bool = False,
        quote_id: str | None = None,
    ) -> PriceQuote:
        """Compute a quote and persist it in the configured 7-year RetentionStore."""
        quote = self.quote(cart, strict_coupons=strict_coupons, quote_id=quote_id)
        if self.retention_store is not None:
            self.retention_store.record_quote(quote, actor=actor)
        return quote
