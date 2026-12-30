"""Strict JSON/YAML configuration loader with zero floating-point conversion."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from .exceptions import ConfigValidationError, InvalidMoneyError
from .models import (
    ConflictStrategy,
    CouponRule,
    DiscountKind,
    DiscountRule,
    DiscountTier,
    GstSlab,
    PricingConfig,
    RuleConditions,
    RuleScope,
    StackingMode,
)
from .money import HUNDRED, ZERO, to_decimal, to_money


class _DecimalSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that parses numeric decimals directly into Decimal."""


def _construct_decimal(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> Decimal:
    value = loader.construct_scalar(node)
    return Decimal(str(value).replace("_", ""))


_DecimalSafeLoader.add_constructor("tag:yaml.org,2002:float", _construct_decimal)


def _parse_datetime(raw: Any, field_name: str) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str):
        raise ConfigValidationError(f"{field_name}: expected ISO-8601 datetime string.")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ConfigValidationError(f"{field_name}: invalid ISO-8601 datetime {raw!r}.") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_money_opt(raw: Any, field_name: str) -> Decimal | None:
    if raw is None:
        return None
    try:
        dec = to_money(raw, field_name=field_name)
    except InvalidMoneyError as exc:
        raise ConfigValidationError(str(exc)) from exc
    if dec < ZERO:
        raise ConfigValidationError(f"{field_name}: must be >= 0, got {dec}.")
    return dec


def _parse_decimal_opt(raw: Any, field_name: str) -> Decimal | None:
    if raw is None:
        return None
    try:
        return to_decimal(raw, field_name=field_name)
    except InvalidMoneyError as exc:
        raise ConfigValidationError(str(exc)) from exc


def _parse_enum(enum_cls: type, raw: Any, field_name: str) -> Any:
    if not isinstance(raw, str):
        raise ConfigValidationError(f"{field_name}: expected string enum value.")
    normalized = raw.strip().upper()
    try:
        return enum_cls(normalized)
    except ValueError as exc:
        allowed = ", ".join(e.value for e in enum_cls)
        raise ConfigValidationError(
            f"{field_name}: invalid value {raw!r}; expected one of [{allowed}]."
        ) from exc


def _parse_str_set(raw: Any, field_name: str, *, upper: bool = False) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ConfigValidationError(f"{field_name}: expected list of strings.")
    if upper:
        return frozenset(v.strip().upper() for v in raw if v.strip())
    return frozenset(v.strip() for v in raw if v.strip())


def _parse_non_negative_int(raw: Any, field_name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigValidationError(f"{field_name}: expected integer.")
    if raw < 0:
        raise ConfigValidationError(f"{field_name}: must be >= 0, got {raw}.")
    return raw


def _parse_conditions(raw: Any, prefix: str) -> RuleConditions:
    if raw is None:
        return RuleConditions()
    if not isinstance(raw, dict):
        raise ConfigValidationError(f"{prefix}.conditions: expected mapping.")
    valid_from = _parse_datetime(raw.get("valid_from"), f"{prefix}.conditions.valid_from")
    valid_until = _parse_datetime(raw.get("valid_until"), f"{prefix}.conditions.valid_until")
    if valid_from and valid_until and valid_from > valid_until:
        raise ConfigValidationError(
            f"{prefix}.conditions: valid_from ({valid_from.isoformat()}) cannot be after "
            f"valid_until ({valid_until.isoformat()})."
        )
    first_time_raw = raw.get("first_time_buyer")
    if first_time_raw is not None and not isinstance(first_time_raw, bool):
        raise ConfigValidationError(f"{prefix}.conditions.first_time_buyer: expected boolean.")
    return RuleConditions(
        exams=_parse_str_set(raw.get("exams"), f"{prefix}.conditions.exams", upper=True),
        course_types=_parse_str_set(raw.get("course_types"), f"{prefix}.conditions.course_types"),
        categories=_parse_str_set(raw.get("categories"), f"{prefix}.conditions.categories"),
        item_ids=_parse_str_set(raw.get("item_ids"), f"{prefix}.conditions.item_ids"),
        student_segments=_parse_str_set(
            raw.get("student_segments"), f"{prefix}.conditions.student_segments"
        ),
        payment_modes=_parse_str_set(
            raw.get("payment_modes"), f"{prefix}.conditions.payment_modes", upper=True
        ),
        min_cart_subtotal=_parse_money_opt(
            raw.get("min_cart_subtotal"), f"{prefix}.conditions.min_cart_subtotal"
        ),
        min_items=_parse_non_negative_int(raw.get("min_items"), f"{prefix}.conditions.min_items"),
        min_unit_price=_parse_money_opt(
            raw.get("min_unit_price"), f"{prefix}.conditions.min_unit_price"
        ),
        first_time_buyer=first_time_raw,
        valid_from=valid_from,
        valid_until=valid_until,
    )


def _parse_gst_slab(raw: Any, idx: int) -> GstSlab:
    prefix = f"gst_slabs[{idx}]"
    if not isinstance(raw, dict):
        raise ConfigValidationError(f"{prefix}: expected mapping.")
    slab_id = str(raw.get("id", "")).strip()
    name = str(raw.get("name", "")).strip()
    hsn_sac = str(raw.get("hsn_sac", "")).strip()
    if not slab_id or not name:
        raise ConfigValidationError(f"{prefix}: 'id' and 'name' are required.")
    rate = _parse_decimal_opt(raw.get("rate_percent"), f"{prefix}.rate_percent")
    if rate is None:
        raise ConfigValidationError(f"{prefix}.rate_percent: required.")
    if rate < ZERO or rate > HUNDRED:
        raise ConfigValidationError(
            f"{prefix}.rate_percent: must be between 0 and 100, got {rate}."
        )
    min_price = _parse_money_opt(raw.get("min_unit_price"), f"{prefix}.min_unit_price")
    max_price = _parse_money_opt(raw.get("max_unit_price"), f"{prefix}.max_unit_price")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ConfigValidationError(f"{prefix}: min_unit_price cannot exceed max_unit_price.")
    eval_after = raw.get("evaluate_on_discounted_price", False)
    if not isinstance(eval_after, bool):
        raise ConfigValidationError(f"{prefix}.evaluate_on_discounted_price: expected boolean.")
    return GstSlab(
        id=slab_id,
        name=name,
        hsn_sac=hsn_sac,
        rate_percent=rate,
        categories=_parse_str_set(raw.get("categories"), f"{prefix}.categories"),
        min_unit_price=min_price,
        max_unit_price=max_price,
        evaluate_on_discounted_price=eval_after,
    )


def _parse_tiers(raw: Any, prefix: str) -> tuple[DiscountTier, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigValidationError(f"{prefix}.tiers: TIERED rule must define non-empty tiers list.")
    tiers: list[DiscountTier] = []
    for t_idx, item in enumerate(raw):
        t_prefix = f"{prefix}.tiers[{t_idx}]"
        if not isinstance(item, dict):
            raise ConfigValidationError(f"{t_prefix}: expected mapping.")
        min_amt = _parse_money_opt(item.get("min_amount"), f"{t_prefix}.min_amount")
        if min_amt is None:
            raise ConfigValidationError(f"{t_prefix}.min_amount: required.")
        kind = _parse_enum(DiscountKind, item.get("kind"), f"{t_prefix}.kind")
        if kind == DiscountKind.TIERED:
            raise ConfigValidationError(f"{t_prefix}.kind: nested TIERED is not allowed.")
        val = _parse_decimal_opt(item.get("value"), f"{t_prefix}.value")
        if val is None or val < ZERO:
            raise ConfigValidationError(f"{t_prefix}.value: must be >= 0.")
        if kind == DiscountKind.PERCENT and val > HUNDRED:
            raise ConfigValidationError(f"{t_prefix}.value: percentage must be <= 100.")
        tiers.append(DiscountTier(min_amount=min_amt, kind=kind, value=val))
    tiers.sort(key=lambda t: t.min_amount)
    return tuple(tiers)


def _parse_rule_fields(raw: dict[str, Any], prefix: str) -> dict[str, Any]:
    rule_id = str(raw.get("id", "")).strip()
    name = str(raw.get("name", "")).strip()
    if not rule_id or not name:
        raise ConfigValidationError(f"{prefix}: 'id' and 'name' are required.")
    kind = _parse_enum(DiscountKind, raw.get("kind"), f"{prefix}.kind")
    scope = _parse_enum(RuleScope, raw.get("scope", "CART"), f"{prefix}.scope")
    priority = raw.get("priority", 100)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ConfigValidationError(f"{prefix}.priority: expected integer.")

    value: Decimal | None = None
    tiers: tuple[DiscountTier, ...] = ()
    if kind == DiscountKind.TIERED:
        tiers = _parse_tiers(raw.get("tiers"), prefix)
    else:
        value = _parse_decimal_opt(raw.get("value"), f"{prefix}.value")
        if value is None:
            raise ConfigValidationError(f"{prefix}.value: required for {kind.value} rule.")
        if value < ZERO:
            raise ConfigValidationError(f"{prefix}.value: must be >= 0, got {value}.")
        if kind == DiscountKind.PERCENT and value > HUNDRED:
            raise ConfigValidationError(
                f"{prefix}.value: percentage must be between 0 and 100, got {value}."
            )

    stackable = raw.get("stackable", True)
    if not isinstance(stackable, bool):
        raise ConfigValidationError(f"{prefix}.stackable: expected boolean.")
    active = raw.get("active", True)
    if not isinstance(active, bool):
        raise ConfigValidationError(f"{prefix}.active: expected boolean.")
    excl_raw = raw.get("exclusivity_group")
    exclusivity_group = str(excl_raw).strip() if excl_raw is not None and str(excl_raw).strip() else None

    return {
        "id": rule_id,
        "name": name,
        "kind": kind,
        "scope": scope,
        "priority": priority,
        "value": value,
        "tiers": tiers,
        "stackable": stackable,
        "exclusivity_group": exclusivity_group,
        "max_discount": _parse_money_opt(raw.get("max_discount"), f"{prefix}.max_discount"),
        "conditions": _parse_conditions(raw.get("conditions"), prefix),
        "active": active,
    }


def parse_config_dict(data: dict[str, Any], *, raw_bytes: bytes | None = None) -> PricingConfig:
    """Validate and construct a PricingConfig from a parsed dictionary."""
    if not isinstance(data, dict):
        raise ConfigValidationError("Root pricing configuration must be a mapping/object.")

    schema_version = str(data.get("schema_version", "")).strip()
    if not schema_version:
        raise ConfigValidationError("schema_version is required.")

    currency = str(data.get("currency", "INR")).strip().upper()
    institute_state = str(data.get("institute_state", "")).strip().upper()
    if not institute_state:
        raise ConfigValidationError("institute_state is required.")

    stacking_mode = _parse_enum(StackingMode, data.get("stacking_mode", "COMPOUND"), "stacking_mode")
    conflict_strategy = _parse_enum(
        ConflictStrategy, data.get("conflict_strategy", "PRIORITY"), "conflict_strategy"
    )
    round_final = data.get("round_final_to_rupee", False)
    if not isinstance(round_final, bool):
        raise ConfigValidationError("round_final_to_rupee: expected boolean.")

    max_pct = _parse_decimal_opt(data.get("max_total_discount_percent"), "max_total_discount_percent")
    if max_pct is not None and (max_pct < ZERO or max_pct > HUNDRED):
        raise ConfigValidationError("max_total_discount_percent: must be between 0 and 100.")
    max_amt = _parse_money_opt(data.get("max_total_discount_amount"), "max_total_discount_amount")

    slabs_raw = data.get("gst_slabs")
    if not isinstance(slabs_raw, list) or not slabs_raw:
        raise ConfigValidationError("gst_slabs must be a non-empty list.")
    slabs: list[GstSlab] = []
    seen_slab_ids: set[str] = set()
    for idx, item in enumerate(slabs_raw):
        slab = _parse_gst_slab(item, idx)
        if slab.id in seen_slab_ids:
            raise ConfigValidationError(f"Duplicate GST slab id: {slab.id!r}.")
        seen_slab_ids.add(slab.id)
        slabs.append(slab)

    default_slab_id = str(data.get("default_gst_slab_id", "")).strip()
    if not default_slab_id or default_slab_id not in seen_slab_ids:
        raise ConfigValidationError(
            f"default_gst_slab_id {default_slab_id!r} must reference a defined gst_slabs id."
        )

    seen_rule_ids: set[str] = set()
    discounts_raw = data.get("discount_rules", [])
    if not isinstance(discounts_raw, list):
        raise ConfigValidationError("discount_rules must be a list.")
    discount_rules: list[DiscountRule] = []
    for idx, item in enumerate(discounts_raw):
        if not isinstance(item, dict):
            raise ConfigValidationError(f"discount_rules[{idx}]: expected mapping.")
        fields = _parse_rule_fields(item, f"discount_rules[{idx}]")
        if fields["id"] in seen_rule_ids:
            raise ConfigValidationError(f"Duplicate rule id: {fields['id']!r}.")
        seen_rule_ids.add(fields["id"])
        discount_rules.append(DiscountRule(**fields))

    coupons_raw = data.get("coupon_rules", [])
    if not isinstance(coupons_raw, list):
        raise ConfigValidationError("coupon_rules must be a list.")
    coupon_rules: list[CouponRule] = []
    seen_codes: set[str] = set()
    for idx, item in enumerate(coupons_raw):
        prefix = f"coupon_rules[{idx}]"
        if not isinstance(item, dict):
            raise ConfigValidationError(f"{prefix}: expected mapping.")
        fields = _parse_rule_fields(item, prefix)
        if fields["id"] in seen_rule_ids:
            raise ConfigValidationError(f"Duplicate rule id: {fields['id']!r}.")
        code = str(item.get("code", "")).strip().upper()
        if not code:
            raise ConfigValidationError(f"{prefix}.code: coupon code is required.")
        if code in seen_codes:
            raise ConfigValidationError(f"Duplicate coupon code: {code!r}.")
        seen_rule_ids.add(fields["id"])
        seen_codes.add(code)
        coupon_rules.append(
            CouponRule(
                **fields,
                code=code,
                usage_limit_global=_parse_non_negative_int(
                    item.get("usage_limit_global"), f"{prefix}.usage_limit_global"
                ),
                usage_limit_per_student=_parse_non_negative_int(
                    item.get("usage_limit_per_student"), f"{prefix}.usage_limit_per_student"
                ),
            )
        )

    if raw_bytes is None:
        canonical = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
        checksum = hashlib.sha256(canonical).hexdigest()[:16]
    else:
        checksum = hashlib.sha256(raw_bytes).hexdigest()[:16]

    return PricingConfig(
        schema_version=schema_version,
        currency=currency,
        institute_state=institute_state,
        stacking_mode=stacking_mode,
        conflict_strategy=conflict_strategy,
        round_final_to_rupee=round_final,
        default_gst_slab_id=default_slab_id,
        gst_slabs=tuple(slabs),
        discount_rules=tuple(discount_rules),
        coupon_rules=tuple(coupon_rules),
        max_total_discount_percent=max_pct,
        max_total_discount_amount=max_amt,
        source_checksum=checksum,
    )


def load_config(path: str | Path) -> PricingConfig:
    """Load and validate a JSON or YAML pricing configuration file.

    Preserves decimal precision by parsing JSON floats and YAML floats directly
    as decimal.Decimal (never IEEE-754 binary float).
    """
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigValidationError(f"Config file not found: {file_path}")

    raw_bytes = file_path.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    suffix = file_path.suffix.lower()

    if suffix == ".json":
        try:
            data = json.loads(raw_text, parse_float=Decimal)
        except json.JSONDecodeError as exc:
            raise ConfigValidationError(f"Invalid JSON in {file_path}: {exc}") from exc
    elif suffix in {".yaml", ".yml"}:
        try:
            data = yaml.load(raw_text, Loader=_DecimalSafeLoader)
        except yaml.YAMLError as exc:
            raise ConfigValidationError(f"Invalid YAML in {file_path}: {exc}") from exc
    else:
        raise ConfigValidationError(
            f"Unsupported config file extension {suffix!r}; expected .json, .yaml, or .yml."
        )

    return parse_config_dict(data, raw_bytes=raw_bytes)
