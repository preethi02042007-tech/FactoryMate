
import os
import re
import secrets

from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Query, Security
from fastapi.security import APIKeyHeader

from supplier_service import (
    get_all_suppliers,
    get_supplier_by_id,
    mask_telegram_id,
)
from quotation_service import (
    get_all_quotations,
    get_quotation_by_id,
    search_quotations_by_material,
)
from cost_service import get_quotation_source_info, get_supplier_cost_comparison
from savings import (
    DEFAULT_BASELINE_LOOKBACK_DAYS,
    DEFAULT_REPORTING_PERIOD_DAYS,
    GST_MATERIAL_ONLY_NOTE,
    MAX_PERIOD_DAYS,
    MIN_PERIOD_DAYS,
    get_savings_report_data,
    serialize_decimal_safe,
    validate_period_days,
)

load_dotenv()

app = FastAPI(
    title="FactoryMate Procurement API",
    description="Read-only API for the FactoryMate Procurement Intelligence Agent.",
    version="1.0.0",
)

api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
)


def verify_api_key(api_key: str = Security(api_key_header)):
    expected_key = os.getenv("FACTORYMATE_API_KEY")

    if not expected_key:
        raise HTTPException(
            status_code=503,
            detail="API key is not configured on the server.",
        )

    if not api_key or not secrets.compare_digest(api_key, expected_key):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing API key.",
        )


def safe_supplier(supplier):
    if not supplier:
        return None

    return {
        "id": supplier.get("id"),
        "supplier_name": supplier.get("supplier_name"),
        "company_name": supplier.get("company_name"),
        "created_at": supplier.get("created_at"),
    }


def safe_quotation(quotation):
    if not quotation:
        return None

    supplier_id = quotation.get("supplier_id")

    # Check supplier registration separately from quotation completeness.
    if supplier_id is None:
        supplier_verification_status = "UNREGISTERED"
    else:
        registered_supplier = get_supplier_by_id(supplier_id)

        if registered_supplier:
            supplier_verification_status = "REGISTERED"
        else:
            supplier_verification_status = "UNVERIFIED"

    source_info = get_quotation_source_info(quotation.get("source_channel"))

    return {
        "id": quotation.get("id"),
        "supplier": quotation.get("supplier"),
        "supplier_id": supplier_id,
        "supplier_verification_status": supplier_verification_status,
        "material": quotation.get("material"),
        "quantity_kg": quotation.get("quantity_kg"),
        "price_per_kg": quotation.get("price_per_kg"),
        "gst": quotation.get("gst"),
        "gst_rate": quotation.get("gst_rate"),
        "transport": quotation.get("transport"),
        "status": quotation.get("status"),
        "missing_fields": quotation.get("missing_fields"),
        "transport_status": quotation.get("transport_status"),
        "created": quotation.get("created"),
        "source_channel": source_info["source_channel"],
        "machine_extracted": source_info["machine_extracted"],
        "source_badge": source_info["source_badge"],
    }


@app.get("/api/v1/health")
def health_check(api_key=Depends(verify_api_key)):
    return {
        "status": "healthy",
        "service": "FactoryMate Procurement API",
        "version": "1.0.0",
    }


@app.get("/api/v1/suppliers")
def list_suppliers(api_key=Depends(verify_api_key)):
    suppliers = get_all_suppliers()

    return {
        "count": len(suppliers),
        "suppliers": [safe_supplier(s) for s in suppliers],
    }


@app.get("/api/v1/suppliers/{supplier_id}")
def supplier_details(
    supplier_id: int,
    api_key=Depends(verify_api_key),
):
    supplier = get_supplier_by_id(supplier_id)

    if not supplier:
        raise HTTPException(
            status_code=404,
            detail="Supplier not found.",
        )

    return safe_supplier(supplier)


@app.get("/api/v1/quotations/search")
def search_quotations(
    material: str = Query(..., min_length=1, max_length=100),
    api_key=Depends(verify_api_key),
):
    quotations = search_quotations_by_material(material)

    return {
        "material": material,
        "count": len(quotations),
        "quotations": [safe_quotation(q) for q in quotations],
    }


@app.get("/api/v1/quotations")
def list_quotations(
    limit: int = Query(100, ge=1, le=500),
    api_key=Depends(verify_api_key),
):
    quotations = get_all_quotations()[:limit]

    return {
        "count": len(quotations),
        "quotations": [safe_quotation(q) for q in quotations],
    }


@app.get("/api/v1/quotations/{quotation_id}")
def quotation_details(
    quotation_id: int,
    api_key=Depends(verify_api_key),
):
    quotation = get_quotation_by_id(quotation_id)

    if not quotation:
        raise HTTPException(
            status_code=404,
            detail="Quotation not found.",
        )

    return safe_quotation(quotation)


@app.get("/api/v1/cost-comparison")
def cost_comparison(
    material: str = Query(..., min_length=1, max_length=100),
    specifications: str = Query(None, max_length=100),
    api_key=Depends(verify_api_key),
):
    try:
        results = get_supplier_cost_comparison(
            material,
            specifications=specifications,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error

    return {
        "material": material,
        "specifications": specifications,
        "count": len(results),
        "ranking_rule": (
            "Only complete, compatible quotations with known transport "
            "and valid GST details from registered suppliers are ranked "
            "by effective_cost_per_kg ascending (estimated_total tie-breaker)."
        ),
        "results": results,
    }


_SENSITIVE_SAVINGS_KEY_PARTS = (
    "telegram",
    "chat_id",
    "owner_id",
    "user_id",
    "phone",
    "mobile",
    "contact",
    "sender_id",
    "customer_label",
    "email",
)
_PHONE_PATTERN = re.compile(
    r"(?<!\d)(?<!\.)(?:\+?91[-\s]?|0)?[6-9]\d{4}[-\s]?\d{5}(?!\d)(?!\.\d)"
)
_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def _mask_phone_match(match):
    digits = re.sub(r"\D", "", match.group(0))
    return "****" + digits[-4:] if len(digits) >= 4 else "****"


def _sanitize_savings_value(value):
    """Mask any sensitive identifiers, phone-like strings, or emails in savings API output."""

    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            key_str = str(key)
            key_lower = key_str.lower()
            if any(part in key_lower for part in _SENSITIVE_SAVINGS_KEY_PARTS):
                sanitized[key_str] = mask_telegram_id(item) if item is not None else None
            else:
                sanitized[key_str] = _sanitize_savings_value(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_savings_value(item) for item in value]
    if isinstance(value, str):
        masked = _PHONE_PATTERN.sub(_mask_phone_match, value)
        masked = _EMAIL_PATTERN.sub("***@***", masked)
        return masked
    return value


@app.get("/api/v1/savings")
def savings_report(
    period_days: int = Query(
        DEFAULT_REPORTING_PERIOD_DAYS,
        ge=MIN_PERIOD_DAYS,
        le=MAX_PERIOD_DAYS,
    ),
    baseline_days: int = Query(
        DEFAULT_BASELINE_LOOKBACK_DAYS,
        ge=MIN_PERIOD_DAYS,
        le=MAX_PERIOD_DAYS,
    ),
    api_key=Depends(verify_api_key),
):
    """Read-only procurement savings, quote protection, and quote spread endpoint."""

    try:
        validated_period = validate_period_days(period_days, label="period_days")
        validated_baseline = validate_period_days(baseline_days, label="baseline_days")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    try:
        data = get_savings_report_data(
            reporting_period_days=validated_period,
            baseline_lookback_days=validated_baseline,
        )
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=503,
            detail="Savings database is unavailable.",
        ) from error
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error

    proc = data["procurement_savings"]
    prot = data["quote_protection"]
    spr = data["quote_spread"]

    payload = serialize_decimal_safe({
        "period_days": data["reporting_period_days"],
        "baseline_days": data["baseline_lookback_days"],
        "as_of_utc": data["as_of_utc"],
        "evidence_basis": proc.get("evidence_basis"),
        "notes": {
            "procurement": "Based on owner approval only, not confirmed purchase, invoice, or delivery.",
            "gst": GST_MATERIAL_ONLY_NOTE,
        },
        "procurement_savings": proc,
        "quote_protection": prot,
        "quote_spread": spr,
    })
    return _sanitize_savings_value(payload)
