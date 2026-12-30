"""Tests for JSON/YAML config loading, schema validation, and zero-code extensibility."""

from decimal import Decimal
from pathlib import Path

import pytest

from pricing_engine import (
    Cart,
    CartItem,
    ConfigValidationError,
    PricingEngine,
    StudentProfile,
    load_config,
    parse_config_dict,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_loads_both_yaml_and_json_sample_configs():
    yaml_cfg = load_config(REPO_ROOT / "config" / "pricing_rules.yaml")
    json_cfg = load_config(REPO_ROOT / "config" / "pricing_rules.json")
    assert yaml_cfg.currency == "INR"
    assert len(yaml_cfg.gst_slabs) >= 4
    assert json_cfg.currency == "INR"
    assert len(json_cfg.coupon_rules) == 1
    assert json_cfg.source_checksum


def test_yaml_unquoted_decimal_parsed_without_float(tmp_path):
    cfg_file = tmp_path / "rules.yaml"
    cfg_file.write_text(
        """
schema_version: "1.0"
institute_state: "KA"
default_gst_slab_id: "g_custom"
gst_slabs:
  - id: "g_custom"
    name: "Special Slab"
    hsn_sac: "999293"
    rate_percent: 12.5
discount_rules:
  - id: "tiny_flat"
    name: "Exact paisa discount"
    kind: "FLAT"
    value: 19.99
    priority: 10
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.gst_slabs[0].rate_percent == Decimal("12.5")
    assert cfg.discount_rules[0].value == Decimal("19.99")
    assert isinstance(cfg.discount_rules[0].value, Decimal)


def test_zero_code_change_new_exam_slab_and_coupon_via_yaml(tmp_path):
    cfg_file = tmp_path / "clat_rules.yaml"
    cfg_file.write_text(
        """
schema_version: "1.0"
institute_state: "DL"
default_gst_slab_id: "g18"
gst_slabs:
  - id: "g18"
    name: "CLAT Coaching"
    hsn_sac: "999293"
    rate_percent: "18"
    categories: ["online_coaching"]
  - id: "g_law_kit"
    name: "Bare Acts Kit"
    hsn_sac: "4901"
    rate_percent: "3"
    categories: ["law_bare_acts"]
coupon_rules:
  - id: "clat_new"
    code: "CLAT2027"
    name: "Brand New Exam Coupon"
    kind: "PERCENT"
    value: "15"
    scope: "CART"
    priority: 10
    conditions:
      exams: ["CLAT"]
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    cart = Cart(
        items=(
            CartItem("CL1", "CLAT Bare Acts", "CLAT", "kit", "law_bare_acts", Decimal("2000.00")),
        ),
        student=StudentProfile("STU-CLAT"),
        billing_state="DL",
        requested_coupons=("CLAT2027",),
    )
    quote = PricingEngine(cfg).quote(cart)
    assert quote.total_discount == Decimal("300.00")
    assert quote.line_items[0].gst_rate_percent == Decimal("3")
    assert quote.total_tax == Decimal("51.00")  # 3% of 1700
    assert quote.grand_total == Decimal("1751.00")


def test_validation_rejects_duplicate_rule_ids_and_codes():
    with pytest.raises(ConfigValidationError, match="Duplicate rule id"):
        parse_config_dict(
            {
                "schema_version": "1.0",
                "institute_state": "KA",
                "default_gst_slab_id": "g18",
                "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
                "discount_rules": [
                    {"id": "dup", "name": "R1", "kind": "FLAT", "value": "100"},
                    {"id": "dup", "name": "R2", "kind": "FLAT", "value": "200"},
                ],
            }
        )

    with pytest.raises(ConfigValidationError, match="Duplicate coupon code"):
        parse_config_dict(
            {
                "schema_version": "1.0",
                "institute_state": "KA",
                "default_gst_slab_id": "g18",
                "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
                "coupon_rules": [
                    {"id": "c1", "code": "SAVE", "name": "C1", "kind": "FLAT", "value": "100"},
                    {"id": "c2", "code": "save", "name": "C2", "kind": "FLAT", "value": "200"},
                ],
            }
        )


def test_validation_rejects_invalid_percent_and_date_window():
    with pytest.raises(ConfigValidationError, match="between 0 and 100"):
        parse_config_dict(
            {
                "schema_version": "1.0",
                "institute_state": "KA",
                "default_gst_slab_id": "g18",
                "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
                "discount_rules": [{"id": "bad", "name": "Bad", "kind": "PERCENT", "value": "120"}],
            }
        )

    with pytest.raises(ConfigValidationError, match="valid_from"):
        parse_config_dict(
            {
                "schema_version": "1.0",
                "institute_state": "KA",
                "default_gst_slab_id": "g18",
                "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
                "discount_rules": [
                    {
                        "id": "bad_dates",
                        "name": "Bad dates",
                        "kind": "FLAT",
                        "value": "100",
                        "conditions": {
                            "valid_from": "2027-01-01T00:00:00+00:00",
                            "valid_until": "2026-01-01T00:00:00+00:00",
                        },
                    }
                ],
            }
        )


def test_validation_rejects_missing_default_gst_slab_and_bad_extension(tmp_path):
    with pytest.raises(ConfigValidationError, match="default_gst_slab_id"):
        parse_config_dict(
            {
                "schema_version": "1.0",
                "institute_state": "KA",
                "default_gst_slab_id": "nonexistent",
                "gst_slabs": [{"id": "g18", "name": "18%", "hsn_sac": "999293", "rate_percent": "18"}],
            }
        )

    bad_file = tmp_path / "rules.toml"
    bad_file.write_text("schema = 1\n", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="Unsupported config file extension"):
        load_config(bad_file)
