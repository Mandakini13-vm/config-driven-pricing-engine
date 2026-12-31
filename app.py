from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from pricing_engine import Cart, CartItem, PricingEngine, RetentionStore, StudentProfile, load_config
from pricing_engine.exceptions import PricingEngineError

CONFIG = load_config(ROOT / "config" / "pricing_rules.yaml")
STORE = RetentionStore(os.getenv("PRICING_DB_PATH", str(ROOT / "pricing_retention.db")))
STORE.sync_config(CONFIG)
ENGINE = PricingEngine(CONFIG, retention_store=STORE)

app = FastAPI(
    title="EdTech Pricing Engine API",
    description="Config-driven Indian EdTech pricing, GST, coupon and retention API.",
    version="1.0.0",
)
STATIC = ROOT / "static"
STATIC.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class ItemInput(BaseModel):
    item_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    exam: str = "JEE"
    course_type: str = "full_course"
    category: str = "online_coaching"
    unit_price: str = Field(pattern=r"^\\d+(?:\\.\\d{1,2})?$")
    quantity: int = Field(default=1, ge=1, le=100)
    tax_inclusive: bool = False
    gst_slab_id: str | None = None


class QuoteInput(BaseModel):
    items: list[ItemInput] = Field(min_length=1, max_length=30)
    student_id: str = "WEB-STUDENT"
    segments: list[str] = []
    first_time_buyer: bool = False
    billing_state: str = Field(min_length=2, max_length=3)
    payment_mode: str = "UPI"
    coupons: list[str] = []


class RetentionAction(BaseModel):
    actor: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=3, max_length=500)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "healthy", "service": "edtech-pricing-engine"}


@app.get("/api/config")
def public_config():
    return {
        "currency": CONFIG.currency,
        "institute_state": CONFIG.institute_state,
        "stacking_mode": CONFIG.stacking_mode.value,
        "conflict_strategy": CONFIG.conflict_strategy.value,
        "gst_slabs": [
            {"id": s.id, "name": s.name, "rate_percent": str(s.rate_percent), "categories": sorted(s.categories)}
            for s in CONFIG.gst_slabs
        ],
        "discount_rules": [
            {"id": r.id, "name": r.name, "priority": r.priority, "active": r.active}
            for r in CONFIG.discount_rules
        ],
        "coupons": [
            {"code": c.code, "name": c.name, "active": c.active}
            for c in CONFIG.coupon_rules
        ],
        "retention_years": 7,
    }


@app.post("/api/quote")
def create_quote(payload: QuoteInput):
    try:
        items = tuple(
            CartItem(
                item_id=i.item_id,
                name=i.name,
                exam=i.exam.upper(),
                course_type=i.course_type,
                category=i.category,
                unit_price=Decimal(i.unit_price),
                quantity=i.quantity,
                tax_inclusive=i.tax_inclusive,
                gst_slab_id=i.gst_slab_id,
            )
            for i in payload.items
        )
        cart = Cart(
            items=items,
            student=StudentProfile(
                student_id=payload.student_id,
                segments=frozenset(payload.segments),
                is_first_time_buyer=payload.first_time_buyer,
            ),
            billing_state=payload.billing_state.upper(),
            payment_mode=payload.payment_mode.upper(),
            requested_coupons=tuple(c.strip().upper() for c in payload.coupons if c.strip()),
            quoted_at=datetime.now(timezone.utc),
        )
        quote = ENGINE.quote_and_record(cart, actor="website_checkout")
        return quote.to_dict()
    except (PricingEngineError, InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/retention")
def retention_records(include_deleted: bool = True):
    return [
        {
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "payload": r.payload,
            "created_at": r.created_at.isoformat(),
            "retention_until": r.retention_until.isoformat(),
            "is_deleted": r.is_deleted,
            "deleted_at": r.deleted_at.isoformat() if r.deleted_at else None,
            "restored_at": r.restored_at.isoformat() if r.restored_at else None,
        }
        for r in STORE.list_records(include_deleted=include_deleted)
    ]


@app.post("/api/retention/{entity_type}/{entity_id}/soft-delete")
def soft_delete(entity_type: Literal["coupon", "discount_rule"], entity_id: str, action: RetentionAction):
    try:
        record = STORE.soft_delete(entity_type, entity_id, actor=action.actor, reason=action.reason)
        return {"status": "soft_deleted", "entity_id": record.entity_id, "retention_until": record.retention_until.isoformat()}
    except PricingEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/retention/{entity_type}/{entity_id}/restore")
def restore(entity_type: Literal["coupon", "discount_rule"], entity_id: str, action: RetentionAction):
    try:
        record = STORE.restore(entity_type, entity_id, actor=action.actor, reason=action.reason)
        return {"status": "restored", "entity_id": record.entity_id, "retention_until": record.retention_until.isoformat()}
    except PricingEngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/audit/verify")
def verify_audit():
    return {"valid": STORE.verify_audit_chain(), "retention_years": 7}
