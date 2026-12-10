"""Deterministic Decimal procurement savings calculation engine for FactoryMate.

All money, quantity, rate, difference, and aggregate arithmetic uses Python's
``Decimal`` with intermediate precision preserved verbatim and ``ROUND_HALF_UP``
applied solely at display/output quantization.

Financial definitions match ``cost_service.py`` landed-cost policy:
- Material cost = quantity_kg * price_per_kg
- GST Included -> GST amount = 0
- GST Extra -> GST amount = material_cost * gst_rate / 100  (material only)
- Landed total = material_cost + transport + gst_amount
- Landed rate per kg = landed_total / quantity_kg
- Saving per kg = baseline_landed_rate_per_kg - actual_landed_rate_per_kg
- Saving at approval = saving_per_kg * actual_quantity_kg
  (Negative values represent price increases and are never clipped to zero.)

No Telegram, FastAPI, LLM/Gemini, or write database logic belongs here.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from quote_parser import (
    extract_material_spec_tokens,
    has_non_kg_unit_mismatch,
    normalize_material_key,
)
from savings.reader import fetch_purchase_decision_records
from supplier_service import is_sample_supplier

DEFAULT_REPORTING_PERIOD_DAYS = 30
DEFAULT_BASELINE_LOOKBACK_DAYS = 180
MIN_PERIOD_DAYS = 1
MAX_PERIOD_DAYS = 3650

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TWO_PLACES = Decimal("0.01")

# Stable primary exclusion reason identifiers (assigned at most once per record)
REASON_UNAPPROVED_DECISION = "unapproved_decision"
REASON_INVALID_DECISION_TIMESTAMP = "invalid_decision_timestamp"
REASON_DUPLICATE_APPROVED_QUOTATION = "duplicate_approved_quotation"
REASON_MISSING_QUOTATION = "missing_or_unlinked_quotation"
REASON_UNVERIFIED_SUPPLIER = "unregistered_or_unverified_supplier"
REASON_SAMPLE_SUPPLIER = "sample_or_test_supplier"
REASON_INCOMPLETE_QUOTATION = "incomplete_quotation"
REASON_MISSING_TRANSPORT = "missing_transport"
REASON_INVALID_GST = "invalid_gst_information"
REASON_INVALID_QUANTITY_OR_UNIT = "invalid_quantity_or_unsupported_unit"
REASON_INVALID_PRICE = "invalid_price"
REASON_UNMATCHED_MATERIAL_OR_SPECS = "unmatched_material_or_specs"
REASON_GST_BASIS_MISMATCH = "gst_basis_mismatch"
REASON_OUTSIDE_LOOKBACK_WINDOW = "outside_lookback_window"
REASON_SAME_QUOTATION_OR_DECISION = "same_quotation_or_decision"
REASON_NO_ELIGIBLE_PRIOR_BASELINE = "no_eligible_prior_baseline"

LABEL_FIRST_RECORDED_BASELINE = "first recorded purchase of this material, used as baseline"
LABEL_FIRST_RECORDED_UNPAIRED = "first purchase, nothing to compare yet"
LABEL_PAIRED_ACTUAL = "paired with prior qualifying baseline"

EXCLUSION_PRIORITY_ORDER = (
    REASON_UNAPPROVED_DECISION,
    REASON_INVALID_DECISION_TIMESTAMP,
    REASON_DUPLICATE_APPROVED_QUOTATION,
    REASON_MISSING_QUOTATION,
    REASON_UNVERIFIED_SUPPLIER,
    REASON_SAMPLE_SUPPLIER,
    REASON_INCOMPLETE_QUOTATION,
    REASON_MISSING_TRANSPORT,
    REASON_INVALID_GST,
    REASON_INVALID_QUANTITY_OR_UNIT,
    REASON_INVALID_PRICE,
    REASON_UNMATCHED_MATERIAL_OR_SPECS,
    REASON_SAME_QUOTATION_OR_DECISION,
    REASON_GST_BASIS_MISMATCH,
    REASON_OUTSIDE_LOOKBACK_WINDOW,
    REASON_NO_ELIGIBLE_PRIOR_BASELINE,
)


def quantize_money_half_up(value):
    """Quantize a Decimal amount to 2 decimal places using ROUND_HALF_UP."""

    if value is None:
        return None
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return dec.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def serialize_decimal_safe(obj):
    """Recursively convert Decimal values to JSON-safe fixed-point strings.

    Never converts financial Decimals to floats and never emits ``Decimal('...')``.
    """

    if isinstance(obj, Decimal):
        normalized = ZERO if obj == ZERO else obj
        txt = format(normalized, "f")
        if obj == ZERO and "." in format(obj, "f"):
            # Preserve requested/quantized scale such as Decimal('0.00') -> '0.00'
            raw = format(obj, "f")
            txt = raw[1:] if raw.startswith("-") else raw
        return txt
    if isinstance(obj, dict):
        return {str(k): serialize_decimal_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_decimal_safe(item) for item in obj]
    if isinstance(obj, (frozenset, set)):
        return [serialize_decimal_safe(item) for item in sorted(obj, key=str)]
    return obj


def _to_finite_decimal(raw_value):
    """Parse raw numeric input (never accepting bool/NaN/Inf) strictly into Decimal."""

    if raw_value is None or isinstance(raw_value, (bool, list, dict)):
        return None
    try:
        dec = raw_value if isinstance(raw_value, Decimal) else Decimal(str(raw_value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite():
        return None
    return dec


def validate_period_days(value, *, label="period_days"):
    """Validate an integer window in days within [1, 3650] without silent defaults."""

    if value is None or isinstance(value, (bool, float, list, dict)):
        raise ValueError(
            f"Invalid {label}: must be an integer between {MIN_PERIOD_DAYS} and {MAX_PERIOD_DAYS}."
        )
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[+-]?\d+", text):
            raise ValueError(
                f"Invalid {label} '{value}': must be an integer between {MIN_PERIOD_DAYS} and {MAX_PERIOD_DAYS}."
            )
        parsed = int(text)
    else:
        raise ValueError(
            f"Invalid {label}: must be an integer between {MIN_PERIOD_DAYS} and {MAX_PERIOD_DAYS}."
        )

    if parsed < MIN_PERIOD_DAYS or parsed > MAX_PERIOD_DAYS:
        raise ValueError(
            f"Invalid {label} ({parsed}): must be between {MIN_PERIOD_DAYS} and {MAX_PERIOD_DAYS} days."
        )
    return parsed


def _parse_utc_timestamp(raw_ts):
    """Parse SQLite CURRENT_TIMESTAMP or ISO-8601 strings into naive UTC datetime."""

    if raw_ts is None:
        return None
    if isinstance(raw_ts, datetime):
        dt = raw_ts
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt

    text = str(raw_ts).strip()
    if not text:
        return None

    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None

    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _format_utc_ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def calculate_quotation_landed_cost_decimal(record):
    """Compute Decimal landed cost fields mirroring cost_service.calculate_quotation_cost.

    Returns ``(True, None, payload)`` when valid, or ``(False, primary_reason, detail)``
    following the strict deterministic eligibility priority order.
    """

    if record.get("quotation_pk") is None:
        return False, REASON_MISSING_QUOTATION, "No linked quotation row found."

    if record.get("quotation_supplier_id") is None or record.get("registered_supplier_pk") is None:
        return False, REASON_UNVERIFIED_SUPPLIER, "Supplier is unregistered or not verified in suppliers table."

    if is_sample_supplier(
        supplier_name=record.get("supplier_name") or record.get("quotation_supplier_label"),
        company_name=record.get("supplier_company_name"),
        original_message=record.get("quotation_original_message"),
    ):
        return False, REASON_SAMPLE_SUPPLIER, "Sample/test supplier or quotation excluded."

    if str(record.get("quotation_status") or "").strip().upper() != "COMPLETE":
        return False, REASON_INCOMPLETE_QUOTATION, f"Quotation status is {record.get('quotation_status')!r}."

    transport_dec = _to_finite_decimal(record.get("quotation_transport"))
    if transport_dec is None or transport_dec < ZERO:
        return False, REASON_MISSING_TRANSPORT, "Transport amount is missing or negative."

    gst_raw = str(record.get("quotation_gst") or "").strip().lower()
    if gst_raw not in ("included", "extra"):
        return False, REASON_INVALID_GST, f"GST status {record.get('quotation_gst')!r} is invalid or unknown."

    if gst_raw == "extra":
        gst_rate_dec = _to_finite_decimal(record.get("quotation_gst_rate"))
        if gst_rate_dec is None or gst_rate_dec < ZERO or gst_rate_dec > HUNDRED:
            return False, REASON_INVALID_GST, "GST percentage is missing or out of bounds for GST Extra."
        gst_basis = ("extra", quantize_money_half_up(gst_rate_dec))
    else:
        gst_rate_dec = ZERO
        gst_basis = ("included", ZERO)

    qty_dec = _to_finite_decimal(record.get("quotation_quantity_kg"))
    if qty_dec is None or qty_dec <= ZERO:
        return False, REASON_INVALID_QUANTITY_OR_UNIT, "Quantity in kg is missing or non-positive."

    # Guard against non-kg quoted units (pass integer 1 so quote_parser never casts qty_dec to float).
    if has_non_kg_unit_mismatch(record.get("quotation_original_message"), 1):
        return False, REASON_INVALID_QUANTITY_OR_UNIT, "Quotation uses incompatible non-kg units."

    price_dec = _to_finite_decimal(record.get("quotation_price_per_kg"))
    if price_dec is None or price_dec < ZERO:
        return False, REASON_INVALID_PRICE, "Price per kg is missing or negative."

    material_raw = record.get("quotation_material")
    normalized_material = normalize_material_key(material_raw)
    if not normalized_material:
        return False, REASON_UNMATCHED_MATERIAL_OR_SPECS, "Material name is missing or cannot be normalized."

    spec_tokens = (
        extract_material_spec_tokens(material_raw)
        | extract_material_spec_tokens(record.get("quotation_original_message"))
        | extract_material_spec_tokens(record.get("quote_rfq_specifications"))
        | extract_material_spec_tokens(record.get("decision_rfq_specifications"))
    )
    if not spec_tokens:
        return (
            False,
            REASON_UNMATCHED_MATERIAL_OR_SPECS,
            "No normalized grade/thickness/size specification tokens present; empty specs cannot be paired.",
        )

    material_cost_exact = qty_dec * price_dec
    gst_amount_exact = (
        (material_cost_exact * gst_rate_dec) / HUNDRED
        if gst_raw == "extra"
        else ZERO
    )
    landed_total_exact = material_cost_exact + transport_dec + gst_amount_exact
    landed_rate_exact = landed_total_exact / qty_dec

    supplier_label = (
        record.get("supplier_company_name")
        or record.get("supplier_name")
        or record.get("quotation_supplier_label")
        or f"Supplier #{record['quotation_supplier_id']}"
    )

    return True, None, {
        "decision_id": int(record["decision_id"]),
        "quotation_id": int(record["quotation_pk"]),
        "supplier_id": int(record["quotation_supplier_id"]),
        "supplier_label": supplier_label,
        "material": material_raw,
        "normalized_material": normalized_material,
        "spec_tokens": frozenset(spec_tokens),
        "spec_tokens_sorted": sorted(spec_tokens),
        "unit": "kg",
        "quantity_kg": qty_dec,
        "material_rate_per_kg": price_dec,
        "material_cost": material_cost_exact,
        "gst_status": "Extra" if gst_raw == "extra" else "Included",
        "gst_rate": gst_rate_dec if gst_raw == "extra" else None,
        "gst_basis": gst_basis,
        "gst_basis_label": (
            f"Extra {quantize_money_half_up(gst_rate_dec)}%"
            if gst_raw == "extra"
            else "Included"
        ),
        "gst_amount": gst_amount_exact,
        "transport": transport_dec,
        "landed_total": landed_total_exact,
        "landed_rate_per_kg": landed_rate_exact,
    }


def _evaluate_baseline_candidate(actual_item, candidate_entry, lookback_start_utc):
    """Check whether a candidate entry qualifies as a baseline for ``actual_item``."""

    c_id = candidate_entry["decision_id"]
    c_qid = candidate_entry["quotation_id"]
    c_ts = candidate_entry["decided_at_utc"]

    # Must strictly precede actual decision by (decided_at_utc, decision_id)
    if c_ts > actual_item["decided_at_utc"] or (
        c_ts == actual_item["decided_at_utc"] and c_id >= actual_item["decision_id"]
    ):
        return False, None

    if c_id == actual_item["decision_id"] or (
        c_qid is not None and c_qid == actual_item["quotation_id"]
    ):
        return False, REASON_SAME_QUOTATION_OR_DECISION

    if not candidate_entry["is_record_eligible"]:
        return False, candidate_entry["record_exclusion_reason"]

    c_payload = candidate_entry["payload"]

    if (
        c_payload["normalized_material"] != actual_item["normalized_material"]
        or c_payload["spec_tokens"] != actual_item["spec_tokens"]
    ):
        return False, REASON_UNMATCHED_MATERIAL_OR_SPECS

    if c_ts < lookback_start_utc:
        return False, REASON_OUTSIDE_LOOKBACK_WINDOW

    if c_payload["unit"] != actual_item["unit"]:
        return False, REASON_INVALID_QUANTITY_OR_UNIT

    if c_payload["gst_basis"] != actual_item["gst_basis"]:
        return False, REASON_GST_BASIS_MISMATCH

    return True, None


def _pick_unpaired_primary_reason(skipped_reasons):
    """Select one deterministic primary reason when a material had a prior matching candidate that failed."""

    if not skipped_reasons:
        return REASON_NO_ELIGIBLE_PRIOR_BASELINE

    prior_priority = (
        REASON_SAME_QUOTATION_OR_DECISION,
        REASON_GST_BASIS_MISMATCH,
        REASON_OUTSIDE_LOOKBACK_WINDOW,
    )
    reason_set = set(skipped_reasons)
    for reason in prior_priority:
        if reason in reason_set:
            return reason
    return REASON_NO_ELIGIBLE_PRIOR_BASELINE


def _format_audit_side(item_payload, decided_at_utc):
    """Format an actual or baseline side keeping exact Decimals plus display-rounded fields."""

    return {
        "decision_id": item_payload["decision_id"],
        "quotation_id": item_payload["quotation_id"],
        "decided_at_utc": _format_utc_ts(decided_at_utc),
        "supplier_id": item_payload["supplier_id"],
        "supplier_label": item_payload["supplier_label"],
        "material": item_payload["material"],
        "normalized_material": item_payload["normalized_material"],
        "spec_tokens": list(item_payload["spec_tokens_sorted"]),
        "unit": item_payload["unit"],
        "quantity_kg": item_payload["quantity_kg"],
        "quantity_kg_display": quantize_money_half_up(item_payload["quantity_kg"]),
        "material_rate_per_kg": item_payload["material_rate_per_kg"],
        "material_rate_per_kg_display": quantize_money_half_up(item_payload["material_rate_per_kg"]),
        "material_cost": item_payload["material_cost"],
        "material_cost_display": quantize_money_half_up(item_payload["material_cost"]),
        "gst_status": item_payload["gst_status"],
        "gst_rate": item_payload["gst_rate"],
        "gst_basis_label": item_payload["gst_basis_label"],
        "gst_amount": item_payload["gst_amount"],
        "gst_amount_display": quantize_money_half_up(item_payload["gst_amount"]),
        "transport": item_payload["transport"],
        "transport_display": quantize_money_half_up(item_payload["transport"]),
        "landed_total": item_payload["landed_total"],
        "landed_total_display": quantize_money_half_up(item_payload["landed_total"]),
        "landed_rate_per_kg": item_payload["landed_rate_per_kg"],
        "landed_rate_per_kg_display": quantize_money_half_up(item_payload["landed_rate_per_kg"]),
    }


def evaluate_savings_from_records(
    records,
    *,
    reporting_period_days=DEFAULT_REPORTING_PERIOD_DAYS,
    baseline_lookback_days=DEFAULT_BASELINE_LOOKBACK_DAYS,
    as_of=None,
):
    """Pure deterministic Decimal savings computation over fetched decision records.

    Guarantees each excluded decision row is counted at most once under its primary
    exclusion reason, retains only the earliest APPROVED decision per quotation_id,
    never uses LLM/float math, and returns ``user_summary == "Not enough history"``
    whenever zero eligible actual/baseline pairs exist.
    """

    period_days = validate_period_days(reporting_period_days, label="reporting_period_days")
    lookback_days = validate_period_days(baseline_lookback_days, label="baseline_lookback_days")

    as_of_utc = _parse_utc_timestamp(as_of) if as_of is not None else _parse_utc_timestamp(datetime.now(timezone.utc))
    if as_of_utc is None:
        raise ValueError("Invalid as_of timestamp.")

    report_start_utc = as_of_utc - timedelta(days=period_days)
    report_end_utc = as_of_utc

    exclusions_by_reason = {}
    excluded_details = []
    seen_excluded_ids = set()

    def _record_exclusion(decision_id, quotation_id, decision_status, ts_str, reason, detail):
        if decision_id in seen_excluded_ids:
            return
        seen_excluded_ids.add(decision_id)
        exclusions_by_reason[reason] = exclusions_by_reason.get(reason, 0) + 1
        excluded_details.append({
            "decision_id": decision_id,
            "quotation_id": quotation_id,
            "decision_status": decision_status,
            "decided_at_utc": ts_str,
            "primary_reason": reason,
            "detail": detail,
        })

    approved_with_ts = []
    outside_window_records = []

    for row in records:
        d_id = int(row["decision_id"])
        q_id = row.get("decision_quotation_id")
        status = str(row.get("decision_status") or "").strip().upper()
        ts_raw = row.get("decision_decided_at") if status == "APPROVED" else (
            row.get("decision_decided_at") or row.get("decision_created_at")
        )
        parsed_ts = _parse_utc_timestamp(ts_raw)
        ts_str = _format_utc_ts(parsed_ts) if parsed_ts is not None else None

        if status != "APPROVED":
            # Only attribute unapproved decisions inside/up to reporting window, or unparseable timestamps.
            if parsed_ts is None or report_start_utc <= parsed_ts <= report_end_utc:
                _record_exclusion(
                    d_id,
                    q_id,
                    status,
                    ts_str,
                    REASON_UNAPPROVED_DECISION,
                    f"Decision status is {status!r} (only APPROVED decisions count).",
                )
            else:
                outside_window_records.append(d_id)
            continue

        if parsed_ts is None:
            _record_exclusion(
                d_id,
                q_id,
                status,
                None,
                REASON_INVALID_DECISION_TIMESTAMP,
                "APPROVED decision is missing a valid decided_at UTC timestamp.",
            )
            continue

        if parsed_ts > report_end_utc:
            outside_window_records.append(d_id)
            continue

        approved_with_ts.append({
            "decision_id": d_id,
            "quotation_id": int(q_id) if q_id is not None else None,
            "decided_at_utc": parsed_ts,
            "raw_row": row,
        })

    # Deterministic chronological sort for duplicate detection & baseline search
    approved_with_ts.sort(key=lambda r: (r["decided_at_utc"], r["decision_id"]))

    earliest_quotation_seen = {}
    non_duplicate_approved = []
    duplicate_approved_decisions_excluded = 0

    for entry in approved_with_ts:
        qid = entry["quotation_id"]
        d_id = entry["decision_id"]
        ts = entry["decided_at_utc"]
        if qid is not None:
            if qid in earliest_quotation_seen:
                duplicate_approved_decisions_excluded += 1
                first_id = earliest_quotation_seen[qid]
                _record_exclusion(
                    d_id,
                    qid,
                    "APPROVED",
                    _format_utc_ts(ts),
                    REASON_DUPLICATE_APPROVED_QUOTATION,
                    f"Duplicate APPROVED decision for quotation #{qid} (earliest kept is Decision #{first_id}).",
                )
                continue
            earliest_quotation_seen[qid] = d_id

        ok, reason, payload_or_detail = calculate_quotation_landed_cost_decimal(entry["raw_row"])
        non_duplicate_approved.append({
            "decision_id": d_id,
            "quotation_id": qid,
            "decided_at_utc": ts,
            "is_record_eligible": ok,
            "record_exclusion_reason": reason,
            "record_detail": None if ok else payload_or_detail,
            "payload": payload_or_detail if ok else None,
        })

    eligible_actual_candidates = []
    actual_approved_decisions_examined = duplicate_approved_decisions_excluded

    for entry in non_duplicate_approved:
        ts = entry["decided_at_utc"]
        if ts < report_start_utc:
            # Historical prior decision outside reporting period (candidate baseline pool only).
            outside_window_records.append(entry["decision_id"])
            continue

        actual_approved_decisions_examined += 1
        if not entry["is_record_eligible"]:
            _record_exclusion(
                entry["decision_id"],
                entry["quotation_id"],
                "APPROVED",
                _format_utc_ts(ts),
                entry["record_exclusion_reason"],
                entry["record_detail"],
            )
            continue

        eligible_actual_candidates.append(entry)

    # Sort baseline pool newest-first deterministically: (decided_at_utc DESC, decision_id DESC)
    baseline_pool_desc = sorted(
        non_duplicate_approved,
        key=lambda r: (r["decided_at_utc"], r["decision_id"]),
        reverse=True,
    )

    pairs = []
    gross_savings_exact = ZERO
    price_increases_exact = ZERO
    paired_actual_ids = set()
    used_as_baseline_ids = set()
    pending_unpaired = []

    for actual_entry in eligible_actual_candidates:
        actual_payload = actual_entry["payload"]
        actual_ts = actual_entry["decided_at_utc"]
        lookback_start_utc = actual_ts - timedelta(days=lookback_days)

        matched_baseline = None
        skipped_prior = []

        for cand in baseline_pool_desc:
            # Strictly prior only: earlier timestamp OR identical timestamp with lower decision_id
            if cand["decided_at_utc"] > actual_ts or (
                cand["decided_at_utc"] == actual_ts and cand["decision_id"] >= actual_entry["decision_id"]
            ):
                continue

            ok, reject_reason = _evaluate_baseline_candidate(
                {**actual_payload, "decided_at_utc": actual_ts},
                cand,
                lookback_start_utc,
            )
            if ok:
                matched_baseline = cand
                break
            if reject_reason is not None:
                skipped_prior.append({
                    "decision_id": cand["decision_id"],
                    "quotation_id": cand["quotation_id"],
                    "decided_at_utc": _format_utc_ts(cand["decided_at_utc"]),
                    "reason": reject_reason,
                })

        if matched_baseline is None:
            unpaired_reason = _pick_unpaired_primary_reason(
                [item["reason"] for item in skipped_prior]
            )
            pending_unpaired.append((actual_entry, unpaired_reason))
            continue

        paired_actual_ids.add(actual_entry["decision_id"])
        used_as_baseline_ids.add(matched_baseline["decision_id"])

        b_payload = matched_baseline["payload"]
        diff_per_kg_exact = b_payload["landed_rate_per_kg"] - actual_payload["landed_rate_per_kg"]
        saving_exact = diff_per_kg_exact * actual_payload["quantity_kg"]

        if saving_exact > ZERO:
            gross_savings_exact += saving_exact
        elif saving_exact < ZERO:
            price_increases_exact += abs(saving_exact)

        actual_side = _format_audit_side(actual_payload, actual_ts)
        baseline_side = _format_audit_side(b_payload, matched_baseline["decided_at_utc"])
        diff_disp = quantize_money_half_up(diff_per_kg_exact)
        saving_disp = quantize_money_half_up(saving_exact)
        is_increase = saving_exact < ZERO

        pairs.append({
            "actual": actual_side,
            "baseline": baseline_side,
            "derivation": {
                "baseline_landed_total": b_payload["landed_total"],
                "baseline_landed_total_display": baseline_side["landed_total_display"],
                "baseline_landed_rate_per_kg": b_payload["landed_rate_per_kg"],
                "baseline_landed_rate_per_kg_display": baseline_side["landed_rate_per_kg_display"],
                "actual_landed_total": actual_payload["landed_total"],
                "actual_landed_total_display": actual_side["landed_total_display"],
                "actual_landed_rate_per_kg": actual_payload["landed_rate_per_kg"],
                "actual_landed_rate_per_kg_display": actual_side["landed_rate_per_kg_display"],
                "difference_per_kg": diff_per_kg_exact,
                "difference_per_kg_display": diff_disp,
                "actual_quantity_kg": actual_payload["quantity_kg"],
                "actual_quantity_kg_display": actual_side["quantity_kg_display"],
                "saving_at_approval_exact": saving_exact,
                "saving_at_approval_display": saving_disp,
                "is_price_increase": is_increase,
                "direction": (
                    "PRICE_INCREASE"
                    if is_increase
                    else ("SAVING" if saving_exact > ZERO else "UNCHANGED")
                ),
                "formula_text": (
                    f"({baseline_side['landed_rate_per_kg_display']} - {actual_side['landed_rate_per_kg_display']}) "
                    f"* {actual_side['quantity_kg_display']} = {saving_disp}"
                ),
                "baseline_lookback_start_utc": _format_utc_ts(lookback_start_utc),
                "baseline_lookback_end_utc": _format_utc_ts(actual_ts),
                "skipped_prior_candidates": skipped_prior,
            },
        })

    # Classify eligible unpaired decisions:
    # - Case A: A first qualifying purchase of its material/specification that WAS used as a baseline
    #   for a later decision is recorded in baseline_only_decisions
    #   ("first recorded purchase of this material, used as baseline"), and is NOT excluded.
    # - Case B: A first qualifying purchase of its material/specification with no prior matching purchase
    #   and not yet used as a baseline is recorded in informational_decisions
    #   ("first purchase, nothing to compare yet"), and is NOT excluded.
    # - Real matching-group failures (e.g. gst_basis_mismatch, outside_lookback_window) remain excluded.
    baseline_only_decisions = []
    informational_decisions = []
    excluded_unpaired_ids = set()
    for actual_entry, unpaired_reason in pending_unpaired:
        d_id = actual_entry["decision_id"]
        if unpaired_reason == REASON_NO_ELIGIBLE_PRIOR_BASELINE and d_id in used_as_baseline_ids:
            formatted = _format_audit_side(actual_entry["payload"], actual_entry["decided_at_utc"])
            formatted["classification"] = "BASELINE_ONLY"
            formatted["eligible_as_baseline"] = True
            formatted["eligible_as_actual"] = True
            formatted["has_prior_baseline"] = False
            formatted["used_as_baseline"] = True
            formatted["classification_label"] = LABEL_FIRST_RECORDED_BASELINE
            baseline_only_decisions.append(formatted)
        elif unpaired_reason == REASON_NO_ELIGIBLE_PRIOR_BASELINE:
            formatted = _format_audit_side(actual_entry["payload"], actual_entry["decided_at_utc"])
            formatted["classification"] = "INFORMATIONAL"
            formatted["eligible_as_baseline"] = True
            formatted["eligible_as_actual"] = True
            formatted["has_prior_baseline"] = False
            formatted["used_as_baseline"] = False
            formatted["classification_label"] = LABEL_FIRST_RECORDED_UNPAIRED
            informational_decisions.append(formatted)
        else:
            excluded_unpaired_ids.add(d_id)
            _record_exclusion(
                d_id,
                actual_entry["quotation_id"],
                "APPROVED",
                _format_utc_ts(actual_entry["decided_at_utc"]),
                unpaired_reason,
                "No eligible qualifying prior approved purchase decision within look-back window.",
            )

    eligible_decisions_annotated = []
    for entry in eligible_actual_candidates:
        d_id = entry["decision_id"]
        has_prior = d_id in paired_actual_ids
        used_as_base = d_id in used_as_baseline_ids
        formatted = _format_audit_side(entry["payload"], entry["decided_at_utc"])
        formatted["eligible_as_baseline"] = True
        formatted["eligible_as_actual"] = True
        formatted["has_prior_baseline"] = has_prior
        formatted["used_as_baseline"] = used_as_base
        if has_prior:
            formatted["classification"] = "PAIRED_ACTUAL"
            formatted["classification_label"] = LABEL_PAIRED_ACTUAL
        elif used_as_base:
            formatted["classification"] = "BASELINE_ONLY"
            formatted["classification_label"] = LABEL_FIRST_RECORDED_BASELINE
        elif d_id in excluded_unpaired_ids:
            formatted["classification"] = "EXCLUDED"
            formatted["classification_label"] = "excluded (prior matching candidate ineligible)"
        else:
            formatted["classification"] = "INFORMATIONAL"
            formatted["classification_label"] = LABEL_FIRST_RECORDED_UNPAIRED
        eligible_decisions_annotated.append(formatted)

    net_saving_exact = gross_savings_exact - price_increases_exact
    has_pairs = len(pairs) > 0

    # Summary count semantics:
    # - total_records_examined: total rows inspected in purchase_decisions.
    # - eligible_decisions_count: reporting-window APPROVED decisions passing record eligibility.
    # - eligible_pairs_count: eligible reporting-window decisions that matched a prior baseline.
    # - baseline_only_decisions_count: reporting-window eligible purchases with no prior baseline
    #   that were actually used as baselines for later purchases (never counted as excluded).
    # - excluded_records_count: records excluded due to ineligibility, duplication, or missing/mismatched
    #   baseline (excluding first-purchase baselines already accounted for in baseline_only_decisions_count).
    return {
        "status": "OK" if has_pairs else "NOT_ENOUGH_HISTORY",
        "user_summary": (
            f"Saving at approval: Rs {quantize_money_half_up(net_saving_exact)}"
            if has_pairs
            else "Not enough history"
        ),
        "evidence_basis": "OWNER_APPROVAL_ONLY_NO_INVOICE_OR_DELIVERY_PROOF",
        "reporting_period_days": period_days,
        "baseline_lookback_days": lookback_days,
        "as_of_utc": _format_utc_ts(as_of_utc),
        "reporting_window_start_utc": _format_utc_ts(report_start_utc),
        "reporting_window_end_utc": _format_utc_ts(report_end_utc),
        "gross_savings": gross_savings_exact if has_pairs else None,
        "gross_savings_display": quantize_money_half_up(gross_savings_exact) if has_pairs else None,
        "price_increases": price_increases_exact if has_pairs else None,
        "price_increases_display": quantize_money_half_up(price_increases_exact) if has_pairs else None,
        "net_saving": net_saving_exact if has_pairs else None,
        "net_saving_display": quantize_money_half_up(net_saving_exact) if has_pairs else None,
        "total_records_examined": len(records),
        "actual_approved_decisions_examined": actual_approved_decisions_examined,
        "outside_reporting_window_count": len(outside_window_records),
        "eligible_decisions_count": len(eligible_actual_candidates),
        "eligible_pairs_count": len(pairs),
        "baseline_only_decisions_count": len(baseline_only_decisions),
        "baseline_only_decisions": baseline_only_decisions,
        "informational_decisions_count": len(informational_decisions),
        "informational_decisions": informational_decisions,
        "excluded_records_count": len(excluded_details),
        "duplicate_approved_decisions_excluded": duplicate_approved_decisions_excluded,
        "exclusions_by_reason": exclusions_by_reason,
        "excluded_details": excluded_details,
        "eligible_decisions": eligible_decisions_annotated,
        "pairs": pairs,
    }


def calculate_procurement_savings(
    *,
    reporting_period_days=DEFAULT_REPORTING_PERIOD_DAYS,
    baseline_lookback_days=DEFAULT_BASELINE_LOOKBACK_DAYS,
    as_of=None,
    db_path=None,
):
    """Read-only entrypoint: fetch records via mode=ro + query_only and evaluate Decimal savings."""

    period_days = validate_period_days(reporting_period_days, label="reporting_period_days")
    lookback_days = validate_period_days(baseline_lookback_days, label="baseline_lookback_days")
    records = fetch_purchase_decision_records(db_path=db_path)
    return evaluate_savings_from_records(
        records,
        reporting_period_days=period_days,
        baseline_lookback_days=lookback_days,
        as_of=as_of,
    )
