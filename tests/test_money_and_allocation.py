"""Tests for exact Decimal money math, rounding, GST splitting, and pro-rata allocation."""

from decimal import Decimal

import pytest

from pricing_engine import (
    InvalidMoneyError,
    allocate_pro_rata,
    format_inr,
    quantize_money,
    round_to_rupee,
    split_gst_half,
    to_decimal,
    to_money,
)


def test_rejects_raw_float_and_bool():
    with pytest.raises(InvalidMoneyError, match="raw float"):
        to_money(19.99)
    with pytest.raises(InvalidMoneyError, match="raw float"):
        to_decimal(0.1)
    with pytest.raises(InvalidMoneyError, match="boolean"):
        to_money(True)


def test_classic_decimal_precision_no_float_drift():
    # Binary float gives 0.30000000000000004; Decimal must be exact 0.30.
    assert to_money("0.1") + to_money("0.2") == Decimal("0.30")
    assert to_money("19.99") * 3 == Decimal("59.97")
    assert quantize_money(Decimal("100") / Decimal("3")) == Decimal("33.33")


def test_round_half_up_commercial_rounding():
    assert quantize_money(Decimal("10.005")) == Decimal("10.01")
    assert quantize_money(Decimal("10.004")) == Decimal("10.00")
    assert quantize_money(Decimal("10.015")) == Decimal("10.02")


def test_whole_rupee_invoice_round_off():
    rounded, adj = round_to_rupee(Decimal("1234.50"))
    assert rounded == Decimal("1235.00")
    assert adj == Decimal("0.50")
    assert Decimal("1234.50") + adj == rounded

    rounded_down, adj_down = round_to_rupee(Decimal("1234.49"))
    assert rounded_down == Decimal("1234.00")
    assert adj_down == Decimal("-0.49")


def test_gst_half_split_exact_on_odd_paisa():
    cgst, sgst = split_gst_half(Decimal("0.05"))
    assert cgst == Decimal("0.03")
    assert sgst == Decimal("0.02")
    assert cgst + sgst == Decimal("0.05")

    cgst_one, sgst_one = split_gst_half(Decimal("0.01"))
    assert cgst_one + sgst_one == Decimal("0.01")

    cgst_even, sgst_even = split_gst_half(Decimal("180.00"))
    assert cgst_even == Decimal("90.00")
    assert sgst_even == Decimal("90.00")


def test_allocate_pro_rata_three_equal_items_exact_sum():
    alloc = allocate_pro_rata(
        Decimal("100.00"),
        [("L1", Decimal("100.00")), ("L2", Decimal("100.00")), ("L3", Decimal("100.00"))],
    )
    assert sum(alloc.values(), Decimal("0.00")) == Decimal("100.00")
    # Largest remainder ties break deterministically by key ascending -> L1 gets the extra paisa.
    assert alloc == {
        "L1": Decimal("33.34"),
        "L2": Decimal("33.33"),
        "L3": Decimal("33.33"),
    }


def test_allocate_pro_rata_uneven_weights_never_exceeds_line():
    alloc = allocate_pro_rata(
        Decimal("50.00"),
        [("L1", Decimal("10.00")), ("L2", Decimal("20.00")), ("L3", Decimal("70.00"))],
    )
    assert alloc["L1"] == Decimal("5.00")
    assert alloc["L2"] == Decimal("10.00")
    assert alloc["L3"] == Decimal("35.00")
    assert sum(alloc.values(), Decimal("0.00")) == Decimal("50.00")


def test_format_inr_indian_grouping():
    assert format_inr(Decimal("1234567.89")) == "Rs 12,34,567.89"
    assert format_inr(Decimal("999.50")) == "Rs 999.50"
    assert format_inr(Decimal("-500.00")) == "-Rs 500.00"
