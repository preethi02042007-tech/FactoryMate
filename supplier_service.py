
import sqlite3

from database import get_connection


# FACTORYMATE SUPPLIER SERVICE


def register_supplier(
    supplier_name,
    company_name=None,
    phone_number=None
):
    """Register a new supplier."""

    supplier_name = supplier_name.strip()

    if not supplier_name:
        raise ValueError("Supplier name cannot be empty.")

    if company_name:
        company_name = company_name.strip()

    if phone_number:
        phone_number = phone_number.strip()

    connection = get_connection()

    try:
        if phone_number:
            existing = connection.execute(
                "SELECT id FROM suppliers WHERE phone_number = ?",
                (phone_number,)
            ).fetchone()

            if existing:
                raise ValueError("Supplier phone number already exists.")

        cursor = connection.execute(
            """
            INSERT INTO suppliers (
                supplier_name,
                company_name,
                phone_number
            )
            VALUES (?, ?, ?)
            """,
            (supplier_name, company_name, phone_number)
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
    """Search for a supplier using phone number."""

    connection = get_connection()

    try:
        row = connection.execute(
            "SELECT * FROM suppliers WHERE phone_number = ?",
            (phone_number.strip(),)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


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
