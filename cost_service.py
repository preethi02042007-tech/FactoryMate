
from database import get_connection


# FACTORYMATE COST CALCULATION SERVICE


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
            "estimated_total": None
        }

    # Extra safety checks.

    if transport_value is None:
        return {
            "material_cost": round(material_cost, 2),
            "transport": None,
            "gst_amount": None,
            "gst_status": "Transport amount missing",
            "estimated_total": None
        }

    if gst not in ("included", "extra"):
        return {
            "material_cost": round(material_cost, 2),
            "transport": float(transport_value),
            "gst_amount": None,
            "gst_status": "GST status unknown",
            "estimated_total": None
        }

    if gst == "extra" and gst_rate is None:
        return {
            "material_cost": round(material_cost, 2),
            "transport": float(transport_value),
            "gst_amount": None,
            "gst_status": "GST rate missing",
            "estimated_total": None
        }

    transport = float(transport_value)

    if gst == "extra":
        gst_amount = material_cost * float(gst_rate) / 100
        gst_status = "Calculated"

    else:
        gst_amount = 0.0
        gst_status = "Included in price"

    estimated_total = material_cost + transport + gst_amount

    return {
        "material_cost": round(material_cost, 2),
        "transport": round(transport, 2),
        "gst_amount": round(gst_amount, 2),
        "gst_status": gst_status,
        "estimated_total": round(estimated_total, 2)
    }


def get_supplier_cost_comparison(material):
    """Rank only complete and cost-verifiable supplier quotations."""

    if not material or not material.strip():
        return []

    search_term = "%" + material.strip().lower() + "%"

    connection = get_connection()

    try:
        quotations = connection.execute(
            """
            SELECT
                q.*,
                s.supplier_name,
                s.company_name
            FROM quotations q
            JOIN suppliers s
                ON q.supplier_id = s.id
            WHERE
                LOWER(q.material) LIKE ?
                AND q.status = 'COMPLETE'
                AND q.transport IS NOT NULL
                AND (
                    LOWER(q.gst) = 'included'
                    OR (
                        LOWER(q.gst) = 'extra'
                        AND q.gst_rate IS NOT NULL
                    )
                )
            ORDER BY q.id DESC
            """,
            (search_term,)
        ).fetchall()

        results = []

        for quotation in quotations:

            quotation = dict(quotation)
            costs = calculate_quotation_cost(quotation)

            # Never rank a quotation without a final total.

            if costs["estimated_total"] is None:
                continue

            results.append({
                "quotation_id": quotation["id"],
                "supplier": quotation["supplier_name"],
                "company": quotation["company_name"],
                "material": quotation["material"],
                "quantity_kg": quotation["quantity_kg"],
                "price_per_kg": quotation["price_per_kg"],
                **costs
            })

        return sorted(
            results,
            key=lambda item: item["estimated_total"]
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
            print("Material cost:", item["material_cost"])
            print("Transport:", item["transport"])
            print("GST:", item["gst_amount"])
            print("GST status:", item["gst_status"])
            print("Estimated total:", item["estimated_total"])
