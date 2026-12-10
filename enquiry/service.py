"""Persistence and state-transition service for owner-reviewed buyer enquiries.

Enforces owner-only authorization, parameterized SQLite queries against the
existing ``buyer_enquiries`` table, strict ``DRAFT -> APPROVED`` and
``DRAFT -> CANCELLED`` transitions, and safety validation reusing
``enquiry.extractor.validate_question_safety``.

Never sends messages to buyers, creates buyer accounts, or calculates prices.
"""

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging

from approval_service import get_owner_telegram_id, is_owner_telegram_id
from database import get_connection
from enquiry.extractor import (
    MAX_CLARIFYING_QUESTIONS,
    validate_question_safety,
)
from supplier_service import mask_telegram_id

ALLOWED_ENQUIRY_STATUSES = ("DRAFT", "APPROVED", "CANCELLED")


class AlreadyApprovedEnquiryError(ValueError):
    """Raised when attempting to re-approve or modify an already approved enquiry."""


def _now_utc_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _require_owner(owner_telegram_id):
    configured_owner = get_owner_telegram_id()
    if configured_owner is None:
        raise PermissionError(
            "FACTORYMATE_OWNER_TELEGRAM_ID is not configured."
        )
    if not is_owner_telegram_id(owner_telegram_id):
        raise PermissionError(
            "Only the configured factory owner is authorized for this action."
        )
    return int(configured_owner)


def _json_safe(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(item) for item in obj]
    return obj


def _row_to_enquiry(row):
    if row is None:
        return None
    data = dict(row)
    data["extracted"] = json.loads(data.get("extracted_json") or "{}")
    data["missing_fields"] = json.loads(data.get("missing_fields_json") or "[]")
    data["questions"] = json.loads(data.get("questions_json") or "[]")
    return data


def create_enquiry_draft(owner_telegram_id, analysis):
    """Persist a new analyzed buyer enquiry in DRAFT status."""

    owner_id = _require_owner(owner_telegram_id)
    if not isinstance(analysis, dict) or not analysis.get("is_valid"):
        err = (analysis or {}).get("error") if isinstance(analysis, dict) else None
        raise ValueError(err or "Cannot save an invalid or empty buyer enquiry.")

    raw_text = (analysis.get("raw_text") or "").strip()
    if not raw_text:
        raise ValueError("Enquiry text cannot be empty.")

    extracted = analysis.get("extracted") or {}
    missing_fields = list(analysis.get("missing_fields") or [])
    questions = list(analysis.get("questions") or [])

    # Enforce safety and schema checks before persistence.
    validated_questions = validate_question_safety(
        questions,
        allowed_fields=missing_fields,
    )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO buyer_enquiries (
                    owner_telegram_id,
                    raw_text,
                    extracted_json,
                    missing_fields_json,
                    questions_json,
                    status,
                    created_at,
                    updated_at,
                    decided_at
                )
                VALUES (?, ?, ?, ?, ?, 'DRAFT', ?, ?, NULL)
                """,
                (
                    owner_id,
                    raw_text,
                    json.dumps(_json_safe(extracted), ensure_ascii=False),
                    json.dumps(missing_fields, ensure_ascii=False),
                    json.dumps(validated_questions, ensure_ascii=False),
                    now_str,
                    now_str,
                ),
            )
            enquiry_id = cursor.lastrowid
    finally:
        connection.close()

    logging.info(
        "Created buyer enquiry draft #%s for owner %s (missing=%s, questions=%s).",
        enquiry_id,
        mask_telegram_id(owner_id),
        missing_fields,
        len(validated_questions),
    )
    return get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)


def get_enquiry_by_id(enquiry_id, *, owner_telegram_id=None):
    """Retrieve a buyer enquiry by ID, optionally scoped to its owner."""

    connection = get_connection()
    try:
        if owner_telegram_id is not None:
            row = connection.execute(
                """
                SELECT *
                FROM buyer_enquiries
                WHERE id = ? AND owner_telegram_id = ?
                """,
                (int(enquiry_id), int(owner_telegram_id)),
            ).fetchone()
        else:
            row = connection.execute(
                """
                SELECT *
                FROM buyer_enquiries
                WHERE id = ?
                """,
                (int(enquiry_id),),
            ).fetchone()
    finally:
        connection.close()
    return _row_to_enquiry(row)


def get_active_enquiry_for_owner(owner_telegram_id):
    """Return the owner's latest DRAFT enquiry, or None."""

    owner_id = _require_owner(owner_telegram_id)
    connection = get_connection()
    try:
        row = connection.execute(
            """
            SELECT *
            FROM buyer_enquiries
            WHERE owner_telegram_id = ? AND status = 'DRAFT'
            ORDER BY id DESC
            LIMIT 1
            """,
            (owner_id,),
        ).fetchone()
    finally:
        connection.close()
    return _row_to_enquiry(row)


def get_latest_enquiry_for_owner(owner_telegram_id):
    """Return the owner's most recent enquiry regardless of status, or None."""

    owner_id = _require_owner(owner_telegram_id)
    connection = get_connection()
    try:
        row = connection.execute(
            """
            SELECT *
            FROM buyer_enquiries
            WHERE owner_telegram_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (owner_id,),
        ).fetchone()
    finally:
        connection.close()
    return _row_to_enquiry(row)


def _load_editable_draft(enquiry_id, owner_telegram_id):
    owner_id = _require_owner(owner_telegram_id)
    enquiry = get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)
    if enquiry is None:
        raise ValueError(f"Enquiry #{enquiry_id} not found.")

    if enquiry["status"] != "DRAFT":
        raise ValueError(
            f"Enquiry #{enquiry_id} is {enquiry['status']} and cannot be edited. "
            "Only DRAFT enquiries can be edited."
        )
    return owner_id, enquiry


def _persist_updated_questions(
    enquiry_id,
    owner_id,
    updated_questions,
    allowed_fields,
    log_detail,
):
    """Validate full question list with extractor safety filter and persist atomically."""

    # Validate the full question list using the exact extractor safety validator.
    validated_questions = validate_question_safety(
        updated_questions,
        allowed_fields=allowed_fields,
    )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE buyer_enquiries
                SET questions_json = ?, updated_at = ?
                WHERE id = ? AND owner_telegram_id = ? AND status = 'DRAFT'
                """,
                (
                    json.dumps(validated_questions, ensure_ascii=False),
                    now_str,
                    int(enquiry_id),
                    owner_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"Enquiry #{enquiry_id} is no longer in DRAFT status."
                )
    finally:
        connection.close()

    logging.info(
        "Edited enquiry #%s (%s) by owner %s.",
        enquiry_id,
        log_detail,
        mask_telegram_id(owner_id),
    )
    return get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)


def update_enquiry_question_by_number(
    enquiry_id,
    owner_telegram_id,
    *,
    question_number,
    english_text,
    hindi_text,
):
    """Replace a single numbered clarifying question on a DRAFT enquiry after safety validation."""

    owner_id, enquiry = _load_editable_draft(enquiry_id, owner_telegram_id)
    current_questions = list(enquiry["questions"] or [])
    if not current_questions:
        raise ValueError("This enquiry has no clarifying questions to edit.")

    if isinstance(question_number, bool):
        raise ValueError("Invalid question number.")
    try:
        num = int(str(question_number).strip())
    except (ValueError, TypeError) as exc:
        raise ValueError(
            f"Invalid question number '{question_number}'. "
            f"Choose a number between 1 and {len(current_questions)}."
        ) from exc

    if num < 1 or num > len(current_questions):
        raise ValueError(
            f"Invalid question number {num}. "
            f"Choose a number between 1 and {len(current_questions)}."
        )

    target_index = num - 1
    target_field = current_questions[target_index]["field"]
    allowed_fields = list(enquiry["missing_fields"] or [])
    if target_field not in allowed_fields:
        allowed_fields.append(target_field)

    updated_questions = []
    for idx, q in enumerate(current_questions):
        if idx == target_index:
            updated_questions.append({
                "field": target_field,
                "english": english_text,
                "hindi": hindi_text,
            })
        else:
            updated_questions.append({
                "field": q["field"],
                "english": q["english"],
                "hindi": q["hindi"],
            })

    return _persist_updated_questions(
        enquiry_id,
        owner_id,
        updated_questions,
        allowed_fields,
        f"question #{num} [{target_field}]",
    )


def update_enquiry_questions(
    enquiry_id,
    owner_telegram_id,
    *,
    field_id,
    english_text,
    hindi_text,
):
    """Replace or add a single clarifying question by field_id on a DRAFT enquiry."""

    owner_id, enquiry = _load_editable_draft(enquiry_id, owner_telegram_id)

    clean_field = (field_id or "").strip()
    allowed_fields = list(enquiry["missing_fields"] or [])
    if clean_field not in allowed_fields:
        raise ValueError(
            f"Field '{clean_field}' is not in this enquiry's missing or ambiguous fields "
            f"({', '.join(allowed_fields) if allowed_fields else 'none'})."
        )

    current_questions = list(enquiry["questions"] or [])
    updated_questions = []
    replaced = False
    candidate_entry = {
        "field": clean_field,
        "english": english_text,
        "hindi": hindi_text,
    }

    for q in current_questions:
        if q.get("field") == clean_field:
            updated_questions.append(candidate_entry)
            replaced = True
        else:
            updated_questions.append({
                "field": q["field"],
                "english": q["english"],
                "hindi": q["hindi"],
            })

    if not replaced:
        if len(updated_questions) >= MAX_CLARIFYING_QUESTIONS:
            raise ValueError(
                f"Cannot exceed {MAX_CLARIFYING_QUESTIONS} clarifying questions. "
                "Edit an existing field instead."
            )
        updated_questions.append(candidate_entry)

    return _persist_updated_questions(
        enquiry_id,
        owner_id,
        updated_questions,
        allowed_fields,
        f"field '{clean_field}'",
    )


def approve_enquiry(enquiry_id, owner_telegram_id):
    """Transition a DRAFT enquiry to APPROVED for manual copy-and-send only."""

    owner_id = _require_owner(owner_telegram_id)
    enquiry = get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)
    if enquiry is None:
        raise ValueError(f"Enquiry #{enquiry_id} not found.")

    if enquiry["status"] == "APPROVED":
        raise AlreadyApprovedEnquiryError(
            f"Enquiry #{enquiry_id} is already APPROVED (decided at {enquiry.get('decided_at')})."
        )
    if enquiry["status"] != "DRAFT":
        raise ValueError(
            f"Enquiry #{enquiry_id} is {enquiry['status']} and cannot be approved."
        )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE buyer_enquiries
                SET status = 'APPROVED', decided_at = ?, updated_at = ?
                WHERE id = ? AND owner_telegram_id = ? AND status = 'DRAFT'
                """,
                (now_str, now_str, int(enquiry_id), owner_id),
            )
            if cursor.rowcount != 1:
                raise AlreadyApprovedEnquiryError(
                    f"Enquiry #{enquiry_id} is no longer DRAFT and cannot be approved."
                )
    finally:
        connection.close()

    logging.info(
        "Approved buyer enquiry #%s (manual use only) by owner %s at %s.",
        enquiry_id,
        mask_telegram_id(owner_id),
        now_str,
    )
    return get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)


def cancel_enquiry(enquiry_id, owner_telegram_id):
    """Transition a DRAFT enquiry to CANCELLED without deleting the record."""

    owner_id = _require_owner(owner_telegram_id)
    enquiry = get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)
    if enquiry is None:
        raise ValueError(f"Enquiry #{enquiry_id} not found.")

    if enquiry["status"] != "DRAFT":
        raise ValueError(
            f"Enquiry #{enquiry_id} is already {enquiry['status']} and cannot be cancelled."
        )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE buyer_enquiries
                SET status = 'CANCELLED', decided_at = ?, updated_at = ?
                WHERE id = ? AND owner_telegram_id = ? AND status = 'DRAFT'
                """,
                (now_str, now_str, int(enquiry_id), owner_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"Enquiry #{enquiry_id} is no longer DRAFT and cannot be cancelled."
                )
    finally:
        connection.close()

    logging.info(
        "Cancelled buyer enquiry #%s by owner %s at %s.",
        enquiry_id,
        mask_telegram_id(owner_id),
        now_str,
    )
    return get_enquiry_by_id(enquiry_id, owner_telegram_id=owner_id)
