# Config-Driven EdTech Pricing Engine

A modular, config-driven pricing engine for an Indian online coaching institute offering competitive exam courses (JEE, NEET, UPSC, CAT, GATE, mock test series, hybrid kits, and printed study books).

All **GST slabs, stacked discounts, tiered promos, coupons, priority/exclusivity rules, and global caps** are defined declaratively in **JSON or YAML** — adding or updating rules requires **zero code changes**.

> **Design Note:** See [`docs/DESIGN.md`](docs/DESIGN.md) for the data model, evaluation pipeline, algorithms, and edge-case matrix (written before implementation).

---

## Key Features

- **Config-driven rules (JSON & YAML):** Add new exams, GST slabs, promos, or coupons by editing [`config/pricing_rules.yaml`](config/pricing_rules.yaml) or [`config/pricing_rules.json`](config/pricing_rules.json) — no Python changes required.
- **Exact money arithmetic (zero floats):** All calculations use `decimal.Decimal` with `ROUND_HALF_UP` (Indian commercial/GST rounding). Raw Python `float` and `bool` inputs are rejected explicitly. JSON and YAML decimal literals are parsed straight into `Decimal`.
- **Rule priority & exclusivity handling:**
  - Deterministic ordering by `(priority ASC, id ASC)`.
  - `exclusivity_group` conflict resolution supporting both `PRIORITY` and `BEST_FOR_CUSTOMER` strategies.
  - Non-stackable (`stackable: false`) rules enforced deterministically under both strategies.
  - `COMPOUND` and `ADDITIVE` stacking modes with global percent & rupee safety caps and a `Rs 0.00` floor.
- **Indian GST slabs & invoicing:**
  - Mixed-GST cart support (e.g., 0% printed books, 5% e-books/notes, 12% hybrid kits, 18% online coaching).
  - Exact pro-rata discount allocation across line items via the **Largest Remainder (Hamilton) Method** so allocated paisa always sum to the exact cart discount.
  - Intra-state `CGST + SGST` split (exact on odd paisa) vs inter-state `IGST`.
  - Post-discount threshold GST slab re-evaluation (e.g., workshops discounted from `Rs 550` to `Rs 440` move from 18% to 5%).
  - Reverse GST extraction for `tax_inclusive` MRP items with exact round-trip reconciliation.
- **7-year soft-delete retention & restore path:**
  - SQLite-backed `RetentionStore` with `retention_until = created_at + 7 calendar years` (leap-day safe).
  - **Soft deletes only** — no hard-delete API exists, and SQLite `BEFORE DELETE` triggers block even accidental raw SQL `DELETE` statements.
  - Full `restore()` workflow with actor/reason tracking; soft-deleted rules/coupons are immediately blocked at checkout and work again once restored.
  - Append-only, **SHA-256 hash-chained audit log** (`verify_audit_chain()`) protected by `BEFORE UPDATE` / `BEFORE DELETE` triggers.

---

## Passing Test Report (45/45 Passed)

![Automated Test Report](docs/test_report.png)

Re-generate this report and screenshot locally anytime:

```bash
python3 scripts/generate_test_report.py
```

---

## Setup & Installation

Requirements: **Python 3.11+** (tested on Python 3.12.16). Only runtime dependency is `PyYAML`.

```bash
git clone <your-repo-url>
cd edtech-pricing-engine
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

---

## Running Tests

```bash
pytest
```

Or with explicit JUnit XML export:

```bash
pytest -v --junitxml=test_results.xml
```

### Test Coverage Breakdown (45 Tests)
| Test Module | Count | What It Covers |
|---|---:|---|
| `tests/test_money_and_allocation.py` | 8 | Float/bool rejection, `0.1+0.2` precision, `ROUND_HALF_UP`, rupee round-off, odd-paisa CGST/SGST split, largest-remainder allocation, INR formatting |
| `tests/test_priority_and_exclusivity.py` | 9 | Priority & ID tie-breaking, `COMPOUND` vs `ADDITIVE` stacking, `exclusivity_group` under `PRIORITY` & `BEST_FOR_CUSTOMER`, non-stackable blocking/skipping, global caps |
| `tests/test_coupons_and_gst.py` | 10 | Case-insensitive coupons, caps, expiry, future coupons, exact `min_cart_subtotal` boundary, first-time buyer, global/per-student usage limits, mixed GST pro-rata split, CGST/SGST vs IGST, threshold slab drop, tax-inclusive round-trip |
| `tests/test_config_and_extensibility.py` | 6 | YAML & JSON loading, unquoted YAML Decimal safety, zero-code-change new exam/slab/coupon, duplicate ID/code checks, invalid percent & date windows |
| `tests/test_retention_and_audit.py` | 8 | 7-year horizon & leap-day handling, soft-delete hiding vs audit view, restore path, live checkout enforcement, double-delete/restore errors, SQLite delete/update triggers, past-retention reporting, SHA-256 hash chain tamper detection |
| `tests/test_scenarios_and_cli.py` | 4 | Realistic JEE mixed-GST checkout, exclusive NEET topper coupon + retention persistence, tiered discount selection, CLI validation & JSON quote output |

---

## CLI Usage

Validate any JSON or YAML config file:

```bash
edtech-pricing validate-config --config config/pricing_rules.yaml
```

Generate a human-readable invoice breakdown from the sample JEE cart:

```bash
edtech-pricing quote --config config/pricing_rules.yaml --cart config/sample_cart.json
```

Generate structured JSON output (exact decimal strings, no floats):

```bash
edtech-pricing quote --config config/pricing_rules.yaml --cart config/sample_cart.json --json
```

*(You can also run `PYTHONPATH=src python3 -m pricing_engine ...` without installing the package.)*

---

## Python API Quickstart

```python
from datetime import datetime, timezone
from decimal import Decimal
from pricing_engine import Cart, CartItem, PricingEngine, RetentionStore, StudentProfile, load_config

config = load_config("config/pricing_rules.yaml")
store = RetentionStore("pricing_retention.db")
store.sync_config(config)

engine = PricingEngine(config, retention_store=store)
cart = Cart(
    items=(
        CartItem("JEE-27", "JEE Advanced 2027 Live", "JEE", "full_course", "online_coaching", Decimal("45000.00")),
        CartItem("JEE-BK", "Printed Modules", "JEE", "study_material", "printed_books", Decimal("5000.00")),
    ),
    student=StudentProfile("STU-001", is_first_time_buyer=True),
    billing_state="RJ",
    payment_mode="UPI",
    requested_coupons=("WELCOME10", "BOOKS200"),
    quoted_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
)

quote = engine.quote_and_record(cart, actor="checkout_service")
print(quote.grand_total, quote.total_discount, quote.total_igst)

# Soft delete & restore a coupon with full 7-year audit trail
store.soft_delete("coupon", "coupon_welcome10", actor="ops_lead", reason="campaign paused")
store.restore("coupon", "coupon_welcome10", actor="ops_lead", reason="campaign resumed")
assert store.verify_audit_chain() is True
```

---

## Repository Structure

```text
edtech-pricing-engine/
├── config/
│   ├── pricing_rules.yaml         # Primary Indian EdTech rules config (YAML)
│   ├── pricing_rules.json         # Equivalent JSON rules config
│   └── sample_cart.json           # Ready-to-run CLI demo cart
├── docs/
│   ├── DESIGN.md                  # Short architecture design note
│   └── test_report.png            # Screenshot of passing pytest report (45/45)
├── scripts/
│   └── generate_test_report.py    # JUnit XML -> HTML -> headless Chrome PNG
├── src/pricing_engine/
│   ├── cli.py                     # CLI entry point (validate-config, quote)
│   ├── config_loader.py           # Strict Decimal-safe JSON/YAML loader
│   ├── engine.py                  # Core PricingEngine pipeline
│   ├── exceptions.py              # Domain exception hierarchy
│   ├── models.py                  # Immutable domain dataclasses
│   ├── money.py                   # Exact Decimal math & largest-remainder allocator
│   ├── retention.py               # 7-year soft-delete store & hash-chained audit log
│   └── rules.py                   # GST slab resolution & rule eligibility
├── tests/                         # 45 automated pytest cases across 6 modules
├── pyproject.toml
└── requirements.txt
```
