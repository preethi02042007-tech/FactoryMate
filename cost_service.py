
from database import get_connection


# FACTORYMATE COST CALCULATION SERVICE


def calculate_quotation_cost(quotation):
    """Calculate estimated total quotation cost."""

    quantity = float(quotation["quantity_kg"] or 0)
    price = float(quotation["price_per_kg"] or 0)
    transport = float(quotation["transport"] or 0)

    material_cost = quantity * price

    gst = (quotation["gst"] or "").strip().lower()
    gst_rate = quotation["gst_rate"]

    gst_amount = 0.0
    gst_status = "Unknown"

    if gst == "extra" and gst_rate is not None:
        gst_amount = material_cost * float(gst_rate) / 100
        gst_status = "Calculated"

    elif gst == "included":
        gst_status = "Included in price"

    elif gst == "extra":
        gst_status = "GST rate missing"

    estimated_total = material_cost + transport + gst_amount

    return {
        "material_cost": round(material_cost, 2),
        "transport": round(transport, 2),
        "gst_amount": round(gst_amount, 2),
        "gst_status": gst_status,
        "estimated_total": round(estimated_total, 2)
    }


def get_supplier_cost_comparison(material):
    """Compare registered supplier quotations using partial material search."""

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
            WHERE LOWER(q.material) LIKE ?
            ORDER BY q.id DESC
            """,
            (search_term,)
        ).fetchall()

        results = []

        for quotation in quotations:

            quotation = dict(quotation)
            costs = calculate_quotation_cost(quotation)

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
        print("No registered supplier quotations found.")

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
