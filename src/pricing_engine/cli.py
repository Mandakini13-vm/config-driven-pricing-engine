"""Command-line interface for validating pricing configs and generating quotes."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .config_loader import load_config
from .engine import PricingEngine
from .exceptions import PricingEngineError
from .models import Cart, CartItem, StudentProfile
from .money import format_inr, to_money


def _load_cart_json(path: str | Path) -> Cart:
    data = json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal)
    items = tuple(
        CartItem(
            item_id=str(raw["item_id"]),
            name=str(raw["name"]),
            exam=str(raw["exam"]).upper(),
            course_type=str(raw["course_type"]),
            category=str(raw["category"]),
            unit_price=to_money(raw["unit_price"], field_name="unit_price"),
            quantity=int(raw.get("quantity", 1)),
            tax_inclusive=bool(raw.get("tax_inclusive", False)),
            gst_slab_id=raw.get("gst_slab_id"),
        )
        for raw in data["items"]
    )
    student_raw = data.get("student", {})
    student = StudentProfile(
        student_id=str(student_raw.get("student_id", "STU-ANON")),
        segments=frozenset(student_raw.get("segments", [])),
        is_first_time_buyer=bool(student_raw.get("is_first_time_buyer", False)),
        coupon_usage_counts={
            k.upper(): int(v) for k, v in student_raw.get("coupon_usage_counts", {}).items()
        },
    )
    quoted_at_raw = data.get("quoted_at")
    quoted_at = (
        datetime.fromisoformat(quoted_at_raw.replace("Z", "+00:00"))
        if quoted_at_raw
        else datetime.now(timezone.utc)
    )
    return Cart(
        items=items,
        student=student,
        billing_state=str(data.get("billing_state", "KA")).upper(),
        payment_mode=str(data.get("payment_mode", "UPI")).upper(),
        requested_coupons=tuple(data.get("coupons", [])),
        quoted_at=quoted_at,
        global_coupon_usage={
            k.upper(): int(v) for k, v in data.get("global_coupon_usage", {}).items()
        },
    )


def _format_quote_human(quote) -> str:
    lines = [
        f"Quote ID: {quote.quote_id} | Config SHA: {quote.config_checksum}",
        f"Supply: {'Intra-state (CGST+SGST)' if quote.is_intra_state else 'Inter-state (IGST)'} "
        f"({quote.institute_state} -> {quote.billing_state})",
        f"Strategy: {quote.stacking_mode.value} stacking / {quote.conflict_strategy.value} conflict resolution",
        "-" * 72,
    ]
    for li in quote.line_items:
        lines.append(
            f"  [{li.line_id}] {li.name} (x{li.quantity}, {li.gst_rate_percent}% GST) | "
            f"Gross {format_inr(li.gross_ex_tax)} - Disc {format_inr(li.discount_total)} = "
            f"Taxable {format_inr(li.taxable_value)} + Tax {format_inr(li.tax_total)} = "
            f"{format_inr(li.line_total)}"
        )
    if quote.applied_adjustments:
        lines.append("-" * 72)
        lines.append("Applied Rules:")
        for adj in quote.applied_adjustments:
            label = f"{adj.rule_id} [{adj.coupon_code}]" if adj.coupon_code else adj.rule_id
            lines.append(
                f"  - P{adj.priority:<3} {label}: -{format_inr(adj.discount_amount)} ({adj.rule_name})"
            )
    if quote.rejected_rules:
        lines.append("-" * 72)
        lines.append("Skipped / Rejected Rules:")
        for rej in quote.rejected_rules:
            lines.append(f"  - {rej.rule_id}: [{rej.reason_code}] {rej.reason}")
    lines.extend(
        [
            "-" * 72,
            f"Subtotal (ex-tax): {format_inr(quote.subtotal_ex_tax)}",
            f"Total Discount   : -{format_inr(quote.total_discount)}",
            f"Taxable Value    : {format_inr(quote.taxable_value)}",
            f"CGST / SGST / IGST: {format_inr(quote.total_cgst)} / {format_inr(quote.total_sgst)} / {format_inr(quote.total_igst)}",
            f"Total Tax        : {format_inr(quote.total_tax)}",
            f"Round-off        : {format_inr(quote.round_off)}",
            f"GRAND TOTAL      : {format_inr(quote.grand_total)}",
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edtech-pricing",
        description="Config-driven EdTech Pricing Engine CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    validate_p = sub.add_parser("validate-config", help="Validate a YAML/JSON pricing rules file.")
    validate_p.add_argument("--config", required=True, help="Path to JSON/YAML config file.")

    quote_p = sub.add_parser("quote", help="Compute a price quote from config and cart JSON.")
    quote_p.add_argument("--config", required=True, help="Path to JSON/YAML config file.")
    quote_p.add_argument("--cart", required=True, help="Path to cart JSON file.")
    quote_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    quote_p.add_argument("--strict-coupons", action="store_true", help="Fail on invalid coupons.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-config":
            cfg = load_config(args.config)
            print(
                f"OK: {args.config} | schema={cfg.schema_version} | checksum={cfg.source_checksum} | "
                f"slabs={len(cfg.gst_slabs)} | discounts={len(cfg.discount_rules)} | "
                f"coupons={len(cfg.coupon_rules)}"
            )
            return 0
        if args.command == "quote":
            cfg = load_config(args.config)
            cart = _load_cart_json(args.cart)
            engine = PricingEngine(cfg)
            quote = engine.quote(cart, strict_coupons=args.strict_coupons)
            if args.as_json:
                print(json.dumps(quote.to_dict(), indent=2))
            else:
                print(_format_quote_human(quote))
            return 0
    except PricingEngineError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0
