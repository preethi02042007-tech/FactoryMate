
import os
import re

from database import get_connection


# FACTORYMATE SUPPLIER SERVICE


def get_configured_owner_telegram_id():
    """Safely read FACTORYMATE_OWNER_TELEGRAM_ID without exposing it."""

    raw = os.getenv("FACTORYMATE_OWNER_TELEGRAM_ID")
    if raw is None or not str(raw).strip():
        return None
    try:
        owner_id = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return owner_id if owner_id != 0 else None


def validate_telegram_chat_id(chat_id):
    """Validate that a supplier Telegram account ID is a positive integer."""

    if chat_id is None or isinstance(chat_id, bool):
        raise ValueError("Invalid Telegram account ID.")
    raw = str(chat_id).strip()
    if not raw:
        raise ValueError("Invalid Telegram account ID.")
    try:
        parsed = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Telegram account ID must be a numeric ID.") from exc
    if parsed <= 0:
        raise ValueError("Telegram account ID must be a positive number.")
    return parsed


def mask_telegram_id(chat_id):
    """Mask a Telegram ID for safe display and logging."""

    if chat_id is None or str(chat_id).strip() == "":
        return "Not linked"
    text = str(chat_id).strip()
    if len(text) <= 4:
        return "****"
    return "****" + text[-4:]


def is_sample_supplier(
    supplier_name=None,
    company_name=None,
    original_message=None,
):
    """Return True when a supplier or quotation record is explicitly marked as sample/test data."""

    message_text = str(original_message or "")
    name_text = str(supplier_name or "").strip().casefold()
    company_text = str(company_name or "").strip().casefold()

    if "SAMPLE/TEST DATA".casefold() in message_text.casefold():
        return True

    return name_text.startswith("sample") or company_text.startswith("sample")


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


def validate_supplier_registration(
    supplier_name,
    company_name=None,
    phone_number=None,
    telegram_chat_id=None,
    owner_telegram_id=None,
):
    """Validate supplier registration inputs without modifying the database."""

    if not isinstance(supplier_name, str):
        raise ValueError("Supplier name cannot be empty.")

    supplier_name_clean = supplier_name.strip()
    if not supplier_name_clean:
        raise ValueError("Supplier name cannot be empty.")

    company_clean = company_name.strip() if isinstance(company_name, str) and company_name.strip() else None

    normalized_phone = None
    if phone_number is not None and str(phone_number).strip():
        normalized_phone = normalize_phone_number(phone_number)
        existing = find_supplier_by_normalized_phone(normalized_phone)
        if existing:
            raise ValueError("Supplier phone number already exists.")
        normalized_phone = "+" + normalized_phone

    validated_chat_id = None
    if telegram_chat_id is not None and str(telegram_chat_id).strip():
        validated_chat_id = validate_telegram_chat_id(telegram_chat_id)
        effective_owner = (
            owner_telegram_id
            if owner_telegram_id is not None
            else get_configured_owner_telegram_id()
        )
        if effective_owner is not None and validated_chat_id == int(effective_owner):
            raise ValueError(
                "The configured factory owner Telegram account cannot be registered as a supplier."
            )
        existing_tg = get_supplier_by_telegram_id(validated_chat_id)
        if existing_tg:
            raise ValueError(
                "This Telegram account is already linked to another supplier."
            )

    return {
        "supplier_name": supplier_name_clean,
        "company_name": company_clean,
        "phone_number": normalized_phone,
        "telegram_chat_id": validated_chat_id,
    }


def register_supplier(
    supplier_name,
    company_name=None,
    phone_number=None,
    telegram_chat_id=None,
    owner_telegram_id=None,
):
    """Register a new supplier."""

    validated = validate_supplier_registration(
        supplier_name=supplier_name,
        company_name=company_name,
        phone_number=phone_number,
        telegram_chat_id=telegram_chat_id,
        owner_telegram_id=owner_telegram_id,
    )

    connection = get_connection()

    try:
        cursor = connection.execute(
            """
            INSERT INTO suppliers (
                supplier_name,
                company_name,
                phone_number,
                telegram_chat_id
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                validated["supplier_name"],
                validated["company_name"],
                validated["phone_number"],
                validated["telegram_chat_id"],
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


def validate_telegram_link(supplier_id, chat_id, owner_telegram_id=None):
    """Validate linking a Telegram account to a supplier without modifying the database."""

    try:
        sup_id = int(supplier_id)
        if sup_id <= 0:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError("Supplier ID must be a positive number.") from exc

    validated_chat_id = validate_telegram_chat_id(chat_id)

    effective_owner = (
        owner_telegram_id
        if owner_telegram_id is not None
        else get_configured_owner_telegram_id()
    )
    if effective_owner is not None and validated_chat_id == int(effective_owner):
        raise ValueError(
            "The configured factory owner Telegram account cannot be linked as a supplier."
        )

    connection = get_connection()
    try:
        supplier = connection.execute(
            "SELECT * FROM suppliers WHERE id = ?",
            (sup_id,)
        ).fetchone()

        if not supplier:
            raise ValueError("Supplier not found.")

        if supplier["telegram_chat_id"] == validated_chat_id:
            raise ValueError("This Telegram account is already linked to this supplier.")

        if supplier["telegram_chat_id"] is not None:
            raise ValueError(
                "This supplier already has a linked Telegram account."
            )

        existing = connection.execute(
            """
            SELECT id FROM suppliers
            WHERE telegram_chat_id = ? AND id != ?
            """,
            (validated_chat_id, sup_id)
        ).fetchone()

        if existing:
            raise ValueError(
                "This Telegram account is linked to another supplier."
            )

        return dict(supplier), validated_chat_id
    finally:
        connection.close()


def link_telegram_account(supplier_id, chat_id, owner_telegram_id=None):
    """Link a Telegram account to a registered supplier."""

    supplier, validated_chat_id = validate_telegram_link(
        supplier_id=supplier_id,
        chat_id=chat_id,
        owner_telegram_id=owner_telegram_id,
    )

    connection = get_connection()

    try:
        connection.execute(
            """
            UPDATE suppliers
            SET telegram_chat_id = ?
            WHERE id = ? AND telegram_chat_id IS NULL
            """,
            (validated_chat_id, supplier["id"])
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
