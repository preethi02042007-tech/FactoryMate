
import json

from database import get_connection


# FACTORYMATE QUOTATION SERVICE


def save_quotation(
    supplier,
    material,
    quantity_kg,
    price_per_kg,
    gst=None,
    gst_rate=None,
    transport=None,
    original_message=None,
    supplier_id=None,
    chat_id=None,
    telegram_chat_id=None,
    transport_status=None
):
    """Save complete or incomplete supplier quotations safely."""

    if not supplier or not supplier.strip():
        raise ValueError("Supplier name is required.")

    if not material or not material.strip():
        raise ValueError("Material name is required.")

    if quantity_kg is None or float(quantity_kg) <= 0:
        raise ValueError("Valid quantity is required.")

    if price_per_kg is None or float(price_per_kg) < 0:
        raise ValueError("Valid price per kg is required.")

    quantity_kg = float(quantity_kg)
    price_per_kg = float(price_per_kg)

    gst = (gst or "Unknown").strip().title()

    missing_fields = []

    if gst not in ("Included", "Extra"):
        missing_fields.append("GST status")

    elif gst == "Extra" and gst_rate is None:
        missing_fields.append("GST percentage")

    if transport is not None:

        transport = float(transport)

        if transport < 0:
            raise ValueError("Transport cannot be negative.")

        transport_status = (
            "FREE" if transport == 0 else "KNOWN_AMOUNT"
        )

    elif transport_status == "EXTRA_AMOUNT_PENDING":

        missing_fields.append("Transport charges")

    else:

        transport_status = "UNKNOWN"
        missing_fields.append("Transport charges")

    status = (
        "COMPLETE"
        if not missing_fields
        else "INCOMPLETE"
    )

    connection = get_connection()

    try:

        if supplier_id is None and telegram_chat_id is not None:

            registered = connection.execute(
                """
                SELECT id FROM suppliers
                WHERE telegram_chat_id = ?
                """,
                (telegram_chat_id,)
            ).fetchone()

            if registered:
                supplier_id = registered["id"]

        cursor = connection.execute(
            """
            INSERT INTO quotations (
                chat_id,
                supplier,
                material,
                quantity_kg,
                price_per_kg,
                gst,
                gst_rate,
                transport,
                original_message,
                supplier_id,
                telegram_chat_id,
                status,
                missing_fields,
                transport_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                supplier.strip(),
                material.strip(),
                quantity_kg,
                price_per_kg,
                gst,
                gst_rate,
                transport,
                original_message,
                supplier_id,
                telegram_chat_id,
                status,
                json.dumps(missing_fields),
                transport_status
            )
        )

        connection.commit()

        return cursor.lastrowid

    finally:
        connection.close()


def complete_quotation(
    quotation_id,
    telegram_chat_id,
    gst,
    gst_rate=None,
    transport=None
):
    """
    Update an existing incomplete quotation.

    Only the Telegram account linked to the quotation
    can complete it. No new quotation is created.
    """

    gst = (gst or "").strip().title()

    if gst not in ("Included", "Extra"):
        raise ValueError(
            "GST status must be Included or Extra."
        )

    if gst == "Extra":

        if gst_rate is None:
            raise ValueError(
                "GST percentage is required when GST is Extra."
            )

        gst_rate = float(gst_rate)

        if gst_rate < 0:
            raise ValueError(
                "GST percentage cannot be negative."
            )

    if transport is None:
        raise ValueError(
            "Transport amount is required. Enter 0 if transport is free."
        )

    transport = float(transport)

    if transport < 0:
        raise ValueError(
            "Transport cannot be negative."
        )

    transport_status = (
        "FREE" if transport == 0 else "KNOWN_AMOUNT"
    )

    missing_fields = []

    connection = get_connection()

    try:

        quotation = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE id = ?
            """,
            (quotation_id,)
        ).fetchone()

        if not quotation:
            raise ValueError(
                "Quotation was not found."
            )

        if quotation["telegram_chat_id"] != telegram_chat_id:
            raise PermissionError(
                "You are not authorized to update this quotation."
            )

        if quotation["status"] != "INCOMPLETE":
            raise ValueError(
                "Only incomplete quotations can be updated."
            )

        if gst == "Extra" and gst_rate is None:
            missing_fields.append("GST percentage")

        if transport is None:
            missing_fields.append("Transport charges")

        status = (
            "COMPLETE"
            if not missing_fields
            else "INCOMPLETE"
        )

        connection.execute(
            """
            UPDATE quotations
            SET
                gst = ?,
                gst_rate = ?,
                transport = ?,
                transport_status = ?,
                status = ?,
                missing_fields = ?
            WHERE id = ?
            AND telegram_chat_id = ?
            AND status = 'INCOMPLETE'
            """,
            (
                gst,
                gst_rate,
                transport,
                transport_status,
                status,
                json.dumps(missing_fields),
                quotation_id,
                telegram_chat_id
            )
        )

        connection.commit()

        updated = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE id = ?
            """,
            (quotation_id,)
        ).fetchone()

        return dict(updated)

    finally:
        connection.close()


def get_all_quotations():

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT * FROM quotations
            ORDER BY id DESC
            """
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_quotation_by_id(quotation_id):

    connection = get_connection()

    try:

        row = connection.execute(
            """
            SELECT * FROM quotations
            WHERE id = ?
            """,
            (quotation_id,)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


def get_quotations_by_supplier(supplier_id):

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT * FROM quotations
            WHERE supplier_id = ?
            ORDER BY id DESC
            """,
            (supplier_id,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def search_quotations_by_material(material):

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT * FROM quotations
            WHERE LOWER(material) = LOWER(?)
            ORDER BY id DESC
            """,
            (material.strip(),)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


if __name__ == "__main__":

    quotations = get_all_quotations()

    print("FACTORYMATE QUOTATION SERVICE")
    print("Saved quotations:", len(quotations))

    for quotation in quotations:

        print(
            "ID:", quotation["id"],
            "| Supplier:", quotation["supplier"],
            "| Material:", quotation["material"],
            "| Price:", quotation["price_per_kg"],
            "| Status:", quotation["status"]
        )
