
from datetime import datetime, timezone
import inspect
import json
import logging
import os
import re

from database import get_connection
from message_service import save_message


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


# ============================================================
# SUPPLIER CONSENT & LANGUAGE PREFERENCES (B2)
# ============================================================

ALLOWED_SUPPLIER_LANGUAGES = ("en", "hi")
CONSENT_OPTIN_REPLY = (
    "Thank you! You are now opted in to receive FactoryMate RFQ requests on Telegram. "
    "Reply STOP at any time to opt out."
)
CONSENT_STOP_REPLY = (
    "You have been opted out of RFQs. Reply OPTIN if you wish to re-subscribe later."
)
CONSENT_STOP_ACTIVE_QUOTE_REPLY = "You are opted out of RFQs. Your open quote is unchanged."


def build_optin_invitation_message():
    """Return plain-Python supplier opt-in invitation text (no LLM, no private data)."""

    return (
        "Hello! FactoryMate can send you manufacturing material RFQs through Telegram. "
        "Participation is voluntary, and receiving this invitation does not opt you in. "
        "If you agree to receive RFQs, reply OPTIN. "
        "To stop receiving RFQs at any time, reply STOP."
    )


def _require_owner_id(owner_telegram_id):
    configured_owner = get_configured_owner_telegram_id()
    if configured_owner is None:
        raise PermissionError(
            "FACTORYMATE_OWNER_TELEGRAM_ID is not configured."
        )
    if (
        owner_telegram_id is None
        or isinstance(owner_telegram_id, bool)
    ):
        raise PermissionError(
            "Unauthorized: only the configured factory owner can perform this action."
        )
    try:
        actor_int = int(owner_telegram_id)
    except (TypeError, ValueError) as exc:
        raise PermissionError(
            "Unauthorized: only the configured factory owner can perform this action."
        ) from exc
    if actor_int != int(configured_owner):
        raise PermissionError(
            "Unauthorized: only the configured factory owner can perform this action."
        )
    return int(configured_owner)


def _parse_positive_supplier_id(supplier_id):
    if supplier_id is None or isinstance(supplier_id, bool):
        raise ValueError("Supplier ID must be a positive integer.")
    try:
        sup_id = int(str(supplier_id).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Supplier ID must be a positive integer.") from exc
    if sup_id <= 0:
        raise ValueError("Supplier ID must be a positive integer.")
    return sup_id


def _log_consent_audit_event(
    event_type,
    supplier_id,
    telegram_chat_id=None,
    *,
    direction="out",
):
    """Record a masked consent audit event via logging and the existing messages table."""

    masked_id = mask_telegram_id(telegram_chat_id)
    timestamp_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "event_type": str(event_type),
        "timestamp_utc": timestamp_utc,
        "masked_telegram_id": masked_id,
        "supplier_id": int(supplier_id) if supplier_id is not None else None,
    }
    logging.info(
        "Consent audit: event=%s supplier_id=%s telegram=%s timestamp_utc=%s",
        payload["event_type"],
        payload["supplier_id"],
        masked_id,
        timestamp_utc,
    )
    save_message(
        chat_id=None,
        direction=direction,
        kind="consent_audit",
        text=json.dumps(payload, ensure_ascii=False),
        channel="telegram",
        sender_id=masked_id,
    )
    return payload


def get_unique_supplier_by_telegram_id(chat_id):
    """Return (supplier_dict, None) only when chat_id uniquely matches a non-owner supplier."""

    try:
        parsed_chat_id = validate_telegram_chat_id(chat_id)
    except ValueError:
        return None, "invalid_chat_id"

    owner_id = get_configured_owner_telegram_id()
    if owner_id is not None and parsed_chat_id == int(owner_id):
        return None, "owner_account"

    connection = get_connection()
    try:
        rows = connection.execute(
            "SELECT * FROM suppliers WHERE telegram_chat_id = ? ORDER BY id",
            (parsed_chat_id,),
        ).fetchall()
    finally:
        connection.close()

    if not rows:
        return None, "unlinked_account"
    if len(rows) > 1:
        return None, "ambiguous_link"
    return dict(rows[0]), None


async def send_optin_invitation(supplier_id, owner_telegram_id, send_callable):
    """Send an explicit owner-initiated opt-in invitation without auto-opting in."""

    _require_owner_id(owner_telegram_id)
    sup_id = _parse_positive_supplier_id(supplier_id)

    supplier = get_supplier_by_id(sup_id)
    if not supplier:
        raise ValueError(f"Supplier #{sup_id} was not found.")

    raw_chat_id = supplier.get("telegram_chat_id")
    if raw_chat_id is None:
        raise ValueError(
            f"Supplier #{sup_id} does not have a linked Telegram chat ID."
        )
    try:
        target_chat_id = validate_telegram_chat_id(raw_chat_id)
    except ValueError as exc:
        raise ValueError(
            f"Supplier #{sup_id} has an invalid linked Telegram chat ID."
        ) from exc

    owner_id = get_configured_owner_telegram_id()
    if owner_id is not None and target_chat_id == int(owner_id):
        raise ValueError(
            "Cannot send a supplier invitation to the configured factory owner account."
        )

    invite_text = build_optin_invitation_message()
    result = send_callable(target_chat_id, invite_text)
    if inspect.isawaitable(result):
        await result

    save_message(
        chat_id=target_chat_id,
        direction="out",
        kind="optin_invite",
        text=invite_text,
        channel="telegram",
    )
    audit = _log_consent_audit_event(
        "CONSENT_INVITE_SENT",
        sup_id,
        target_chat_id,
        direction="out",
    )
    return {
        "supplier": get_supplier_by_id(sup_id),
        "invite_text": invite_text,
        "audit": audit,
    }


def record_supplier_opt_in(chat_id):
    """Record explicit OPTIN confirmation from a uniquely linked non-owner supplier."""

    supplier, reason = get_unique_supplier_by_telegram_id(chat_id)
    if supplier is None:
        logging.info(
            "Ignored OPTIN message from %s (reason=%s).",
            mask_telegram_id(chat_id),
            reason,
        )
        return {"accepted": False, "reason": reason, "supplier": None}

    parsed_chat_id = int(supplier["telegram_chat_id"])
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT * FROM suppliers WHERE telegram_chat_id = ? ORDER BY id",
            (parsed_chat_id,),
        ).fetchall()
        if len(rows) != 1:
            connection.rollback()
            ambiguous_reason = "ambiguous_link" if len(rows) > 1 else "unlinked_account"
            logging.info(
                "Ignored OPTIN message from %s (reason=%s).",
                mask_telegram_id(chat_id),
                ambiguous_reason,
            )
            return {"accepted": False, "reason": ambiguous_reason, "supplier": None}

        row = rows[0]
        already_opted_in = int(row["opted_in"] or 0) == 1
        if already_opted_in and row["opt_in_confirmed_at"]:
            confirmed_at = row["opt_in_confirmed_at"]
        else:
            confirmed_at = now_utc

        connection.execute(
            """
            UPDATE suppliers
            SET opted_in = 1, opt_in_confirmed_at = ?
            WHERE id = ?
            """,
            (confirmed_at, row["id"]),
        )
        connection.commit()
        updated = dict(
            connection.execute(
                "SELECT * FROM suppliers WHERE id = ?",
                (row["id"],),
            ).fetchone()
        )
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()

    audit = _log_consent_audit_event(
        "SUPPLIER_OPTIN_ACCEPTED",
        updated["id"],
        parsed_chat_id,
        direction="in",
    )
    return {
        "accepted": True,
        "already_opted_in": already_opted_in,
        "supplier": updated,
        "audit": audit,
    }


def record_supplier_opt_out(chat_id):
    """Record explicit STOP opt-out from a uniquely linked non-owner supplier, preserving history."""

    supplier, reason = get_unique_supplier_by_telegram_id(chat_id)
    if supplier is None:
        logging.info(
            "Ignored STOP message from %s (reason=%s).",
            mask_telegram_id(chat_id),
            reason,
        )
        return {"accepted": False, "reason": reason, "supplier": None}

    parsed_chat_id = int(supplier["telegram_chat_id"])

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT * FROM suppliers WHERE telegram_chat_id = ? ORDER BY id",
            (parsed_chat_id,),
        ).fetchall()
        if len(rows) != 1:
            connection.rollback()
            ambiguous_reason = "ambiguous_link" if len(rows) > 1 else "unlinked_account"
            logging.info(
                "Ignored STOP message from %s (reason=%s).",
                mask_telegram_id(chat_id),
                ambiguous_reason,
            )
            return {"accepted": False, "reason": ambiguous_reason, "supplier": None}

        row = rows[0]
        already_opted_out = int(row["opted_in"] or 0) == 0
        connection.execute(
            """
            UPDATE suppliers
            SET opted_in = 0
            WHERE id = ?
            """,
            (row["id"],),
        )
        connection.commit()
        updated = dict(
            connection.execute(
                "SELECT * FROM suppliers WHERE id = ?",
                (row["id"],),
            ).fetchone()
        )
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()

    audit = _log_consent_audit_event(
        "SUPPLIER_STOP_ACCEPTED",
        updated["id"],
        parsed_chat_id,
        direction="in",
    )
    return {
        "accepted": True,
        "already_opted_out": already_opted_out,
        "supplier": updated,
        "audit": audit,
    }


def set_supplier_opted_out_by_owner(supplier_id, owner_telegram_id):
    """Manually opt out a supplier on explicit owner command while preserving consent history."""

    _require_owner_id(owner_telegram_id)
    sup_id = _parse_positive_supplier_id(supplier_id)

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM suppliers WHERE id = ?",
            (sup_id,),
        ).fetchone()
        if not row:
            connection.rollback()
            raise ValueError(f"Supplier #{sup_id} was not found.")

        connection.execute(
            "UPDATE suppliers SET opted_in = 0 WHERE id = ?",
            (sup_id,),
        )
        connection.commit()
        updated = dict(
            connection.execute(
                "SELECT * FROM suppliers WHERE id = ?",
                (sup_id,),
            ).fetchone()
        )
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()

    _log_consent_audit_event(
        "OWNER_OPTOUT",
        updated["id"],
        updated.get("telegram_chat_id"),
        direction="out",
    )
    return updated


def set_supplier_language(supplier_id, language, owner_telegram_id):
    """Update preferred_language ('en' or 'hi') for a supplier on explicit owner command."""

    _require_owner_id(owner_telegram_id)
    sup_id = _parse_positive_supplier_id(supplier_id)

    normalized_lang = str(language or "").strip().lower()
    if normalized_lang not in ALLOWED_SUPPLIER_LANGUAGES:
        raise ValueError("Invalid language. Allowed values: 'en' or 'hi'.")

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM suppliers WHERE id = ?",
            (sup_id,),
        ).fetchone()
        if not row:
            connection.rollback()
            raise ValueError(f"Supplier #{sup_id} was not found.")

        connection.execute(
            "UPDATE suppliers SET preferred_language = ? WHERE id = ?",
            (normalized_lang, sup_id),
        )
        connection.commit()
        updated = dict(
            connection.execute(
                "SELECT * FROM suppliers WHERE id = ?",
                (sup_id,),
            ).fetchone()
        )
        return updated
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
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
