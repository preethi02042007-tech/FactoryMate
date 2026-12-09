from collections import defaultdict

from database import get_connection
from quote_parser import extract_material_spec_tokens, normalize_material_key
from supplier_service import is_sample_supplier


# FACTORYMATE SUPPLIER PRICE HISTORY & MEMORY

DEFAULT_PRICE_ALERT_THRESHOLD_PCT = 5.0


def get_real_supplier_quotations(material=None, supplier_id=None):
    """Retrieve chronological real quotations from registered non-sample suppliers."""

    connection = get_connection()
    try:
        query = """
            SELECT
                q.id,
                q.supplier_id,
                q.supplier,
                q.material,
                q.quantity_kg,
                q.price_per_kg,
                q.status,
                q.original_message,
                q.created,
                s.supplier_name,
                s.company_name
            FROM quotations q
            JOIN suppliers s
                ON q.supplier_id = s.id
            WHERE q.price_per_kg IS NOT NULL
              AND q.price_per_kg >= 0
              AND q.material IS NOT NULL
        """
        params = []

        if supplier_id is not None:
            query += " AND q.supplier_id = ?"
            params.append(int(supplier_id))

        query += " ORDER BY q.created ASC, q.id ASC"

        rows = connection.execute(query, params).fetchall()
    finally:
        connection.close()

    target_material_key = normalize_material_key(material) if material and material.strip() else None
    target_specs = extract_material_spec_tokens(material) if material and material.strip() else frozenset()

    real_rows = []
    for row in rows:
        item = dict(row)
        if is_sample_supplier(
            supplier_name=item.get("supplier_name") or item.get("supplier"),
            company_name=item.get("company_name"),
            original_message=item.get("original_message"),
        ):
            continue
        if target_material_key is not None:
            if normalize_material_key(item.get("material")) != target_material_key:
                continue
            if target_specs:
                item_specs = extract_material_spec_tokens(item.get("material")) | extract_material_spec_tokens(item.get("original_message"))
                if not target_specs.issubset(item_specs):
                    continue
        real_rows.append(item)

    return real_rows


def get_price_memory_summary(
    material=None,
    supplier_id=None,
    alert_threshold_pct=DEFAULT_PRICE_ALERT_THRESHOLD_PCT,
):
    """Summarize historical prices by supplier and material without fabricating history."""

    records = get_real_supplier_quotations(
        material=material,
        supplier_id=supplier_id,
    )

    if not records:
        return []

    grouped = defaultdict(list)
    for record in records:
        material_key = (
            normalize_material_key(record["material"]),
            extract_material_spec_tokens(record["material"]),
        )
        grouped[(record["supplier_id"], material_key)].append(record)

    summaries = []
    threshold = float(alert_threshold_pct)

    for (sup_id, _material_key), items in grouped.items():
        items.sort(key=lambda r: (str(r.get("created") or ""), int(r["id"])))

        first = items[0]
        latest = items[-1]
        current_price = round(float(latest["price_per_kg"]), 2)
        supplier_display = latest.get("company_name") or latest.get("supplier_name") or latest.get("supplier")
        material_display = latest["material"]

        has_sufficient_history = len(items) >= 2
        previous_price = None
        previous_date = None
        price_change = None
        percentage_change = None
        trend = "INSUFFICIENT_HISTORY"
        alert_triggered = False
        alert_type = None
        alert_message = None

        if has_sufficient_history:
            previous = items[-2]
            previous_price = round(float(previous["price_per_kg"]), 2)
            previous_date = previous.get("created")
            price_change = round(current_price - previous_price, 2)

            if previous_price > 0:
                percentage_change = round(
                    ((current_price - previous_price) / previous_price) * 100.0,
                    2,
                )

            if price_change > 0:
                trend = "INCREASE"
            elif price_change < 0:
                trend = "DECREASE"
            else:
                trend = "UNCHANGED"

            if percentage_change is not None and abs(percentage_change) >= threshold:
                alert_triggered = True
                alert_type = (
                    "PRICE_INCREASE" if percentage_change > 0 else "PRICE_DECREASE"
                )
                direction_word = "increased" if percentage_change > 0 else "decreased"
                alert_message = (
                    f"ALERT: {supplier_display} price for {material_display} "
                    f"{direction_word} by {abs(percentage_change):.2f}% "
                    f"(₹{previous_price:g}/kg -> ₹{current_price:g}/kg)."
                )

        summaries.append({
            "supplier_id": sup_id,
            "supplier": supplier_display,
            "material": material_display,
            "record_count": len(items),
            "has_sufficient_history": has_sufficient_history,
            "first_price": round(float(first["price_per_kg"]), 2),
            "first_date": first.get("created"),
            "previous_price": previous_price,
            "previous_date": previous_date,
            "current_price": current_price,
            "current_date": latest.get("created"),
            "price_change": price_change,
            "percentage_change": percentage_change,
            "trend": trend,
            "alert_triggered": alert_triggered,
            "alert_type": alert_type,
            "alert_message": alert_message,
            "records": [
                {
                    "quotation_id": item["id"],
                    "date": item.get("created"),
                    "price_per_kg": round(float(item["price_per_kg"]), 2),
                    "status": item.get("status"),
                }
                for item in items
            ],
        })

    return summaries


def get_quotation_price_alert(
    quotation_id,
    alert_threshold_pct=DEFAULT_PRICE_ALERT_THRESHOLD_PCT,
):
    """Evaluate price memory for a saved quotation's supplier and material."""

    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT supplier_id, material FROM quotations WHERE id = ?",
            (quotation_id,),
        ).fetchone()
    finally:
        connection.close()

    if not row or row["supplier_id"] is None or not row["material"]:
        return None

    summaries = get_price_memory_summary(
        material=row["material"],
        supplier_id=row["supplier_id"],
        alert_threshold_pct=alert_threshold_pct,
    )
    target_key = (
        normalize_material_key(row["material"]),
        extract_material_spec_tokens(row["material"]),
    )
    for summary in summaries:
        summary_key = (
            normalize_material_key(summary["material"]),
            extract_material_spec_tokens(summary["material"]),
        )
        if summary_key == target_key:
            return summary
    return None


def show_price_history():
    """Print registered non-sample supplier price history and comparisons."""

    print("\n" + "=" * 50)
    print("       FACTORYMATE SUPPLIER PRICE HISTORY")
    print("=" * 50)

    summaries = get_price_memory_summary()

    if not summaries:
        print("\nNo registered non-sample supplier price history found.")
        return

    print("\nSOURCE: SHARED DATABASE (SAMPLE/UNREGISTERED EXCLUDED)")

    for summary in summaries:
        print("\n" + "-" * 45)
        print("Supplier:", summary["supplier"])
        print("Material:", summary["material"])
        print("Quotes recorded:", summary["record_count"])

        print("\nPRICE RECORDS")
        for record in summary["records"]:
            date_str = str(record["date"] or "")[:10]
            print(
                f"Date: {date_str} | Quote #{record['quotation_id']} "
                f"| Price: ₹{record['price_per_kg']}/kg"
            )

        if summary["has_sufficient_history"]:
            pct = summary["percentage_change"]
            pct_str = f"{pct:+.2f}%" if pct is not None else "N/A"
            print(f"\nPrevious price: ₹{summary['previous_price']}/kg")
            print(f"Current price:  ₹{summary['current_price']}/kg")
            print(f"Change:         ₹{summary['price_change']:+.2f}/kg ({pct_str})")
            if summary["alert_triggered"]:
                print(summary["alert_message"])
        else:
            print(f"\nCurrent price: ₹{summary['current_price']}/kg")
            print("History note: Only 1 real quotation recorded; insufficient history for change comparison or alert.")

    print("\n" + "=" * 50)
    print("PRICE HISTORY COMPLETED")
    print("=" * 50)


if __name__ == "__main__":
    show_price_history()
