# Design Note — Config-Driven EdTech Pricing Engine

## 1. Purpose & Scope

This pricing engine calculates checkout quotes for an Indian online coaching institute offering competitive exam programs (JEE, NEET, UPSC, CAT, GATE, mock test series, hybrid kits, and printed study books). Every business rule — **GST slabs, automatic promotional discounts, tiered offers, coupon rules, stacking mode, exclusivity groups, and global caps** — lives in a declarative JSON or YAML file. Adding or modifying rules requires **no code changes**.

In addition, all persisted pricing entities (rules, coupons, issued quotes, and audit events) obey a **7-year retention constraint**: hard deletes are strictly prohibited; only audited soft deletes with a verified restore path are allowed.

---

## 2. Data Model

All monetary fields use `decimal.Decimal` quantized to 2 decimal places (`0.01`, INR paisa) with `ROUND_HALF_UP`. Raw Python `float` inputs are rejected at the boundary.

```mermaid
erDiagram
    PricingConfig ||--o{ GstSlab : defines
    PricingConfig ||--o{ DiscountRule : defines
    PricingConfig ||--o{ CouponRule : defines
    Cart ||--|{ CartItem : contains
    Cart ||--|| StudentProfile : belongs_to
    PriceQuote ||--|{ LineItemBreakdown : breaks_down
    PriceQuote ||--o{ AppliedAdjustment : records
    PriceQuote ||--o{ RejectedRule : explains
    RetentionRecord ||--o{ AuditEvent : tracks
```

### Core Value Objects
- **`PricingConfig`**: `schema_version`, `currency` (`INR`), `stacking_mode` (`COMPOUND` | `ADDITIVE`), `conflict_strategy` (`PRIORITY` | `BEST_FOR_CUSTOMER`), `institute_state` (for CGST/SGST vs IGST), `round_final_to_rupee` (bool), `max_total_discount_percent`, `max_total_discount_amount`, `gst_slabs`, `discount_rules`, `coupon_rules`.
- **`GstSlab`**: `id`, `name`, `hsn_sac`, `rate_percent` (0–100), `category_tags` (`printed_books`, `ebooks`, `online_coaching`, `hybrid_kit`, etc.), optional `min_unit_price` / `max_unit_price` threshold brackets.
- **`DiscountRule` / `CouponRule`**: `id`, `name`, `kind` (`PERCENT`, `FLAT`, `TIERED`), `value` / `tiers`, `scope` (`CART` | `LINE_ITEM`), `priority` (int, lower runs first), `stackable` (bool), `exclusivity_group` (optional str), `max_discount` cap, `valid_from` / `valid_until` (timezone-aware ISO-8601), `conditions` (exams, course types, item IDs, student segments, payment modes, min subtotal, min quantity, first-time buyer, usage limits). Coupons add `code` (normalized uppercase).
- **`Cart` & `CartItem`**: Line items with `item_id`, `name`, `exam`, `course_type`, `category`, `quantity`, `unit_price`, `tax_inclusive` flag, optional explicit `gst_slab_id`; plus `student` profile, `requested_coupons`, `billing_state`, `payment_mode`, and `quoted_at` timestamp.
- **`PriceQuote`**: Immutable invoice breakdown containing `subtotal_ex_tax`, `total_discount`, `taxable_value`, `total_cgst`, `total_sgst`, `total_igst`, `total_tax`, `round_off`, `grand_total`, per-line breakdowns, applied discounts, rejected rules/coupons with structured reasons, config checksum, and retention metadata.
- **`RetentionRecord` & `AuditEvent`**: Metadata envelope (`is_deleted`, `deleted_at`, `deleted_by`, `delete_reason`, `retention_until`, `restored_at`, `restored_by`) plus append-only SHA-256 hash-chained audit events (`CREATE`, `UPDATE`, `SOFT_DELETE`, `RESTORE`, `QUOTE_ISSUED`, `COUPON_REDEEMED`).

---

## 3. Key Algorithms

### 3.1 Exact Money Arithmetic
1. Reject `float` and `bool` inputs in `to_money()` and `to_decimal()`.
2. Parse JSON configs with `json.loads(..., parse_float=Decimal)` and YAML configs with a custom `DecimalSafeLoader` so decimal literals never touch IEEE-754 binary floats.
3. Quantize intermediate monetary adjustments to paisa (`0.01`) using `ROUND_HALF_UP`.

### 3.2 Deterministic Rule Evaluation Pipeline
1. **Validate** cart items, timestamps, and active (non-soft-deleted) rules from the config or retention store.
2. **Normalize tax-exclusive base prices**: if a line item is marked `tax_inclusive: true`, resolve its initial GST slab and extract exact taxable base using `base = gross / (1 + rate / 100)`, reconciling rounding residual to `gross`.
3. **Evaluate eligibility**: filter automatic discounts and requested coupons against date windows, exam/course/category scopes, payment modes, student segments, min subtotal/qty, first-time buyer flag, and global/per-student usage limits. Record structured rejection reasons for auditability.
4. **Resolve priority & exclusivity**:
   - Sort candidates by `(priority ASC, id ASC)`.
   - Within each `exclusivity_group`, keep only the winner according to `conflict_strategy`:
     - `PRIORITY`: first rule by `(priority, id)`.
     - `BEST_FOR_CUSTOMER`: candidate yielding the largest rupee discount (tie-break by `(priority, id)`).
   - Handle `stackable: false` (exclusive) rules:
     - Under `PRIORITY`: if the highest-priority rule is non-stackable, it blocks all remaining rules; if a stackable rule ran first, a later non-stackable rule cannot combine with it and is skipped.
     - Under `BEST_FOR_CUSTOMER`: compare the best standalone non-stackable rule against the full stack of stackable rules and pick whichever saves the student more.
5. **Apply stacked discounts**:
   - `COMPOUND` mode: each rule computes against the running remaining eligible base.
   - `ADDITIVE` mode: each rule computes against the original eligible base.
   - Enforce per-rule `max_discount`, global `max_total_discount_percent`, global `max_total_discount_amount`, and floor at `₹0.00`.
6. **Pro-rata allocation (Hamilton / Largest Remainder Method)**:
   - For cart-level discounts across mixed GST slabs, distribute total discount paisa proportionally to each eligible line item's remaining taxable value.
   - Floor each share to integer paisa, then distribute leftover paisa one-by-one to items with the largest fractional remainders (tie-break by `line_id` for determinism).
   - Guarantee: `sum(item_discount_i) == cart_discount` strictly to `₹0.01`.
7. **Post-discount GST calculation & split**:
   - Optionally re-evaluate threshold-based GST slabs using post-discount unit price.
   - Compute `tax = round_half_up(taxable_value * rate / 100)` per line item.
   - Intra-state (`billing_state == institute_state`): split `CGST = round_half_up(tax / 2)` and `SGST = tax - CGST` so `CGST + SGST == tax` even on odd paisa (e.g., `₹0.01` → `₹0.01 + ₹0.00` or `₹0.03` → `₹0.02 + ₹0.01`).
   - Inter-state (`billing_state != institute_state`): `IGST = tax`, `CGST = SGST = ₹0.00`.
8. **Invoice total & optional round-off**:
   - Sum line taxable values + total GST, optionally apply Indian whole-rupee invoice `round_off` (`ROUND_HALF_UP`).

### 3.3 7-Year Soft-Delete Retention & Restore
- **Storage**: SQLite (`RetentionStore`) with tables `rules`, `coupons`, `quotes`, and `audit_events`.
- **Database-level guardrail**: SQLite `BEFORE DELETE` triggers on every table `RAISE(ABORT, ...)` so even accidental raw SQL `DELETE` statements are blocked.
- **Retention horizon**: `retention_until = created_at + 7 calendar years` (handling leap day Feb 29 → Feb 28 safely).
- **Soft-delete lifecycle**: `soft_delete()` marks `is_deleted = 1`, records `deleted_at`, `deleted_by`, `delete_reason`, and appends a hash-chained `SOFT_DELETE` audit event. Active queries and the pricing engine exclude soft-deleted rules/coupons by default.
- **Restore path**: `restore()` validates the record exists and is currently soft-deleted, flips `is_deleted = 0`, records `restored_at`/`restored_by`/`restore_reason`, and appends a `RESTORE` audit event.
- **Tamper-evident audit chain**: each event stores `prev_hash` and `event_hash = SHA-256(prev_hash || canonical_json(payload))`.

---

## 4. Key Edge Cases

| Edge Case | Handling |
|---|---|
| `0.1 + 0.2`, `19.99 * 3`, `100 / 3` | Exact `Decimal` math; raw `float` raises `InvalidMoneyError`. |
| Repeating decimals on GST / pro-rata split | `ROUND_HALF_UP` + largest-remainder reconciliation guarantees exact totals. |
| Odd-paisa CGST/SGST split (e.g., `₹0.05` GST) | `CGST = round_half_up(0.025) = ₹0.03`, `SGST = ₹0.02`; sum equals `₹0.05`. |
| Stacked discounts exceeding 100% | Capped by global max discount limits and floored at `₹0.00` (no negative invoice). |
| Mixed GST cart (0% books + 18% online coaching) | Cart discount allocated pro-rata before GST so tax is never over- or under-charged. |
| Discount boundary (`₹19,999.99` vs `₹20,000.00`) | Strict exact `Decimal` comparison on `min_cart_subtotal`. |
| Threshold GST slab drop after discount | Re-evaluates slab on post-discount unit price when `evaluate_on_discounted_price: true`. |
| Exclusive rule vs higher/lower priority rules | Deterministic under both `PRIORITY` and `BEST_FOR_CUSTOMER` strategies. |
| Multiple coupons in same exclusivity group | Only winning coupon applies; loser recorded in `rejected_rules`. |
| Soft-deleted coupon or rule | Rejected at checkout immediately; accepted again once restored. |
| Double soft-delete or restore of active record | Raises explicit `RecordAlreadyDeletedError` / `RecordNotDeletedError`. |
| Leap-day creation (`2024-02-29`) | `+7 years` clamps cleanly to `2031-02-28` without crashing. |
| Direct SQL `DELETE` attempt | Blocked by SQLite `BEFORE DELETE` trigger. |
| Duplicate rule IDs / bad dates / invalid rates in YAML | Rejected eagerly in `config_loader.py` with clear contextual error messages. |
