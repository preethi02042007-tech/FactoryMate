
import json
import re
import sqlite3

from database import get_connection
from quote_parser import MATERIAL_ALIASES


# ============================================================
# FACTORYMATE SHARED QUOTATION SERVICE
# Supports Telegram (text, voice, photo) and WhatsApp
# ============================================================

TELEGRAM_QUOTATION_CHANNELS = ("telegram", "voice", "photo")
ALLOWED_QUOTATION_CHANNELS = TELEGRAM_QUOTATION_CHANNELS + ("whatsapp",)


def _normalize_source_channel(source_channel):
    normalized = (source_channel or "").strip().lower()
    if normalized not in ALLOWED_QUOTATION_CHANNELS:
        raise ValueError("Unsupported quotation source channel.")
    return normalized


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
# RFQ LINKAGE HELPERS
# ============================================================


def _normalize_material_key(material_text):
    """Normalize material names using known aliases for safe exact matching."""

    if not material_text or not str(material_text).strip():
        return ""

    text = str(material_text).strip().lower()
    for standard_name, aliases in MATERIAL_ALIASES.items():
        if text == standard_name:
            return standard_name
        for alias in aliases:
            if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text):
                return standard_name
    return text


def _materials_match(rfq_material, quoted_material):
    """Return True when RFQ and quotation refer to the same normalized material."""

    rfq_key = _normalize_material_key(rfq_material)
    quote_key = _normalize_material_key(quoted_material)
    return bool(rfq_key and quote_key and rfq_key == quote_key)


def _validate_explicit_rfq_linkage(connection, rfq_id, supplier_id, material=None):
    """Validate that supplier_id is eligible and received a SENT delivery for rfq_id."""

    if supplier_id is None:
        raise PermissionError("Unregistered suppliers cannot link quotations to an RFQ.")

    supplier_row = connection.execute(
        "SELECT id, telegram_chat_id FROM suppliers WHERE id = ?",
        (supplier_id,),
    ).fetchone()
    if not supplier_row:
        raise ValueError("Registered supplier not found.")

    rfq_row = connection.execute(
        "SELECT * FROM rfqs WHERE id = ?",
        (rfq_id,),
    ).fetchone()
    if not rfq_row:
        raise ValueError(f"RFQ #{rfq_id} was not found.")

    if rfq_row["status"] not in ("SENT", "PARTIAL_FAILURE"):
        raise ValueError(
            f"RFQ #{rfq_id} is not open for supplier replies (status: {rfq_row['status']})."
        )

    if (
        supplier_row["telegram_chat_id"] is not None
        and rfq_row["owner_telegram_id"] is not None
        and int(supplier_row["telegram_chat_id"]) == int(rfq_row["owner_telegram_id"])
    ):
        raise PermissionError("Owner account cannot link a quotation to its own RFQ.")

    delivery_row = connection.execute(
        """
        SELECT id FROM rfq_deliveries
        WHERE rfq_id = ?
          AND supplier_id = ?
          AND delivery_status = 'SENT'
        LIMIT 1
        """,
        (rfq_id, supplier_id),
    ).fetchone()
    if not delivery_row:
        raise PermissionError(
            f"Supplier #{supplier_id} has no SENT delivery record for RFQ #{rfq_id}."
        )

    if material and not _materials_match(rfq_row["material"], material):
        raise ValueError(
            f"Quotation material '{material}' does not match RFQ #{rfq_id} material '{rfq_row['material']}'."
        )

    return dict(rfq_row)


def resolve_rfq_for_quotation(supplier_id, material=None, message_text=None):
    """Safely resolve a single unambiguous RFQ ID for an incoming supplier quotation.

    - Validates explicit 'RFQ #id' references against delivery & ownership records.
    - Leaves rfq_id as None if multiple RFQs match or if any check is ambiguous/invalid.
    """

    if supplier_id is None:
        return None

    text = str(message_text or "")
    explicit_ids = [
        int(match)
        for match in re.findall(r"\brfq\s*(?:#|:|-)?\s*(\d+)\b", text, re.IGNORECASE)
    ]
    unique_explicit_ids = list(dict.fromkeys(explicit_ids))

    connection = get_connection()
    try:
        if unique_explicit_ids:
            if len(unique_explicit_ids) > 1:
                return None

            candidate_id = unique_explicit_ids[0]
            try:
                _validate_explicit_rfq_linkage(
                    connection,
                    candidate_id,
                    supplier_id,
                    material=material,
                )
                return candidate_id
            except (ValueError, PermissionError):
                return None

        if not material or not str(material).strip():
            return None

        rows = connection.execute(
            """
            SELECT DISTINCT r.id, r.material, r.owner_telegram_id, s.telegram_chat_id
            FROM rfqs r
            JOIN rfq_deliveries d
                ON d.rfq_id = r.id
            JOIN suppliers s
                ON s.id = d.supplier_id
            WHERE d.supplier_id = ?
              AND d.delivery_status = 'SENT'
              AND r.status IN ('SENT', 'PARTIAL_FAILURE')
            ORDER BY r.id DESC
            """,
            (supplier_id,),
        ).fetchall()

        matching_ids = []
        for row in rows:
            if (
                row["telegram_chat_id"] is not None
                and row["owner_telegram_id"] is not None
                and int(row["telegram_chat_id"]) == int(row["owner_telegram_id"])
            ):
                continue
            if _materials_match(row["material"], material):
                matching_ids.append(row["id"])

        return matching_ids[0] if len(matching_ids) == 1 else None
    finally:
        connection.close()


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
    source_message_id=None,
    rfq_id=None,
    media_file_unique_id=None,
    extraction_metadata=None,
    confirmed_at=None,
):
    """
    Save a complete or incomplete supplier quotation.

    WhatsApp source_message_id prevents the same incoming
    Meta message from creating duplicate quotations.
    Telegram voice/photo quotations use media_file_unique_id
    for cross-restart deduplication once confirmed and saved.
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

    source_channel = _normalize_source_channel(source_channel)

    if source_channel == "whatsapp" and not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    if source_message_id is not None:
        source_message_id = str(source_message_id).strip()

        if not source_message_id:
            source_message_id = None

    if media_file_unique_id is not None:
        media_file_unique_id = str(media_file_unique_id).strip() or None

    if isinstance(extraction_metadata, dict):
        extraction_metadata = json.dumps(extraction_metadata, ensure_ascii=False)
    elif extraction_metadata is not None:
        extraction_metadata = str(extraction_metadata).strip() or None

    if confirmed_at is not None:
        confirmed_at = str(confirmed_at).strip() or None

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
            and source_channel in TELEGRAM_QUOTATION_CHANNELS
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

        if rfq_id is not None:
            rfq_id = int(rfq_id)
            _validate_explicit_rfq_linkage(
                connection,
                rfq_id,
                supplier_id,
                material=material,
            )

        # INSERT QUOTATION
        #
        # The partial unique index on
        # (source_channel, source_message_id) prevents duplicates.

        try:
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
                    source_message_id,
                    rfq_id,
                    media_file_unique_id,
                    extraction_metadata,
                    confirmed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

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
                    source_message_id,
                    rfq_id,
                    media_file_unique_id,
                    extraction_metadata,
                    confirmed_at,
                )
            )
        except sqlite3.IntegrityError as error:
            if media_file_unique_id is not None and "media_file_unique_id" in str(error):
                raise ValueError(
                    "A quotation has already been saved for this media file."
                ) from error
            raise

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

    source_channel = _normalize_source_channel(source_channel)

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


def get_quotation_by_media_file_unique_id(supplier_id, file_unique_id):
    """Retrieve a saved quotation matching a supplier's Telegram file_unique_id."""

    if supplier_id is None or file_unique_id is None:
        return None

    normalized_file_id = str(file_unique_id).strip()
    if not normalized_file_id:
        return None

    connection = get_connection()
    try:
        row = connection.execute(
            """
            SELECT *
            FROM quotations
            WHERE supplier_id = ?
              AND media_file_unique_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (int(supplier_id), normalized_file_id),
        ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


# ============================================================
# COMPLETE OR PARTIALLY UPDATE TELEGRAM QUOTATION
# ============================================================


def _update_incomplete_quotation_row(
    quotation_id,
    channel,
    owner_column,
    owner_value,
    gst=None,
    gst_rate=None,
    transport=None,
):
    """Shared incremental updater for incomplete Telegram or WhatsApp quotations."""

    if channel not in ALLOWED_QUOTATION_CHANNELS or owner_column not in ("telegram_chat_id", "sender_id"):
        raise ValueError("Unsupported quotation channel.")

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

        stored_channel = quotation["source_channel"]
        if channel == "telegram":
            if stored_channel not in TELEGRAM_QUOTATION_CHANNELS:
                raise PermissionError("This is not a Telegram quotation.")
        elif stored_channel != channel:
            raise PermissionError(
                f"This is not a {channel.title()} quotation."
            )

        stored_owner = quotation[owner_column]
        if channel == "whatsapp":
            authorized = stored_owner is not None and str(stored_owner) == str(owner_value)
        else:
            authorized = stored_owner == owner_value

        if not authorized:
            raise PermissionError(
                "You are not authorized to update this quotation."
            )

        if quotation["status"] != "INCOMPLETE":
            raise ValueError(
                "Only incomplete quotations can be updated."
            )

        incoming_gst = (
            str(gst).strip().title()
            if gst is not None and str(gst).strip()
            else None
        )
        merged_gst = (
            incoming_gst
            if incoming_gst in ("Included", "Extra")
            else quotation["gst"]
        )
        merged_gst_rate = (
            gst_rate
            if gst_rate is not None
            else quotation["gst_rate"]
        )
        merged_transport = (
            transport
            if transport is not None
            else quotation["transport"]
        )

        merged_gst, merged_gst_rate = _validate_gst(
            merged_gst,
            merged_gst_rate
        )
        merged_transport, merged_transport_status = _validate_transport(
            merged_transport,
            quotation["transport_status"]
        )

        missing_fields = _get_missing_fields(
            merged_gst,
            merged_gst_rate,
            merged_transport,
            merged_transport_status
        )

        status = "COMPLETE" if not missing_fields else "INCOMPLETE"

        connection.execute(
            f"""
            UPDATE quotations
            SET
                gst = ?,
                gst_rate = ?,
                transport = ?,
                transport_status = ?,
                status = ?,
                missing_fields = ?
            WHERE id = ?
            AND {owner_column} = ?
            AND source_channel = ?
            AND status = 'INCOMPLETE'
            """,
            (
                merged_gst,
                merged_gst_rate,
                merged_transport,
                merged_transport_status,
                status,
                json.dumps(missing_fields),
                quotation_id,
                str(owner_value) if channel == "whatsapp" else owner_value,
                stored_channel,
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


def update_incomplete_quotation_details(
    quotation_id,
    telegram_chat_id,
    gst=None,
    gst_rate=None,
    transport=None
):
    """Incrementally update an incomplete Telegram quotation without creating duplicates."""

    return _update_incomplete_quotation_row(
        quotation_id=quotation_id,
        channel="telegram",
        owner_column="telegram_chat_id",
        owner_value=telegram_chat_id,
        gst=gst,
        gst_rate=gst_rate,
        transport=transport,
    )


def update_incomplete_whatsapp_quotation_details(
    quotation_id,
    sender_id,
    gst=None,
    gst_rate=None,
    transport=None
):
    """Incrementally update an incomplete WhatsApp quotation without creating duplicates."""

    if not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    return _update_incomplete_quotation_row(
        quotation_id=quotation_id,
        channel="whatsapp",
        owner_column="sender_id",
        owner_value=str(sender_id),
        gst=gst,
        gst_rate=gst_rate,
        transport=transport,
    )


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

        if quotation["source_channel"] not in TELEGRAM_QUOTATION_CHANNELS:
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
            AND source_channel IN ('telegram', 'voice', 'photo')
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

    source_channel = _normalize_source_channel(source_channel)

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
