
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
    telegram_chat_id=None
):
    """Save a supplier quotation in the shared database."""

    if not supplier or not supplier.strip():
        raise ValueError("Supplier name is required.")

    if not material or not material.strip():
        raise ValueError("Material name is required.")

    if quantity_kg <= 0 or price_per_kg < 0:
        raise ValueError("Invalid quantity or price.")

    connection = get_connection()

    try:
        # Find supplier ID using Telegram account if not supplied.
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
                telegram_chat_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                telegram_chat_id
            )
        )

        connection.commit()

        return cursor.lastrowid

    finally:
        connection.close()


def get_all_quotations():
    """Retrieve all saved quotations."""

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
    """Retrieve one quotation using its ID."""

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
    """Retrieve quotations belonging to a supplier."""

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
    """Search quotations by material name."""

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
            "| Price:", quotation["price_per_kg"]
        )
