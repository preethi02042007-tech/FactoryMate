
import os
import secrets

from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Query, Security
from fastapi.security import APIKeyHeader

from supplier_service import (
    get_all_suppliers,
    get_supplier_by_id,
)
from quotation_service import (
    get_all_quotations,
    get_quotation_by_id,
    search_quotations_by_material,
)
from cost_service import get_supplier_cost_comparison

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
        "source_channel": quotation.get("source_channel"),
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
