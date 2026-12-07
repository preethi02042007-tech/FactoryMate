
import json

from database import get_connection


# ============================================================
# FACTORYMATE SHARED QUOTATION SERVICE
# Supports Telegram and WhatsApp
# ============================================================


def _validate_gst(gst, gst_rate=None):
    """Validate GST status and percentage."""

    gst = (gst or "Unknown").strip().title()

    if gst not in ("Included", "Extra", "Unknown"):
        raise ValueError("GST must be Included, Extra, or Unknown.")

    if gst == "Extra":
        if gst_rate is None:
            return gst, None

        gst_rate = float(gst_rate)

        if gst_rate < 0:
            raise ValueError("GST percentage cannot be negative.")

    return gst, gst_rate


def _validate_transport(transport, transport_status=None):
    """Validate transport amount and determine its status."""

    if transport is not None:
        transport = float(transport)

        if transport < 0:
            raise ValueError("Transport cannot be negative.")

        transport_status = (
            "FREE" if transport == 0 else "KNOWN_AMOUNT"
        )

    elif transport_status == "EXTRA_AMOUNT_PENDING":
        pass

    else:
        transport_status = "UNKNOWN"

    return transport, transport_status


def _get_missing_fields(gst, gst_rate, transport, transport_status):
    """Calculate quotation fields that still need clarification."""

    missing_fields = []

    if gst not in ("Included", "Extra"):
        missing_fields.append("GST status")

    elif gst == "Extra" and gst_rate is None:
        missing_fields.append("GST percentage")

    if transport is None:
        missing_fields.append("Transport charges")

    return missing_fields


# ============================================================
# SAVE QUOTATION
# ============================================================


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
    transport_status=None,
    source_channel="telegram",
    sender_id=None,
    source_message_id=None
):
    """
    Save a complete or incomplete supplier quotation.

    WhatsApp source_message_id prevents the same incoming
    Meta message from creating duplicate quotations.
    """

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

    source_channel = (source_channel or "").strip().lower()

    if source_channel not in ("telegram", "whatsapp"):
        raise ValueError("Unsupported quotation source channel.")

    if source_channel == "whatsapp" and not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    if source_message_id is not None:
        source_message_id = str(source_message_id).strip()

        if not source_message_id:
            source_message_id = None

    gst, gst_rate = _validate_gst(gst, gst_rate)

    transport, transport_status = _validate_transport(
        transport,
        transport_status
    )

    missing_fields = _get_missing_fields(
        gst,
        gst_rate,
        transport,
        transport_status
    )

    status = "COMPLETE" if not missing_fields else "INCOMPLETE"

    connection = get_connection()

    try:

        # TELEGRAM SUPPLIER LOOKUP

        if (
            supplier_id is None
            and source_channel == "telegram"
            and telegram_chat_id is not None
        ):

            registered = connection.execute(
                """
                SELECT id
                FROM suppliers
                WHERE telegram_chat_id = ?
                """,
                (telegram_chat_id,)
            ).fetchone()

            if registered:
                supplier_id = registered["id"]

        # WHATSAPP SUPPLIER LOOKUP
        #
        # A sender ID is not automatically a phone number.
        # Synthetic or invalid test IDs must not cause quotation
        # saving to fail. Only valid Indian mobile numbers are
        # considered for supplier lookup.

        if (
            supplier_id is None
            and source_channel == "whatsapp"
            and sender_id
        ):

            from supplier_service import (
                get_supplier_by_whatsapp_number,
                normalize_phone_number
            )

            try:
                normalize_phone_number(sender_id)

            except ValueError:
                registered = None

            else:
                registered = get_supplier_by_whatsapp_number(sender_id)

            if registered:
                supplier_id = registered["id"]

        # INSERT QUOTATION
        #
        # The partial unique index on
        # (source_channel, source_message_id) prevents duplicates.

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
                transport_status,
                source_channel,
                sender_id,
                source_message_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

            ON CONFLICT(source_channel, source_message_id)
            WHERE source_message_id IS NOT NULL
            DO NOTHING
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
                transport_status,
                source_channel,
                str(sender_id) if sender_id is not None else None,
                source_message_id
            )
        )

        # RETRIEVE THE ORIGINAL OR NEW QUOTATION

        if source_message_id is not None:

            existing = connection.execute(
                """
                SELECT id, sender_id
                FROM quotations
                WHERE source_channel = ?
                AND source_message_id = ?
                """,
                (
                    source_channel,
                    source_message_id
                )
            ).fetchone()

            if existing is None:
                raise RuntimeError(
                    "Quotation could not be retrieved after saving."
                )

            # Never allow another WhatsApp sender to reuse
            # an existing message ID and access its quotation.

            if (
                source_channel == "whatsapp"
                and str(existing["sender_id"]) != str(sender_id)
            ):
                raise PermissionError(
                    "This message ID belongs to another WhatsApp sender."
                )

            quotation_id = existing["id"]

        else:
            quotation_id = cursor.lastrowid

        connection.commit()

        return quotation_id

    finally:
        connection.close()


# ============================================================
# LOOK UP QUOTATION BY SOURCE MESSAGE ID
# ============================================================


def get_quotation_by_source_message_id(
    source_message_id,
    source_channel="whatsapp"
):
    """
    Retrieve a quotation created from a particular incoming message.

    Used by webhook retry handling to recognize a quotation
    that was already saved.
    """

    if source_message_id is None:
        return None

    source_message_id = str(source_message_id).strip()

    if not source_message_id:
        return None

    source_channel = (source_channel or "").strip().lower()

    if source_channel not in ("telegram", "whatsapp"):
        raise ValueError("Unsupported quotation source channel.")

    connection = get_connection()

    try:

        row = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE source_channel = ?
            AND source_message_id = ?
            LIMIT 1
            """,
            (
                source_channel,
                source_message_id
            )
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


# ============================================================
# COMPLETE TELEGRAM QUOTATION
# ============================================================


def complete_quotation(
    quotation_id,
    telegram_chat_id,
    gst,
    gst_rate=None,
    transport=None
):
    """Complete an incomplete Telegram quotation."""

    gst, gst_rate = _validate_gst(gst, gst_rate)

    if gst == "Unknown":
        raise ValueError("GST status must be Included or Extra.")

    if gst == "Extra" and gst_rate is None:
        raise ValueError(
            "GST percentage is required when GST is Extra."
        )

    if transport is None:
        raise ValueError(
            "Transport amount is required. Enter 0 if transport is free."
        )

    transport, transport_status = _validate_transport(transport)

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
            raise ValueError("Quotation was not found.")

        if quotation["telegram_chat_id"] != telegram_chat_id:
            raise PermissionError(
                "You are not authorized to update this quotation."
            )

        if quotation["source_channel"] != "telegram":
            raise PermissionError(
                "This is not a Telegram quotation."
            )

        if quotation["status"] != "INCOMPLETE":
            raise ValueError(
                "Only incomplete quotations can be updated."
            )

        missing_fields = _get_missing_fields(
            gst,
            gst_rate,
            transport,
            transport_status
        )

        status = "COMPLETE" if not missing_fields else "INCOMPLETE"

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
            AND source_channel = 'telegram'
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

        return dict(updated) if updated else None

    finally:
        connection.close()


# ============================================================
# COMPLETE WHATSAPP QUOTATION
# ============================================================


def complete_whatsapp_quotation(
    quotation_id,
    sender_id,
    gst,
    gst_rate=None,
    transport=None
):
    """
    Complete an incomplete WhatsApp quotation.

    Only the same WhatsApp sender who owns the quotation
    can complete it.

    Repeating the same completion request is safe.
    Different details cannot overwrite a completed quotation.
    """

    if not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    gst, gst_rate = _validate_gst(gst, gst_rate)

    if gst == "Unknown":
        raise ValueError("GST status must be Included or Extra.")

    if gst == "Extra" and gst_rate is None:
        raise ValueError(
            "GST percentage is required when GST is Extra."
        )

    if transport is None:
        raise ValueError(
            "Transport amount is required. Enter 0 if transport is free."
        )

    transport, transport_status = _validate_transport(transport)

    connection = get_connection()

    try:

        quotation = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE id = ?
            AND source_channel = 'whatsapp'
            AND sender_id = ?
            """,
            (quotation_id, str(sender_id))
        ).fetchone()

        if not quotation:
            raise ValueError(
                "WhatsApp quotation was not found for this sender."
            )

        # IDEMPOTENT COMPLETION RETRY

        if quotation["status"] == "COMPLETE":

            same_details = (
                quotation["gst"] == gst
                and quotation["gst_rate"] == gst_rate
                and quotation["transport"] == transport
                and quotation["transport_status"] == transport_status
            )

            if same_details:
                return dict(quotation)

            raise ValueError(
                "This quotation is already complete. "
                "Its completed details cannot be changed."
            )

        if quotation["status"] != "INCOMPLETE":
            raise ValueError(
                "Only incomplete quotations can be updated."
            )

        missing_fields = _get_missing_fields(
            gst,
            gst_rate,
            transport,
            transport_status
        )

        status = "COMPLETE" if not missing_fields else "INCOMPLETE"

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
            AND source_channel = 'whatsapp'
            AND sender_id = ?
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
                str(sender_id)
            )
        )

        connection.commit()

        updated = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE id = ?
            AND source_channel = 'whatsapp'
            AND sender_id = ?
            """,
            (quotation_id, str(sender_id))
        ).fetchone()

        return dict(updated) if updated else None

    finally:
        connection.close()


# ============================================================
# GET ALL QUOTATIONS
# ============================================================


def get_all_quotations():

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM quotations
            ORDER BY id DESC
            """
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


# ============================================================
# GET QUOTATION BY ID
# ============================================================


def get_quotation_by_id(quotation_id):

    connection = get_connection()

    try:

        row = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE id = ?
            """,
            (quotation_id,)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


# ============================================================
# GET QUOTATIONS BY SUPPLIER
# ============================================================


def get_quotations_by_supplier(supplier_id):

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE supplier_id = ?
            ORDER BY id DESC
            """,
            (supplier_id,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


# ============================================================
# GET WHATSAPP QUOTATIONS BY SENDER
# ============================================================


def get_quotations_by_sender(sender_id, source_channel="whatsapp"):

    if not sender_id:
        raise ValueError("Sender ID is required.")

    if source_channel not in ("telegram", "whatsapp"):
        raise ValueError("Unsupported quotation source channel.")

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE sender_id = ?
            AND source_channel = ?
            ORDER BY id DESC
            """,
            (str(sender_id), source_channel)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


# ============================================================
# SEARCH QUOTATIONS BY MATERIAL
# ============================================================


def search_quotations_by_material(material):

    if not material or not material.strip():
        raise ValueError("Material name is required.")

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE LOWER(material) = LOWER(?)
            ORDER BY id DESC
            """,
            (material.strip(),)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


# ============================================================
# DIRECT TEST
# ============================================================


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
            "| Channel:", quotation.get("source_channel"),
            "| Status:", quotation["status"]
        )
