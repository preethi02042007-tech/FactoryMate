import asyncio
import inspect

from database import get_connection
from message_service import save_message
from rfq_extractor import normalize_rate_unit, validate_explicit_deadline
from supplier_service import get_all_suppliers, is_sample_supplier


# ============================================================
# FACTORYMATE AUTO-RFQ SERVICE
# ============================================================

DEFAULT_MAX_DELIVERY_ATTEMPTS = 3
MAX_RETRY_DELAY_SECONDS = 2.0

RFQ_TEMPLATE_EN = (
    "REQUEST FOR QUOTATION (RFQ #{rfq_id})\n\n"
    "Material: {material}\n"
    "Quantity: {quantity}\n"
    "Specifications: {specifications}\n"
    "Required by: {required_by_date}\n\n"
    "Please reply with:\n"
    "1. Rate per {rate_unit}\n"
    "2. GST (Included or Extra %)\n"
    "3. Transport charges (or Free)\n"
    "4. Delivery timeline"
)

RFQ_TEMPLATE_HI = (
    "कोटेशन का अनुरोध (RFQ #{rfq_id})\n\n"
    "मटेरियल: {material}\n"
    "मात्रा: {quantity}\n"
    "विवरण / साइज: {specifications}\n"
    "डिलीवरी की तारीख: {required_by_date}\n\n"
    "कृपया निम्नलिखित जानकारी भेजें:\n"
    "1. प्रति {rate_unit} रेट (Rate per {rate_unit})\n"
    "2. GST (शामिल है या अलग से %)\n"
    "3. ट्रांसपोर्ट खर्च (या फ्री)\n"
    "4. डिलीवरी का समय"
)


class TransientDeliveryError(RuntimeError):
    """Explicitly transient pre-delivery failure eligible for bounded retry."""

    is_transient = True


class AmbiguousDeliveryError(TimeoutError):
    """Ambiguous timeout where Telegram may already have accepted/delivered the message."""

    is_ambiguous = True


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
    exclusion_counts = {
        "not_opted_in": 0,
        "unlinked": 0,
        "sample": 0,
        "owner": 0,
    }

    for supplier in suppliers:
        label = supplier.get("company_name") or supplier.get("supplier_name") or f"Supplier #{supplier['id']}"

        if is_sample_supplier(
            supplier_name=supplier.get("supplier_name"),
            company_name=supplier.get("company_name"),
        ):
            exclusion_counts["sample"] += 1
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "category": "sample",
                "reason": "Sample/test supplier excluded",
            })
            continue

        chat_id = _parse_valid_telegram_id(supplier.get("telegram_chat_id"))
        if chat_id is None:
            exclusion_counts["unlinked"] += 1
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "category": "unlinked",
                "reason": "No valid Telegram chat ID linked",
            })
            continue

        if owner_id is not None and chat_id == owner_id:
            exclusion_counts["owner"] += 1
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "category": "owner",
                "reason": "Linked to factory owner Telegram account",
            })
            continue

        if int(supplier.get("opted_in") or 0) != 1:
            exclusion_counts["not_opted_in"] += 1
            excluded.append({
                "supplier_id": supplier["id"],
                "supplier_name": label,
                "category": "not_opted_in",
                "reason": "Supplier has not opted in to Telegram RFQs",
            })
            continue

        raw_lang = str(supplier.get("preferred_language") or "en").strip().lower()
        preferred_lang = raw_lang if raw_lang in ("en", "hi") else "en"

        eligible.append({
            "supplier_id": supplier["id"],
            "supplier_name": supplier.get("supplier_name"),
            "company_name": supplier.get("company_name"),
            "display_name": label,
            "telegram_chat_id": chat_id,
            "preferred_language": preferred_lang,
        })

    return {
        "eligible": eligible,
        "excluded": excluded,
        "exclusion_counts": exclusion_counts,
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
    required_by_raw = _validate_non_empty(required_by_date, "Required-by date")
    required_by_clean, deadline_error = validate_explicit_deadline(required_by_raw)
    if deadline_error:
        raise ValueError(deadline_error)
    specs_clean = (
        str(specifications).strip()
        if specifications is not None and str(specifications).strip()
        else "Not specified"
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


def _derive_rfq_status(total_sent, total_failed, total_ambiguous):
    """Compute overall RFQ status from per-supplier latest delivery outcome counts."""

    if total_sent > 0 and total_failed == 0 and total_ambiguous == 0:
        return "SENT"
    if total_ambiguous > 0 and total_sent == 0 and total_failed == 0:
        return "AMBIGUOUS"
    if total_sent > 0 or total_ambiguous > 0:
        return "PARTIAL_FAILURE"
    return "FAILED"


def _get_rfq_latest_delivery_counts(connection, rfq_id):
    """Return (sent_cnt, failed_cnt, ambiguous_cnt) over the latest delivery row per supplier."""

    counts = connection.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN d.delivery_status = 'SENT' THEN 1 ELSE 0 END), 0) AS sent_cnt,
            COALESCE(SUM(CASE WHEN d.delivery_status = 'FAILED' THEN 1 ELSE 0 END), 0) AS failed_cnt,
            COALESCE(SUM(CASE WHEN d.delivery_status = 'AMBIGUOUS' THEN 1 ELSE 0 END), 0) AS ambiguous_cnt
        FROM rfq_deliveries d
        INNER JOIN (
            SELECT supplier_id, MAX(id) AS max_id
            FROM rfq_deliveries
            WHERE rfq_id = ?
            GROUP BY supplier_id
        ) latest
            ON d.id = latest.max_id
        WHERE d.rfq_id = ?
        """,
        (rfq_id, rfq_id),
    ).fetchone()
    if not counts:
        return 0, 0, 0
    return (
        counts["sent_cnt"] or 0,
        counts["failed_cnt"] or 0,
        counts["ambiguous_cnt"] or 0,
    )


def get_recent_rfqs(limit=10):
    """List recent RFQs with delivery counts based on each supplier's latest attempt."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT
                r.*,
                COALESCE(SUM(CASE WHEN d.delivery_status = 'SENT' THEN 1 ELSE 0 END), 0) AS sent_count,
                COALESCE(SUM(CASE WHEN d.delivery_status = 'FAILED' THEN 1 ELSE 0 END), 0) AS failed_count,
                COALESCE(SUM(CASE WHEN d.delivery_status = 'AMBIGUOUS' THEN 1 ELSE 0 END), 0) AS ambiguous_count
            FROM rfqs r
            LEFT JOIN (
                SELECT d1.*
                FROM rfq_deliveries d1
                INNER JOIN (
                    SELECT rfq_id, supplier_id, MAX(id) AS max_id
                    FROM rfq_deliveries
                    GROUP BY rfq_id, supplier_id
                ) latest
                    ON d1.id = latest.max_id
            ) d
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
    """Fetch full delivery history for an RFQ, including manual resends."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT
                id,
                rfq_id,
                supplier_id,
                supplier_name,
                delivery_status,
                error_message,
                attempt_type,
                parent_delivery_id,
                sent_at
            FROM rfq_deliveries
            WHERE rfq_id = ?
            ORDER BY id
            """,
            (rfq_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def _resolve_rfq_rate_unit(rfq):
    explicit_unit = rfq.get("unit")
    if explicit_unit and str(explicit_unit).strip():
        return normalize_rate_unit(explicit_unit)
    return normalize_rate_unit(rfq.get("quantity"))


def format_rfq_message(rfq, language="en"):
    """Format the plain-Python supplier-facing RFQ text in English ('en') or Hindi ('hi')."""

    lang = str(language or "en").strip().lower()
    template = RFQ_TEMPLATE_HI if lang == "hi" else RFQ_TEMPLATE_EN
    specs_text = rfq.get("specifications") or "Not specified"
    rate_unit = _resolve_rfq_rate_unit(rfq)
    return template.format(
        rfq_id=rfq["id"],
        material=rfq["material"],
        quantity=rfq["quantity"],
        specifications=specs_text,
        required_by_date=rfq["required_by_date"],
        rate_unit=rate_unit,
    )


def format_rfq_preview(rfq, recipient_summary):
    """Render an owner-facing bilingual preview and exclusion counts before confirmation."""

    eligible = recipient_summary["eligible"]
    excluded = recipient_summary["excluded"]
    counts = recipient_summary.get("exclusion_counts") or {
        "not_opted_in": sum(1 for item in excluded if item.get("category") == "not_opted_in"),
        "unlinked": sum(1 for item in excluded if item.get("category") == "unlinked"),
        "sample": sum(1 for item in excluded if item.get("category") == "sample"),
        "owner": sum(1 for item in excluded if item.get("category") == "owner"),
    }

    has_hindi = any(item.get("preferred_language") == "hi" for item in eligible)
    specs_text = rfq.get("specifications") or "Not specified"

    lines = [
        f"RFQ PREVIEW (Draft #{rfq['id']})",
    ]
    if specs_text == "Not specified":
        lines.append("WARNING: Specifications are 'Not specified' (missing grade/size).")

    lines.extend([
        "",
        "Message to send (EN):",
        "---",
        format_rfq_message(rfq, language="en"),
        "---",
    ])

    if has_hindi:
        lines.extend([
            "",
            "Message to send (HI):",
            "---",
            format_rfq_message(rfq, language="hi"),
            "---",
        ])

    lines.extend([
        "",
        f"Eligible opted-in suppliers ({len(eligible)}):",
    ])

    if eligible:
        for item in eligible:
            lang_tag = str(item.get("preferred_language") or "en").upper()
            lines.append(f"- {item['display_name']} [{lang_tag}]")
    else:
        lines.append("- None")

    lines.extend([
        "",
        "Exclusion summary:",
        f"- Not opted in: {counts.get('not_opted_in', 0)}",
        f"- Unlinked Telegram: {counts.get('unlinked', 0)}",
        f"- Sample suppliers: {counts.get('sample', 0)}",
    ])
    if counts.get("owner", 0):
        lines.append(f"- Owner account: {counts['owner']}")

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


def _classify_delivery_exception(exc):
    """Classify Telegram send exceptions into AMBIGUOUS, TRANSIENT, or PERMANENT."""

    msg = str(exc or "").lower()
    exc_name = type(exc).__name__

    if (
        getattr(exc, "is_ambiguous", False)
        or isinstance(exc, TimeoutError)
        or exc_name == "TimedOut"
        or any(
            marker in msg
            for marker in ("timed out", "read timeout", "timeout after", "ambiguous")
        )
    ):
        return "AMBIGUOUS"

    if (
        getattr(exc, "is_transient", False)
        or isinstance(
            exc,
            (
                ConnectionResetError,
                ConnectionAbortedError,
                ConnectionRefusedError,
                BrokenPipeError,
            ),
        )
        or exc_name in ("RetryAfter", "NetworkError")
        or any(
            marker in msg
            for marker in (
                "rate limit",
                "retry after",
                "temporarily unavailable",
                "service unavailable",
                "bad gateway",
                "connection reset",
                "429",
                "502",
                "503",
                "504",
            )
        )
    ):
        return "TRANSIENT"

    return "PERMANENT"


async def _deliver_with_bounded_retry(
    send_callable,
    chat_id,
    text,
    *,
    max_attempts=DEFAULT_MAX_DELIVERY_ATTEMPTS,
    retry_delay_seconds=0.0,
):
    """Send once or retry clearly transient pre-delivery failures up to max_attempts."""

    capped_attempts = max(1, min(int(max_attempts), DEFAULT_MAX_DELIVERY_ATTEMPTS))
    capped_delay = max(0.0, min(float(retry_delay_seconds), MAX_RETRY_DELAY_SECONDS))

    attempts = 0
    for attempt in range(1, capped_attempts + 1):
        attempts = attempt
        try:
            result = send_callable(chat_id, text)
            if inspect.isawaitable(result):
                await result
            return {
                "outcome": "SENT",
                "attempts": attempts,
                "error": None,
            }
        except Exception as exc:
            kind = _classify_delivery_exception(exc)
            error_msg = str(exc)[:450]
            if kind == "AMBIGUOUS":
                return {
                    "outcome": "AMBIGUOUS",
                    "attempts": attempts,
                    "error": (
                        f"Ambiguous delivery after {attempts} attempt(s) "
                        f"(timeout/possible send): {error_msg}"
                    )[:500],
                }
            if kind == "TRANSIENT" and attempt < capped_attempts:
                if capped_delay > 0:
                    await asyncio.sleep(capped_delay)
                continue
            return {
                "outcome": "FAILED",
                "attempts": attempts,
                "error": (
                    f"{error_msg} (after {attempts} attempt(s))"
                    if attempts > 1
                    else error_msg
                )[:500],
            }


async def send_rfq(
    rfq_id,
    owner_telegram_id,
    send_callable,
    *,
    max_attempts=DEFAULT_MAX_DELIVERY_ATTEMPTS,
    retry_delay_seconds=0.0,
):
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
            "ambiguous": [],
            "excluded": excluded,
        }

    sent_records = []
    failed_records = []
    ambiguous_records = []
    sent_messages = []
    delivery_rows = []

    try:
        for recipient in eligible:
            chat_id = recipient["telegram_chat_id"]
            supplier_id = recipient["supplier_id"]
            supplier_name = recipient["display_name"]
            lang = recipient.get("preferred_language", "en")
            rfq_text = format_rfq_message(rfq, language=lang)

            outcome = await _deliver_with_bounded_retry(
                send_callable,
                chat_id,
                rfq_text,
                max_attempts=max_attempts,
                retry_delay_seconds=retry_delay_seconds,
            )

            if outcome["outcome"] == "SENT":
                delivery_rows.append(
                    (rfq_id, supplier_id, supplier_name, chat_id, "SENT", None)
                )
                sent_messages.append((chat_id, rfq_text))
                sent_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "language": lang,
                    "attempts": outcome["attempts"],
                    "status": "SENT",
                })
            elif outcome["outcome"] == "AMBIGUOUS":
                delivery_rows.append(
                    (rfq_id, supplier_id, supplier_name, chat_id, "AMBIGUOUS", outcome["error"])
                )
                ambiguous_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "language": lang,
                    "attempts": outcome["attempts"],
                    "status": "AMBIGUOUS",
                    "error": outcome["error"],
                })
            else:
                delivery_rows.append(
                    (rfq_id, supplier_id, supplier_name, chat_id, "FAILED", outcome["error"])
                )
                failed_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "language": lang,
                    "attempts": outcome["attempts"],
                    "status": "FAILED",
                    "error": outcome["error"],
                })
    finally:
        if delivery_rows:
            final_status = _derive_rfq_status(
                len(sent_records),
                len(failed_records),
                len(ambiguous_records),
            )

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

    for chat_id, msg_text in sent_messages:
        save_message(
            chat_id=chat_id,
            direction="out",
            kind="rfq",
            text=msg_text,
            channel="telegram",
        )

    return {
        "rfq": updated_rfq,
        "status": final_status,
        "sent": sent_records,
        "failed": failed_records,
        "ambiguous": ambiguous_records,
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


async def retry_failed_rfq_deliveries(
    rfq_id,
    owner_telegram_id,
    send_callable,
    *,
    max_attempts=DEFAULT_MAX_DELIVERY_ATTEMPTS,
    retry_delay_seconds=0.0,
):
    """Retry ONLY FAILED delivery rows for an RFQ; never resend SENT or AMBIGUOUS."""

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
    ambiguous_supplier_ids = {
        row["supplier_id"]
        for row in all_deliveries
        if row["delivery_status"] == "AMBIGUOUS"
    }

    retry_targets = []
    skipped_records = []
    seen_failed_suppliers = set()

    for row in all_deliveries:
        if row["delivery_status"] == "AMBIGUOUS":
            skipped_records.append({
                "supplier_id": row["supplier_id"],
                "supplier_name": row["supplier_name"],
                "reason": (
                    "Ambiguous prior timeout (possible delivery); "
                    "verify manually before resending"
                ),
            })
            continue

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

        if sup_id in ambiguous_supplier_ids:
            skipped_records.append({
                "supplier_id": sup_id,
                "supplier_name": row["supplier_name"],
                "reason": "Has prior AMBIGUOUS delivery; skipped to prevent duplicates",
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
                "reason": "Supplier is no longer eligible (opted out, sample, unlinked, or owner)",
            })
            continue

        retry_targets.append({
            "delivery_id": row["id"],
            "supplier_id": sup_id,
            "supplier_name": eligible_info["display_name"],
            "telegram_chat_id": eligible_info["telegram_chat_id"],
            "preferred_language": eligible_info.get("preferred_language", "en"),
        })

    if not retry_targets:
        _restore_rfq_status(rfq_id, previous_status)
        return {
            "rfq": get_rfq_by_id(rfq_id),
            "status": previous_status,
            "sent": [],
            "failed": [],
            "ambiguous": [],
            "skipped": skipped_records,
        }

    sent_records = []
    failed_records = []
    ambiguous_records = []
    sent_messages = []
    retry_updates = []

    try:
        for target in retry_targets:
            chat_id = target["telegram_chat_id"]
            supplier_id = target["supplier_id"]
            supplier_name = target["supplier_name"]
            delivery_id = target["delivery_id"]
            rfq_text = format_rfq_message(rfq, language=target.get("preferred_language", "en"))

            outcome = await _deliver_with_bounded_retry(
                send_callable,
                chat_id,
                rfq_text,
                max_attempts=max_attempts,
                retry_delay_seconds=retry_delay_seconds,
            )

            if outcome["outcome"] == "SENT":
                retry_updates.append(("SENT", None, chat_id, delivery_id))
                sent_messages.append((chat_id, rfq_text))
                sent_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "attempts": outcome["attempts"],
                    "status": "SENT",
                })
            elif outcome["outcome"] == "AMBIGUOUS":
                retry_updates.append(("AMBIGUOUS", outcome["error"], chat_id, delivery_id))
                ambiguous_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "attempts": outcome["attempts"],
                    "status": "AMBIGUOUS",
                    "error": outcome["error"],
                })
            else:
                retry_updates.append(("FAILED", outcome["error"], chat_id, delivery_id))
                failed_records.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "attempts": outcome["attempts"],
                    "status": "FAILED",
                    "error": outcome["error"],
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

                total_sent, total_failed, total_ambiguous = _get_rfq_latest_delivery_counts(
                    connection,
                    rfq_id,
                )
                final_status = _derive_rfq_status(
                    total_sent,
                    total_failed,
                    total_ambiguous,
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
            _restore_rfq_status(rfq_id, previous_status)
            updated_rfq = get_rfq_by_id(rfq_id)
            final_status = previous_status

    for chat_id, msg_text in sent_messages:
        save_message(
            chat_id=chat_id,
            direction="out",
            kind="rfq",
            text=msg_text,
            channel="telegram",
        )

    return {
        "rfq": updated_rfq,
        "status": final_status,
        "sent": sent_records,
        "failed": failed_records,
        "ambiguous": ambiguous_records,
        "skipped": skipped_records,
    }


def _validate_manual_resend_rows(connection, rfq_id, supplier_id):
    """Validate that (rfq_id, supplier_id) has a single unresolved AMBIGUOUS delivery."""

    rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT *
            FROM rfq_deliveries
            WHERE rfq_id = ? AND supplier_id = ?
            ORDER BY id
            """,
            (rfq_id, supplier_id),
        ).fetchall()
    ]
    if not rows:
        raise ValueError(
            f"Supplier #{supplier_id} has no delivery record for RFQ #{rfq_id}."
        )

    if any(row["delivery_status"] == "SENT" for row in rows):
        raise ValueError(
            f"Supplier #{supplier_id} already has a SENT delivery for RFQ #{rfq_id}. "
            "SENT deliveries are never resent."
        )

    if any(row.get("attempt_type") == "MANUAL_RESEND" for row in rows):
        raise ValueError(
            f"A manual resend has already been attempted for RFQ #{rfq_id}, Supplier #{supplier_id}. "
            "Only one authorized manual resend is permitted for an AMBIGUOUS delivery."
        )

    latest = rows[-1]
    if latest["delivery_status"] == "FAILED":
        raise ValueError(
            f"Delivery for RFQ #{rfq_id}, Supplier #{supplier_id} has status FAILED, not AMBIGUOUS. "
            f"Use /retryrfq {rfq_id} instead."
        )
    if latest["delivery_status"] != "AMBIGUOUS":
        raise ValueError(
            f"Only AMBIGUOUS deliveries can be manually resent "
            f"(current status: {latest['delivery_status']})."
        )

    return latest


def prepare_manual_resend(rfq_id, supplier_id, owner_telegram_id):
    """Read-only validation and preview details before confirming a manual AMBIGUOUS resend."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise PermissionError("Owner Telegram ID is required.")

    if not isinstance(rfq_id, int) or rfq_id <= 0:
        raise ValueError("RFQ ID must be a positive integer.")
    if not isinstance(supplier_id, int) or supplier_id <= 0:
        raise ValueError("Supplier ID must be a positive integer.")

    rfq = get_rfq_by_id(rfq_id)
    if not rfq:
        raise ValueError(f"RFQ #{rfq_id} not found.")
    if int(rfq["owner_telegram_id"]) != owner_id:
        raise PermissionError("Only the configured factory owner can manually resend this RFQ.")
    if rfq["status"] == "SENDING":
        raise ValueError(f"RFQ #{rfq_id} is currently sending.")
    if rfq["status"] in ("DRAFT", "CANCELLED"):
        raise ValueError(
            f"RFQ #{rfq_id} cannot be manually resent while in status {rfq['status']}."
        )

    connection = get_connection()
    try:
        original_delivery = _validate_manual_resend_rows(connection, rfq_id, supplier_id)
    finally:
        connection.close()

    eligible_by_id = {
        item["supplier_id"]: item
        for item in get_eligible_rfq_recipients(owner_id)["eligible"]
    }
    eligible_info = eligible_by_id.get(supplier_id)
    if not eligible_info:
        raise ValueError(
            f"Supplier #{supplier_id} is not eligible to receive RFQs "
            "(must be registered, opted in, non-sample, non-owner, and Telegram-linked)."
        )

    return {
        "rfq": rfq,
        "supplier_id": supplier_id,
        "supplier_name": eligible_info["display_name"],
        "preferred_language": eligible_info.get("preferred_language", "en"),
        "telegram_chat_id": eligible_info["telegram_chat_id"],
        "original_delivery": original_delivery,
    }


def _claim_rfq_for_manual_resend(rfq_id, supplier_id, owner_id):
    """Atomically claim an RFQ for a single confirmed manual resend of an AMBIGUOUS delivery."""

    connection = get_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        if not row:
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} not found.")

        if int(row["owner_telegram_id"]) != owner_id:
            connection.rollback()
            raise PermissionError("Only the configured factory owner can manually resend this RFQ.")

        previous_status = row["status"]
        if previous_status == "SENDING":
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} is already being sent or retried.")
        if previous_status in ("DRAFT", "CANCELLED"):
            connection.rollback()
            raise ValueError(
                f"RFQ #{rfq_id} cannot be manually resent while in status {previous_status}."
            )

        original_delivery = _validate_manual_resend_rows(connection, rfq_id, supplier_id)

        cursor = connection.execute(
            """
            UPDATE rfqs
            SET status = 'SENDING'
            WHERE id = ? AND status = ?
            """,
            (rfq_id, previous_status),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            raise ValueError(f"RFQ #{rfq_id} could not be claimed for manual resend.")

        connection.commit()
        claimed = connection.execute(
            "SELECT * FROM rfqs WHERE id = ?",
            (rfq_id,),
        ).fetchone()
        return dict(claimed), previous_status, original_delivery
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()


async def manual_resend_rfq_delivery(
    rfq_id,
    supplier_id,
    owner_telegram_id,
    send_callable,
    *,
    confirmed=False,
):
    """Perform a single owner-confirmed manual resend for an AMBIGUOUS RFQ delivery."""

    owner_id = _parse_valid_telegram_id(owner_telegram_id)
    if owner_id is None:
        raise PermissionError("Owner Telegram ID is required.")

    if not confirmed:
        raise ValueError(
            "Explicit owner confirmation is required before manually resending an AMBIGUOUS delivery."
        )

    preview = prepare_manual_resend(rfq_id, supplier_id, owner_id)
    rfq, previous_status, original_delivery = _claim_rfq_for_manual_resend(
        rfq_id,
        supplier_id,
        owner_id,
    )

    chat_id = preview["telegram_chat_id"]
    supplier_name = preview["supplier_name"]
    lang = preview["preferred_language"]
    rfq_text = format_rfq_message(rfq, language=lang)
    outcome = None

    try:
        outcome = await _deliver_with_bounded_retry(
            send_callable,
            chat_id,
            rfq_text,
            max_attempts=1,
            retry_delay_seconds=0.0,
        )
    finally:
        if outcome is not None:
            connection = get_connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """
                    INSERT INTO rfq_deliveries (
                        rfq_id,
                        supplier_id,
                        supplier_name,
                        telegram_chat_id,
                        delivery_status,
                        error_message,
                        attempt_type,
                        parent_delivery_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'MANUAL_RESEND', ?)
                    """,
                    (
                        rfq_id,
                        supplier_id,
                        supplier_name,
                        chat_id,
                        outcome["outcome"],
                        outcome["error"],
                        original_delivery["id"],
                    ),
                )

                total_sent, total_failed, total_ambiguous = _get_rfq_latest_delivery_counts(
                    connection,
                    rfq_id,
                )
                final_status = _derive_rfq_status(
                    total_sent,
                    total_failed,
                    total_ambiguous,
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
            _restore_rfq_status(rfq_id, previous_status)
            updated_rfq = get_rfq_by_id(rfq_id)
            final_status = previous_status
            total_sent = total_failed = total_ambiguous = 0

    if outcome is not None and outcome["outcome"] == "SENT":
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
        "outcome": outcome["outcome"] if outcome else "FAILED",
        "error": outcome["error"] if outcome else None,
        "supplier_id": supplier_id,
        "supplier_name": supplier_name,
        "language": lang,
        "original_delivery_id": original_delivery["id"],
        "counts": {
            "sent": total_sent,
            "failed": total_failed,
            "ambiguous": total_ambiguous,
        },
    }
