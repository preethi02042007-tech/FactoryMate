import os

from cost_service import calculate_quotation_cost, get_quotation_source_info
from database import get_connection
from performance_service import get_supplier_performance
from quotation_service import get_quotation_by_id
from quote_parser import evaluate_rfq_spec_compatibility, extract_supplier_spec_tokens
from rfq_service import get_rfq_by_id
from supplier_service import get_supplier_by_id, is_sample_supplier
from supplier_terms import extract_delivery_terms, extract_payment_terms


# ============================================================
# FACTORYMATE OWNER APPROVAL GATE SERVICE
# Internal recorded decisions only (never places orders/payments)
# ============================================================


def get_owner_telegram_id():
    """Safely read FACTORYMATE_OWNER_TELEGRAM_ID from environment."""

    raw = os.getenv("FACTORYMATE_OWNER_TELEGRAM_ID")
    if raw is None or not str(raw).strip():
        return None
    try:
        owner_id = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return owner_id if owner_id != 0 else None


def is_owner_telegram_id(chat_id):
    """Return True only when chat_id matches the configured factory owner ID."""

    owner_id = get_owner_telegram_id()
    if owner_id is None or chat_id is None or isinstance(chat_id, bool):
        return False
    try:
        return int(chat_id) == owner_id
    except (TypeError, ValueError):
        return False


def _enrich_decision(row):
    decision = dict(row)
    quotation_id = decision.get("quotation_id")
    rfq_id = decision.get("rfq_id")

    supplier_tokens = frozenset()
    has_quotation = False
    quotation_rfq_id = None
    if quotation_id is not None:
        quotation = get_quotation_by_id(quotation_id)
        if quotation:
            has_quotation = True
            quotation_rfq_id = quotation.get("rfq_id")
            costs = calculate_quotation_cost(quotation)
            source_info = get_quotation_source_info(quotation.get("source_channel"))
            supplier_tokens = extract_supplier_spec_tokens(
                quotation.get("material"),
                quotation.get("original_message"),
            )
            decision["material"] = quotation.get("material")
            decision["supplier"] = quotation.get("supplier")
            decision["supplier_specifications"] = (
                ", ".join(sorted(supplier_tokens)) if supplier_tokens else None
            )
            decision["quantity_kg"] = quotation.get("quantity_kg")
            decision["price_per_kg"] = quotation.get("price_per_kg")
            decision["gst"] = quotation.get("gst")
            decision["gst_rate"] = quotation.get("gst_rate")
            decision["source_channel"] = source_info["source_channel"]
            decision["machine_extracted"] = source_info["machine_extracted"]
            decision["source_badge"] = source_info["source_badge"]
            decision["gst_status"] = costs.get("gst_status")
            decision["material_cost"] = costs.get("material_cost")
            decision["gst_amount"] = costs.get("gst_amount")
            decision["transport"] = costs.get("transport")
            decision["estimated_total"] = costs.get("estimated_total")
            decision["effective_cost_per_kg"] = costs.get("effective_cost_per_kg")

            orig_msg = quotation.get("original_message") or ""
            decision["delivery_terms"] = extract_delivery_terms(orig_msg) or "Not specified"
            decision["payment_terms"] = extract_payment_terms(orig_msg) or "Not specified"

            sup_id = quotation.get("supplier_id")
            perf_records = get_supplier_performance(sup_id) if sup_id is not None else []
            if perf_records:
                total = len(perf_records)
                on_time = sum(1 for r in perf_records if r.get("delivery_status") == "On Time")
                quality_issues = sum(1 for r in perf_records if r.get("quality_issue"))
                pct = round(on_time * 100 / total, 2)
                decision["total_deliveries"] = total
                decision["on_time_percentage"] = pct
                decision["reliability_summary"] = (
                    f"{on_time}/{total} on time ({pct}%), {quality_issues} quality issue(s)"
                )
            else:
                decision["total_deliveries"] = 0
                decision["on_time_percentage"] = None
                decision["reliability_summary"] = "No delivery performance data recorded"

    effective_rfq_id = rfq_id if rfq_id is not None else quotation_rfq_id
    decision["linked_rfq_id"] = effective_rfq_id
    decision["rfq_specifications"] = None
    decision["spec_compatibility_status"] = "NOT_APPLICABLE"
    decision["spec_compatibility_note"] = None
    if effective_rfq_id is not None:
        rfq = get_rfq_by_id(effective_rfq_id)
        if rfq:
            decision["rfq_material"] = rfq.get("material")
            decision["rfq_quantity"] = rfq.get("quantity")
            decision["rfq_required_by_date"] = rfq.get("required_by_date")
            decision["rfq_specifications"] = rfq.get("specifications")
            if has_quotation:
                compat_status, compat_note = evaluate_rfq_spec_compatibility(
                    supplier_tokens,
                    rfq.get("specifications"),
                )
                decision["spec_compatibility_status"] = compat_status
                decision["spec_compatibility_note"] = compat_note

    return decision


def format_approval_summary(decision):
    """Format an owner-facing purchase proposal summary, preserving typed quotation layout."""

    source_badge = decision.get("source_badge")
    compat_status = decision.get("spec_compatibility_status")
    lines = [
        f"PURCHASE DECISION QUEUED (Decision #{decision['id']})",
        "",
        f"Quotation ID: #{decision.get('quotation_id')}",
        f"Supplier: {decision.get('supplier')}",
    ]
    if source_badge:
        lines.append(f"Source: {source_badge}")
    lines.extend([
        f"Material: {decision.get('material')}",
        f"Quantity: {decision.get('quantity_kg')} kg",
    ])
    if compat_status == "UNVERIFIED":
        rfq_ref_id = decision.get("linked_rfq_id") or decision.get("rfq_id")
        lines.append(f"Supplier Specs: {decision.get('supplier_specifications') or 'Not specified by supplier'}")
        lines.append(f"RFQ #{rfq_ref_id} Required Specs: {decision.get('rfq_specifications')}")
        lines.append(f"Spec Review: {decision.get('spec_compatibility_note')}")
    lines.extend([
        f"GST ({decision.get('gst')} / {decision.get('gst_status')}): ₹{decision.get('gst_amount')}",
        f"Transport: ₹{decision.get('transport')}",
        f"Total Cost: ₹{decision.get('estimated_total')}",
        f"Effective Cost/kg: ₹{decision.get('effective_cost_per_kg')}/kg",
        f"Delivery Terms: {decision.get('delivery_terms')}",
        f"Payment Terms: {decision.get('payment_terms')}",
        f"Supplier Reliability: {decision.get('reliability_summary')}",
        f"Status: {decision.get('decision_status')}",
        "",
        f"Use /approve {decision['id']} or /reject {decision['id']} to record your decision.",
        "Note: Approvals are internal recorded decisions only. No order or payment is placed.",
    ])
    return "\n".join(lines)


def create_purchase_proposal(
    quotation_id=None,
    rfq_id=None,
    proposed_by_chat_id=None,
    notes=None,
):
    """Create a PENDING owner approval decision for a valid complete quotation or RFQ."""

    if quotation_id is None and rfq_id is None:
        raise ValueError("A quotation ID or RFQ ID is required to create a proposal.")

    if quotation_id is not None:
        quotation = get_quotation_by_id(quotation_id)
        if not quotation:
            raise ValueError(f"Quotation #{quotation_id} was not found.")

        if quotation.get("supplier_id") is None:
            raise ValueError("Cannot propose an unregistered supplier quotation.")

        supplier = get_supplier_by_id(quotation["supplier_id"])
        if not supplier:
            raise ValueError("Supplier record for this quotation was not found.")

        if is_sample_supplier(
            supplier_name=supplier.get("supplier_name"),
            company_name=supplier.get("company_name"),
            original_message=quotation.get("original_message"),
        ):
            raise ValueError("Sample/test quotations cannot be proposed for purchase approval.")

        if quotation.get("status") != "COMPLETE":
            raise ValueError("Only COMPLETE quotations can be proposed for purchase approval.")

        costs = calculate_quotation_cost(quotation)
        if costs.get("estimated_total") is None:
            raise ValueError("Quotation cost could not be verified.")

    if rfq_id is not None:
        rfq = get_rfq_by_id(rfq_id)
        if not rfq:
            raise ValueError(f"RFQ #{rfq_id} was not found.")

    owner_id = get_owner_telegram_id()
    notes_clean = str(notes).strip()[:500] if notes and str(notes).strip() else None

    connection = get_connection()
    try:
        if quotation_id is not None:
            existing = connection.execute(
                """
                SELECT id FROM purchase_decisions
                WHERE quotation_id = ? AND decision_status = 'PENDING'
                LIMIT 1
                """,
                (quotation_id,),
            ).fetchone()
            if existing:
                raise ValueError(
                    f"Quotation #{quotation_id} already has a pending decision (#{existing['id']})."
                )

        cursor = connection.execute(
            """
            INSERT INTO purchase_decisions (
                quotation_id,
                rfq_id,
                proposed_by_chat_id,
                decision_status,
                owner_telegram_id,
                decision_notes
            )
            VALUES (?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                quotation_id,
                rfq_id,
                proposed_by_chat_id,
                owner_id,
                notes_clean,
            ),
        )
        connection.commit()
        decision_id = cursor.lastrowid
        row = connection.execute(
            "SELECT * FROM purchase_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        return _enrich_decision(row)
    finally:
        connection.close()


def get_decision_by_id(decision_id):
    """Retrieve a single purchase decision by ID."""

    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT * FROM purchase_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        return _enrich_decision(row) if row else None
    finally:
        connection.close()


def get_pending_decisions():
    """Retrieve all pending owner approval decisions."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT * FROM purchase_decisions
            WHERE decision_status = 'PENDING'
            ORDER BY id DESC
            """
        ).fetchall()
        return [_enrich_decision(row) for row in rows]
    finally:
        connection.close()


def get_recent_decisions(limit=20):
    """Retrieve recent purchase approval decisions."""

    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT * FROM purchase_decisions
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [_enrich_decision(row) for row in rows]
    finally:
        connection.close()


def record_owner_decision(
    decision_id,
    actor_telegram_id,
    decision,
    notes=None,
):
    """Record an APPROVED or REJECTED decision exclusively from the configured owner."""

    owner_id = get_owner_telegram_id()
    if owner_id is None:
        raise PermissionError(
            "Owner Telegram ID is not configured. Please set FACTORYMATE_OWNER_TELEGRAM_ID in .env."
        )

    if not is_owner_telegram_id(actor_telegram_id):
        raise PermissionError(
            "Unauthorized: only the configured factory owner can approve or reject purchase decisions."
        )

    normalized = str(decision or "").strip().upper()
    if normalized not in ("APPROVED", "REJECTED"):
        raise ValueError("Decision must be APPROVED or REJECTED.")

    notes_clean = str(notes).strip()[:500] if notes and str(notes).strip() else None

    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT * FROM purchase_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()

        if not row:
            raise ValueError(f"Decision #{decision_id} was not found.")

        if row["decision_status"] != "PENDING":
            raise ValueError(
                f"Decision #{decision_id} is already finalized ({row['decision_status']})."
            )

        cursor = connection.execute(
            """
            UPDATE purchase_decisions
            SET
                decision_status = ?,
                owner_telegram_id = ?,
                decision_notes = COALESCE(?, decision_notes),
                decided_at = CURRENT_TIMESTAMP
            WHERE id = ? AND decision_status = 'PENDING'
            """,
            (normalized, owner_id, notes_clean, decision_id),
        )
        connection.commit()

        if cursor.rowcount != 1:
            raise RuntimeError("Could not update purchase decision.")

        updated = connection.execute(
            "SELECT * FROM purchase_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        return _enrich_decision(updated)
    finally:
        connection.close()
