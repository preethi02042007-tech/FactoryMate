import inspect

from database import get_connection
from message_service import save_message
from supplier_service import get_all_suppliers, is_sample_supplier


# ============================================================
# FACTORYMATE AUTO-RFQ SERVICE
# ============================================================


def _validate_non_empty(value, field_label):
    if value is None or not str(value).strip():
        raise ValueError(f"{field_label} is required.")
    return str(value).strip()


def _parse_valid_telegram_id(raw_id):
    if raw_id is None or isinstance(raw_id, bool):
        return None
    try:
        parsed = int(raw_id)
    except (TypeError, ValueError):
        return None
    return parsed if parsed != 0 else None


def get_eligible_rfq_recipients(owner_telegram_id=None):
    """Return eligible registered suppliers and excluded entries without exposing raw IDs."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    suppliers = get_all_suppliers()

    eligible = []
    excluded = []

    for supplier in suppliers:
        label = supplier.get("company_name") or supplier.get("supplier_name") or f"Supplier #{supplier['id']}"

        if is_sample_supplier(
            supplier_name=supplier.get("supplier_name"),
            company_name=supplier.get("company_name"),
        ):
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "reason": "Sample/test supplier excluded",
            })
            continue

        chat_id = _parse_valid_telegram_id(supplier.get("telegram_chat_id"))
        if chat_id is None:
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "reason": "No valid Telegram chat ID linked",
            })
            continue

        if owner_id is not None and chat_id == owner_id:
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "reason": "Linked to factory owner Telegram account",
            })
            continue

        if int(supplier.get("opted_in") or 0) != 1:
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "reason": "Supplier has not opted in to Telegram RFQs",
            })
            continue

        eligible.append({
            "supplier_id": supplier["id"],
            "supplier_name": supplier.get("supplier_name"),
            "company_name": supplier.get("company_name"),
            "display_name": label,
            "telegram_chat_id": chat_id,
        })

    return {
        "eligible": eligible,
        "excluded": excluded,
    }


def create_rfq_draft(
    owner_telegram_id,
    material,
    quantity,
    specifications=None,
    required_by_date=None,
):
    """Create a DRAFT RFQ after validating required procurement details."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise ValueError("A valid owner Telegram ID is required.")

    material_clean = _validate_non_empty(material, "Material")
    quantity_clean = _validate_non_empty(quantity, "Quantity")
    required_by_clean = _validate_non_empty(required_by_date, "Required-by date")
    specs_clean = (
        str(specifications).strip()
        if specifications is not None and str(specifications).strip()
        else "Standard specification"
    )

    connection = get_connection()
    try:
        cursor = connection.execute(
            """
            INSERT INTO rfqs (
                owner_telegram_id,
                material,
                quantity,
                specifications,
                required_by_date,
                status
            )
            VALUES (?, ?, ?, ?, ?, 'DRAFT')
            """,
            (
                owner_id,
                material_clean,
                quantity_clean,
                specs_clean,
                required_by_clean,
            ),
        )
        connection.commit()
        rfq_id = cursor.lastrowid
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(row)
    finally:
        connection.close()


def get_rfq_by_id(rfq_id):
    """Fetch a single RFQ record by ID."""

    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def get_recent_rfqs(limit=10):
    """List recent RFQs with delivery counts."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT
                r.*,
                SUM(CASE WHEN d.delivery_status = 'SENT' THEN 1 ELSE 0 END) AS sent_count,
                SUM(CASE WHEN d.delivery_status = 'FAILED' THEN 1 ELSE 0 END) AS failed_count
            FROM rfqs r
            LEFT JOIN rfq_deliveries d
                ON r.id = d.rfq_id
            GROUP BY r.id
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_rfq_deliveries(rfq_id):
    """Fetch recorded delivery attempts for an RFQ."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT id, rfq_id, supplier_id, supplier_name, delivery_status, error_message, sent_at
            FROM rfq_deliveries
            WHERE rfq_id = ?
            ORDER BY id
            """,
            (rfq_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def format_rfq_message(rfq):
    """Format the supplier-facing RFQ text."""

    return (
        f"REQUEST FOR QUOTATION (RFQ #{rfq['id']})\n\n"
        f"Material: {rfq['material']}\n"
        f"Quantity: {rfq['quantity']}\n"
        f"Specifications: {rfq['specifications']}\n"
        f"Required by: {rfq['required_by_date']}\n\n"
        "Please reply with:\n"
        "1. Rate per kg\n"
        "2. GST (Included or Extra %)\n"
        "3. Transport charges (or Free)\n"
        "4. Delivery timeline"
    )


def format_rfq_preview(rfq, recipient_summary):
    """Render an owner-facing preview before explicit send confirmation."""

    eligible = recipient_summary["eligible"]
    excluded = recipient_summary["excluded"]

    lines = [
        f"RFQ PREVIEW (Draft #{rfq['id']})",
        "",
        "Message to send:",
        "---",
        format_rfq_message(rfq),
        "---",
        "",
        f"Eligible registered suppliers ({len(eligible)}):",
    ]

    if eligible:
        for item in eligible:
            lines.append(f"- {item['display_name']}")
    else:
        lines.append("- None")

    if excluded:
        lines.append("")
        lines.append(f"Excluded suppliers ({len(excluded)}):")
        for item in excluded:
            lines.append(f"- {item['supplier_name']}: {item['reason']}")

    lines.append("")
    if eligible:
        lines.append(
            f"Reply with /confirmrfq {rfq['id']} (or CONFIRM) to send, "
            f"or /cancelrfq {rfq['id']} to cancel."
        )
    else:
        lines.append(
            "Cannot send: no eligible registered suppliers with a non-owner Telegram ID.\n"
            f"Use /cancelrfq {rfq['id']} to discard this draft."
        )

    return "\n".join(lines)


def _claim_rfq_for_sending(rfq_id, owner_id):
    """Atomically transition a DRAFT RFQ to SENDING so concurrent sends cannot duplicate."""

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()

        if not row:
            connection.rollback()
            raise ValueError("RFQ not found.")

        if int(row["owner_telegram_id"]) != owner_id:
            connection.rollback()
            raise PermissionError("Only the configured factory owner can send this RFQ.")

        if row["status"] != "DRAFT":
            connection.rollback()
            raise ValueError(
                f"RFQ #{rfq_id} cannot be sent (current status: {row['status']})."
            )

        cursor = connection.execute(
            """
            UPDATE rfqs
            SET status = 'SENDING'
            WHERE id = ? AND status = 'DRAFT'
            """,
            (rfq_id,),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} was already claimed for sending.")

        connection.commit()
        claimed = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(claimed)
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()


def _release_unstarted_rfq_claim(rfq_id):
    """Restore a claimed SENDING RFQ back to DRAFT when no deliveries were attempted."""

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE rfqs
            SET status = 'DRAFT'
            WHERE id = ? AND status = 'SENDING'
            """,
            (rfq_id,),
        )
        connection.commit()
    finally:
        connection.close()


def cancel_rfq_draft(rfq_id, owner_telegram_id):
    """Atomically cancel a DRAFT RFQ belonging to the owner."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise PermissionError("Owner Telegram ID is required.")

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()

        if not row:
            connection.rollback()
            raise ValueError("RFQ not found.")
        if int(row["owner_telegram_id"]) != owner_id:
            connection.rollback()
            raise PermissionError("Only the owner who created this RFQ can cancel it.")
        if row["status"] != "DRAFT":
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} cannot be cancelled (status: {row['status']}).")

        cursor = connection.execute(
            """
            UPDATE rfqs
            SET status = 'CANCELLED'
            WHERE id = ? AND owner_telegram_id = ? AND status = 'DRAFT'
            """,
            (rfq_id, owner_id),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} could not be cancelled.")

        connection.commit()
        updated = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(updated)
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()


async def send_rfq(rfq_id, owner_telegram_id, send_callable):
    """Send a confirmed DRAFT RFQ once using an atomic DRAFT -> SENDING claim."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise PermissionError("Owner Telegram ID is required.")

    rfq = _claim_rfq_for_sending(rfq_id, owner_id)

    try:
        recipient_summary = get_eligible_rfq_recipients(owner_id)
        eligible = recipient_summary["eligible"]
        excluded = recipient_summary["excluded"]
    except Exception:
        _release_unstarted_rfq_claim(rfq_id)
        raise

    if not eligible:
        _release_unstarted_rfq_claim(rfq_id)
        restored_rfq = get_rfq_by_id(rfq_id)
        return {
            "rfq": restored_rfq,
            "status": "NO_ELIGIBLE_RECIPIENTS",
            "sent": [],
            "failed": [],
            "excluded": excluded,
        }

    rfq_text = format_rfq_message(rfq)
    sent_records = []
    failed_records = []
    sent_chat_ids = []
    delivery_rows = []

    try:
        for recipient in eligible:
            chat_id = recipient["telegram_chat_id"]
            supplier_id = recipient["supplier_id"]
            supplier_name = recipient["display_name"]

            try:
                result = send_callable(chat_id, rfq_text)
                if inspect.isawaitable(result):
                    await result

                delivery_rows.append(
                    (rfq_id, supplier_id, supplier_name, chat_id, "SENT", None)
                )
                sent_chat_ids.append(chat_id)
                sent_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "status": "SENT",
                })
            except Exception as exc:
                error_msg = str(exc)[:500]
                delivery_rows.append(
                    (rfq_id, supplier_id, supplier_name, chat_id, "FAILED", error_msg)
                )
                failed_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "status": "FAILED",
                    "error": error_msg,
                })
    finally:
        if delivery_rows:
            if sent_records and not failed_records:
                final_status = "SENT"
            elif sent_records and failed_records:
                final_status = "PARTIAL_FAILURE"
            else:
                final_status = "FAILED"

            connection = get_connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                for row_params in delivery_rows:
                    connection.execute(
                        """
                        INSERT INTO rfq_deliveries (
                            rfq_id,
                            supplier_id,
                            supplier_name,
                            telegram_chat_id,
                            delivery_status,
                            error_message
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        row_params,
                    )
                connection.execute(
                    """
                    UPDATE rfqs
                    SET status = ?, sent_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND status = 'SENDING'
                    """,
                    (final_status, rfq_id),
                )
                connection.commit()
                updated_rfq = dict(
                    connection.execute(
                        "SELECT * FROM rfqs WHERE id = ?",
                        (rfq_id,),
                    ).fetchone()
                )
            finally:
                connection.close()
        else:
            _release_unstarted_rfq_claim(rfq_id)
            updated_rfq = get_rfq_by_id(rfq_id)
            final_status = "FAILED"

    for chat_id in sent_chat_ids:
        save_message(
            chat_id=chat_id,
            direction="out",
            kind="rfq",
            text=rfq_text,
            channel="telegram",
        )

    return {
        "rfq": updated_rfq,
        "status": final_status,
        "sent": sent_records,
        "failed": failed_records,
        "excluded": excluded,
    }


def _claim_rfq_for_retry(rfq_id, owner_id):
    """Atomically claim a PARTIAL_FAILURE or FAILED RFQ for retrying failed deliveries."""

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()

        if not row:
            connection.rollback()
            raise ValueError("RFQ not found.")

        if int(row["owner_telegram_id"]) != owner_id:
            connection.rollback()
            raise PermissionError("Only the configured factory owner can retry this RFQ.")

        previous_status = row["status"]
        if previous_status not in ("PARTIAL_FAILURE", "FAILED"):
            connection.rollback()
            raise ValueError(
                f"RFQ #{rfq_id} has no failed deliveries to retry (current status: {previous_status})."
            )

        cursor = connection.execute(
            """
            UPDATE rfqs
            SET status = 'SENDING'
            WHERE id = ? AND status IN ('PARTIAL_FAILURE', 'FAILED')
            """,
            (rfq_id,),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} is already being retried.")

        connection.commit()
        claimed = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(claimed), previous_status
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()


def _restore_rfq_status(rfq_id, status_value):
    """Restore an RFQ status from SENDING when a retry could not start."""

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE rfqs
            SET status = ?
            WHERE id = ? AND status = 'SENDING'
            """,
            (status_value, rfq_id),
        )
        connection.commit()
    finally:
        connection.close()


async def retry_failed_rfq_deliveries(rfq_id, owner_telegram_id, send_callable):
    """Retry ONLY FAILED delivery rows for an RFQ without re-sending to SENT suppliers."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise PermissionError("Owner Telegram ID is required.")

    rfq, previous_status = _claim_rfq_for_retry(rfq_id, owner_id)

    try:
        connection = get_connection()
        try:
            all_deliveries = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM rfq_deliveries WHERE rfq_id = ? ORDER BY id",
                    (rfq_id,),
                ).fetchall()
            ]
        finally:
            connection.close()

        eligible_by_id = {
            item["supplier_id"]: item
            for item in get_eligible_rfq_recipients(owner_id)["eligible"]
        }
    except Exception:
        _restore_rfq_status(rfq_id, previous_status)
        raise

    sent_supplier_ids = {
        row["supplier_id"]
        for row in all_deliveries
        if row["delivery_status"] == "SENT"
    }

    retry_targets = []
    skipped_records = []
    seen_failed_suppliers = set()

    for row in all_deliveries:
        if row["delivery_status"] != "FAILED":
            continue

        sup_id = row["supplier_id"]
        if sup_id in sent_supplier_ids:
            skipped_records.append({
                "supplier_id": sup_id,
                "supplier_name": row["supplier_name"],
                "reason": "Already marked SENT",
            })
            continue

        if sup_id in seen_failed_suppliers:
            continue
        seen_failed_suppliers.add(sup_id)

        eligible_info = eligible_by_id.get(sup_id)
        if not eligible_info:
            skipped_records.append({
                "supplier_id": sup_id,
                "supplier_name": row["supplier_name"],
                "reason": "Supplier is no longer eligible (sample, unlinked, or owner)",
            })
            continue

        retry_targets.append({
            "delivery_id": row["id"],
            "supplier_id": sup_id,
            "supplier_name": eligible_info["display_name"],
            "telegram_chat_id": eligible_info["telegram_chat_id"],
        })

    if not retry_targets:
        _restore_rfq_status(rfq_id, previous_status)
        return {
            "rfq": get_rfq_by_id(rfq_id),
            "status": previous_status,
            "sent": [],
            "failed": [],
            "skipped": skipped_records,
        }

    rfq_text = format_rfq_message(rfq)
    sent_records = []
    failed_records = []
    sent_chat_ids = []
    retry_updates = []

    try:
        for target in retry_targets:
            chat_id = target["telegram_chat_id"]
            supplier_id = target["supplier_id"]
            supplier_name = target["supplier_name"]
            delivery_id = target["delivery_id"]

            try:
                result = send_callable(chat_id, rfq_text)
                if inspect.isawaitable(result):
                    await result

                retry_updates.append(("SENT", None, chat_id, delivery_id))
                sent_chat_ids.append(chat_id)
                sent_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "status": "SENT",
                })
            except Exception as exc:
                error_msg = str(exc)[:500]
                retry_updates.append(("FAILED", error_msg, chat_id, delivery_id))
                failed_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "status": "FAILED",
                    "error": error_msg,
                })
    finally:
        if retry_updates:
            connection = get_connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                for status_val, err_val, chat_val, delivery_id in retry_updates:
                    connection.execute(
                        """
                        UPDATE rfq_deliveries
                        SET
                            delivery_status = ?,
                            error_message = ?,
                            telegram_chat_id = ?,
                            sent_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND delivery_status = 'FAILED'
                        """,
                        (status_val, err_val, chat_val, delivery_id),
                    )

                counts = connection.execute(
                    """
                    SELECT
                        SUM(CASE WHEN delivery_status = 'SENT' THEN 1 ELSE 0 END) AS sent_cnt,
                        SUM(CASE WHEN delivery_status = 'FAILED' THEN 1 ELSE 0 END) AS failed_cnt
                    FROM rfq_deliveries
                    WHERE rfq_id = ?
                    """,
                    (rfq_id,),
                ).fetchone()

                total_sent = counts["sent_cnt"] or 0
                total_failed = counts["failed_cnt"] or 0

                if total_failed == 0 and total_sent > 0:
                    final_status = "SENT"
                elif total_sent > 0 and total_failed > 0:
                    final_status = "PARTIAL_FAILURE"
                else:
                    final_status = "FAILED"

                connection.execute(
                    """
                    UPDATE rfqs
                    SET status = ?, sent_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND status = 'SENDING'
                    """,
                    (final_status, rfq_id),
                )
                connection.commit()
                updated_rfq = dict(
                    connection.execute(
                        "SELECT * FROM rfqs WHERE id = ?",
                        (rfq_id,),
                    ).fetchone()
                )
            finally:
                connection.close()
        else:
            _restore_rfq_status(rfq_id, previous_status)
            updated_rfq = get_rfq_by_id(rfq_id)
            final_status = previous_status

    for chat_id in sent_chat_ids:
        save_message(
            chat_id=chat_id,
            direction="out",
            kind="rfq",
            text=rfq_text,
            channel="telegram",
        )

    return {
        "rfq": updated_rfq,
        "status": final_status,
        "sent": sent_records,
        "failed": failed_records,
        "skipped": skipped_records,
    }
