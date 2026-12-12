
from database import get_connection
from quote_parser import (
    evaluate_rfq_spec_compatibility,
    extract_material_spec_tokens,
    extract_supplier_spec_tokens,
    has_non_kg_unit_mismatch,
    normalize_material_key,
)
from supplier_service import is_sample_supplier

# FACTORYMATE COST CALCULATION SERVICE


_MEDIA_SOURCE_BADGES = {
    "voice": "Voice quotation (AI-extracted, supplier-confirmed)",
    "photo": "Photo quotation (AI-extracted, supplier-confirmed)",
}


def get_quotation_source_info(source_channel):
    """Return normalized source_channel, machine_extracted flag, and owner-facing badge."""

    normalized = (source_channel or "telegram").strip().lower()
    badge = _MEDIA_SOURCE_BADGES.get(normalized)
    return {
        "source_channel": normalized,
        "machine_extracted": badge is not None,
        "source_badge": badge,
    }


def calculate_quotation_cost(quotation):
    """Calculate quotation cost without assuming unknown costs are zero."""

    quantity = float(quotation["quantity_kg"] or 0)
    price = float(quotation["price_per_kg"] or 0)

    material_cost = quantity * price

    transport_value = quotation["transport"]
    gst = (quotation["gst"] or "").strip().lower()
    gst_rate = quotation["gst_rate"]

    # Reject incomplete quotations from final cost calculation.
    if quotation["status"] != "COMPLETE":
        return {
            "material_cost": round(material_cost, 2),
            "transport": transport_value,
            "gst_amount": None,
            "gst_status": "Incomplete quotation",
            "estimated_total": None,
            "effective_cost_per_kg": None
        }

    # Extra safety checks.
    if transport_value is None:
        return {
            "material_cost": round(material_cost, 2),
            "transport": None,
            "gst_amount": None,
            "gst_status": "Transport amount missing",
            "estimated_total": None,
            "effective_cost_per_kg": None
        }

    if gst not in ("included", "extra"):
        return {
            "material_cost": round(material_cost, 2),
            "transport": float(transport_value),
            "gst_amount": None,
            "gst_status": "GST status unknown",
            "estimated_total": None,
            "effective_cost_per_kg": None
        }

    if gst == "extra" and gst_rate is None:
        return {
            "material_cost": round(material_cost, 2),
            "transport": float(transport_value),
            "gst_amount": None,
            "gst_status": "GST rate missing",
            "estimated_total": None,
            "effective_cost_per_kg": None
        }

    transport = float(transport_value)

    if gst == "extra":
        gst_amount = material_cost * float(gst_rate) / 100
        gst_status = "Calculated"
    else:
        gst_amount = 0.0
        gst_status = "Included in price"

    estimated_total = material_cost + transport + gst_amount
    effective_cost_per_kg = (
        round(estimated_total / quantity, 2)
        if quantity > 0
        else None
    )

    return {
        "material_cost": round(material_cost, 2),
        "transport": round(transport, 2),
        "gst_amount": round(gst_amount, 2),
        "gst_status": gst_status,
        "estimated_total": round(estimated_total, 2),
        "effective_cost_per_kg": effective_cost_per_kg
    }


def get_supplier_cost_comparison(material, specifications=None):
    """Rank complete, cost-verifiable, compatible registered supplier quotations.

    Primary ranking key: effective_cost_per_kg ascending.
    Tie-breaker: estimated_total ascending.
    """

    if not material or not material.strip():
        return []

    target_material_key = normalize_material_key(material)
    target_spec_tokens = extract_material_spec_tokens(material) | extract_material_spec_tokens(specifications)

    connection = get_connection()

    try:
        quotations = connection.execute(
            """
            SELECT
                q.*,
                s.supplier_name,
                s.company_name,
                r.specifications AS rfq_specifications
            FROM quotations q
            JOIN suppliers s
                ON q.supplier_id = s.id
            LEFT JOIN rfqs r
                ON q.rfq_id = r.id
            WHERE
                q.status = 'COMPLETE'
                AND q.transport IS NOT NULL
                AND (
                    LOWER(q.gst) = 'included'
                    OR (
                        LOWER(q.gst) = 'extra'
                        AND q.gst_rate IS NOT NULL
                    )
                )
            ORDER BY q.id DESC
            """
        ).fetchall()

        results = []
        distinct_non_empty_specs = set()

        for quotation in quotations:
            quotation = dict(quotation)

            # Identify explicitly labelled sample/test records.
            is_sample_data = is_sample_supplier(
                supplier_name=quotation.get("supplier_name"),
                company_name=quotation.get("company_name"),
                original_message=quotation.get("original_message"),
            )
            if is_sample_data:
                continue

            # Exclude incompatible materials.
            if normalize_material_key(quotation.get("material")) != target_material_key:
                continue

            # Exclude incompatible non-kg units.
            if has_non_kg_unit_mismatch(
                quotation.get("original_message"),
                quotation.get("quantity_kg"),
            ):
                continue

            quote_specs = extract_supplier_spec_tokens(
                quotation.get("material"),
                quotation.get("original_message"),
            )

            rfq_id = quotation.get("rfq_id")
            rfq_specs_raw = quotation.get("rfq_specifications")
            if rfq_id is not None:
                compat_status, compat_note = evaluate_rfq_spec_compatibility(
                    quote_specs,
                    rfq_specs_raw,
                )
            else:
                compat_status, compat_note = "NOT_APPLICABLE", None

            if target_spec_tokens:
                if not target_spec_tokens.issubset(quote_specs):
                    continue
            elif quote_specs:
                distinct_non_empty_specs.add(quote_specs)

            costs = calculate_quotation_cost(quotation)

            # Never rank a quotation without a final total or effective per-kg cost.
            if (
                costs["estimated_total"] is None
                or costs["effective_cost_per_kg"] is None
            ):
                continue

            results.append({
                "quotation_id": quotation["id"],
                "supplier": quotation["supplier_name"],
                "company": quotation["company_name"],
                "supplier_verification_status": "REGISTERED",
                "is_sample_data": is_sample_data,
                "data_classification": "REGISTERED SUPPLIER QUOTATION",
                "material": quotation["material"],
                "specifications": ", ".join(sorted(quote_specs)) if quote_specs else None,
                "supplier_specifications": ", ".join(sorted(quote_specs)) if quote_specs else None,
                "rfq_id": rfq_id,
                "rfq_specifications": rfq_specs_raw,
                "spec_compatibility_status": compat_status,
                "spec_compatibility_note": compat_note,
                "quantity_kg": quotation["quantity_kg"],
                "price_per_kg": quotation["price_per_kg"],
                "gst": quotation["gst"],
                "gst_rate": quotation["gst_rate"],
                **get_quotation_source_info(quotation.get("source_channel")),
                **costs
            })

        if not target_spec_tokens and len(distinct_non_empty_specs) > 1:
            spec_labels = sorted(
                " / ".join(sorted(spec_set))
                for spec_set in distinct_non_empty_specs
            )
            raise ValueError(
                "Incompatible grades or specifications found ("
                + ", ".join(spec_labels)
                + "). Please specify the exact grade or specification."
            )

        return sorted(
            results,
            key=lambda item: (
                item["effective_cost_per_kg"],
                item["estimated_total"],
            ),
        )

    finally:
        connection.close()


if __name__ == "__main__":
    print("FACTORYMATE COST SERVICE")
    comparison = get_supplier_cost_comparison("mild steel")

    if not comparison:
        print("No complete registered supplier quotations found.")
    else:
        for rank, item in enumerate(comparison, start=1):
            print("\nRANK:", rank)
            print("Supplier:", item["supplier"])
            print("Quotation ID:", item["quotation_id"])
            print("Supplier verification:", item["supplier_verification_status"])
            print("Sample data:", item["is_sample_data"])
            print("Data classification:", item["data_classification"])
            print("Material cost:", item["material_cost"])
            print("Transport:", item["transport"])
            print("GST rate:", item["gst_rate"])
            print("GST amount:", item["gst_amount"])
            print("GST status:", item["gst_status"])
            print("Estimated total:", item["estimated_total"])
            print("Effective cost per kg:", item["effective_cost_per_kg"])
