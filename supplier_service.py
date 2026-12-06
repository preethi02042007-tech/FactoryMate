
import re

from database import get_connection


# FACTORYMATE SUPPLIER SERVICE


def normalize_phone_number(phone_number):
    """
    Normalize an Indian mobile number to 91XXXXXXXXXX.

    Accepts:
    +91XXXXXXXXXX
    91XXXXXXXXXX
    0XXXXXXXXXX
    XXXXXXXXXX

    Returns the normalized number as digits only.
    """

    if phone_number is None:
        raise ValueError("Phone number is required.")

    digits = re.sub(r"\D", "", str(phone_number))

    if digits.startswith("0091"):
        digits = digits[2:]

    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]

    if len(digits) == 10:
        digits = "91" + digits

    if (
        len(digits) != 12
        or not digits.startswith("91")
        or digits[2] not in "6789"
    ):
        raise ValueError("Invalid Indian mobile number.")

    return digits


def find_supplier_by_normalized_phone(phone_number):
    """Find a supplier using normalized Indian phone numbers."""

    normalized = normalize_phone_number(phone_number)

    connection = get_connection()

    try:
        rows = connection.execute("""
            SELECT *
            FROM suppliers
            WHERE phone_number IS NOT NULL
        """).fetchall()

        matches = []

        for row in rows:
            try:
                stored_number = normalize_phone_number(
                    row["phone_number"]
                )
            except ValueError:
                continue

            if stored_number == normalized:
                matches.append(dict(row))

        if len(matches) > 1:
            raise ValueError(
                "Multiple suppliers have the same normalized phone number."
            )

        return matches[0] if matches else None

    finally:
        connection.close()


def register_supplier(
    supplier_name,
    company_name=None,
    phone_number=None
):
    """Register a new supplier."""

    if not isinstance(supplier_name, str):
        raise ValueError("Supplier name cannot be empty.")

    supplier_name = supplier_name.strip()

    if not supplier_name:
        raise ValueError("Supplier name cannot be empty.")

    if company_name:
        company_name = company_name.strip()

    normalized_phone = None

    if phone_number:
        normalized_phone = normalize_phone_number(phone_number)

        existing = find_supplier_by_normalized_phone(
            normalized_phone
        )

        if existing:
            raise ValueError(
                "Supplier phone number already exists."
            )

        # Store Indian numbers in one consistent format.
        normalized_phone = "+" + normalized_phone

    connection = get_connection()

    try:
        cursor = connection.execute(
            """
            INSERT INTO suppliers (
                supplier_name,
                company_name,
                phone_number
            )
            VALUES (?, ?, ?)
            """,
            (
                supplier_name,
                company_name,
                normalized_phone
            )
        )

        connection.commit()

        return cursor.lastrowid

    finally:
        connection.close()


def get_all_suppliers():
    """Retrieve all registered suppliers."""

    connection = get_connection()

    try:
        rows = connection.execute(
            "SELECT * FROM suppliers ORDER BY id"
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_supplier_by_id(supplier_id):
    """Find a supplier using supplier ID."""

    connection = get_connection()

    try:
        row = connection.execute(
            "SELECT * FROM suppliers WHERE id = ?",
            (supplier_id,)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


def search_supplier_by_phone(phone_number):
    """Search for a supplier using a normalized phone number."""

    return find_supplier_by_normalized_phone(phone_number)


def get_supplier_by_whatsapp_number(phone_number):
    """Identify an existing supplier using their WhatsApp number."""

    return find_supplier_by_normalized_phone(phone_number)


def get_supplier_by_telegram_id(chat_id):
    """Find a supplier linked to a Telegram account."""

    connection = get_connection()

    try:
        row = connection.execute(
            "SELECT * FROM suppliers WHERE telegram_chat_id = ?",
            (chat_id,)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


def link_telegram_account(supplier_id, chat_id):
    """Link a Telegram account to a registered supplier."""

    connection = get_connection()

    try:
        supplier = connection.execute(
            "SELECT id FROM suppliers WHERE id = ?",
            (supplier_id,)
        ).fetchone()

        if not supplier:
            raise ValueError("Supplier not found.")

        existing = connection.execute(
            """
            SELECT id FROM suppliers
            WHERE telegram_chat_id = ? AND id != ?
            """,
            (chat_id, supplier_id)
        ).fetchone()

        if existing:
            raise ValueError(
                "This Telegram account is linked to another supplier."
            )

        connection.execute(
            """
            UPDATE suppliers
            SET telegram_chat_id = ?
            WHERE id = ?
            """,
            (chat_id, supplier_id)
        )

        connection.commit()

        return True

    finally:
        connection.close()


if __name__ == "__main__":

    suppliers = get_all_suppliers()

    print("FACTORYMATE SUPPLIER SERVICE")
    print("Registered suppliers:", len(suppliers))

    for supplier in suppliers:
        print(
            supplier["id"],
            supplier["supplier_name"],
            supplier["company_name"]
        )
