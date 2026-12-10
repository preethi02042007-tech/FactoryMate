"""Read-only quote protection and quote spread reporting for FactoryMate.

Strictly read-only reporting over existing persisted tables:
- Quote protection reads ``customer_quotes`` and ``quote_margin_overrides``
  only, reporting flagged shortfalls/losses for unoverridden blocked quotes,
  separate overridden counts, and clean approved counts.
- Quote spread reads ``quotations``, ``suppliers``, and optional ``rfqs`` only,
  computing landed rates via the exact ``Decimal`` landed-cost formula when at
  least two distinct registered non-sample suppliers match on material, non-empty
  specification tokens, kg unit, and GST basis.

Never modifies database records, schema, quoting code, or LLM state, and
never exposes Telegram IDs, phone numbers, or other private contact fields.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from quote_parser import extract_material_spec_tokens, normalize_material_key
from savings.engine import (
    REASON_UNMATCHED_MATERIAL_OR_SPECS,
    ZERO,
    _parse_utc_timestamp,
    _to_finite_decimal,
    calculate_quotation_landed_cost_decimal,
    quantize_money_half_up,
    validate_period_days,
)
from savings.reader import (
    fetch_quote_protection_records,
    fetch_quote_spread_records,
)

QUOTE_PROTECTION_LIMITATION = "Blocked quotes later repriced in place are not recorded."
QUOTE_PROTECTION_REJECTED_POLICY = (
    "Quotes with status='REJECTED' are reported separately under rejected_quotes "
    "rather than unoverridden blocked categories because customer_quotes does not record rejection reasons."
)
QUOTE_SPREAD_LABEL = "Quote spread only, not savings."
QUOTE_SPREAD_SELECTION_POLICY = (
    "Only eligible quotations enter the candidate pool; ineligible quotations are excluded upfront "
    "and cannot replace an eligible quotation or enter the spread. Within each compatible group, "
    "at most one quotation per distinct supplier is selected using the latest eligible quotation "
    "ordered by (created_at_utc DESC, quotation_id DESC)."
)
REASON_SINGLE_SUPPLIER_ONLY = "single_supplier_only"
REASON_OUTSIDE_REPORTING_WINDOW = "outside_reporting_window"
REASON_OLDER_SUPPLIER_QUOTE_SUPERSEDED = "older_supplier_quote_superseded"


def _dec_or_zero(value):
    dec = _to_finite_decimal(value)
    return dec if dec is not None else ZERO


def evaluate_quote_protection_from_records(
    quotes,
    overrides,
    *,
    reporting_period_days=None,
    as_of=None,
):
    """Classify persisted customer quotes and overrides deterministically using Decimal."""

    period_days = (
        validate_period_days(reporting_period_days, label="reporting_period_days")
        if reporting_period_days is not None
        else None
    )
    as_of_utc = (
        _parse_utc_timestamp(as_of)
        if as_of is not None
        else _parse_utc_timestamp(datetime.now(timezone.utc))
    )
    if as_of_utc is None:
        raise ValueError("Invalid as_of timestamp.")
    report_start_utc = (
        as_of_utc - timedelta(days=period_days)
        if period_days is not None
        else None
    )

    overrides_by_quote_id = defaultdict(list)
    for ov in overrides or []:
        if ov.get("quote_id") is not None:
            overrides_by_quote_id[int(ov["quote_id"])].append(ov)

    blocked_min_margin_count = 0
    blocked_min_margin_flagged_shortfall = ZERO
    blocked_below_cost_count = 0
    blocked_below_cost_flagged_loss = ZERO
    blocked_below_cost_flagged_shortfall = ZERO

    overridden_count = 0
    overridden_below_min_margin_count = 0
    overridden_below_cost_count = 0
    overridden_shortfall_total = ZERO
    overridden_loss_total = ZERO

    clean_approved_count = 0
    rejected_count = 0
    rejected_with_blocked_guardrail_count = 0
    rejected_without_blocked_guardrail_count = 0
    other_unblocked_count = 0
    quotes_examined = 0
    outside_window_count = 0

    blocked_min_margin_items = []
    blocked_below_cost_items = []
    overridden_items = []
    clean_approved_items = []
    rejected_items = []

    for q in quotes or []:
        qid = int(q["id"])
        if report_start_utc is not None:
            ts = _parse_utc_timestamp(q.get("decided_at") or q.get("created_at"))
            if ts is None or ts < report_start_utc or ts > as_of_utc:
                outside_window_count += 1
                continue

        quotes_examined += 1
        status = str(q.get("status") or "").strip().upper()
        guardrail_status = str(q.get("guardrail_status") or "").strip().upper()
        linked_overrides = overrides_by_quote_id.get(qid, [])
        is_overridden = status == "OVERRIDDEN_APPROVED" or len(linked_overrides) > 0

        shortfall_dec = _dec_or_zero(q.get("shortfall"))
        loss_dec = _dec_or_zero(q.get("loss_amount"))
        if linked_overrides and shortfall_dec == ZERO:
            shortfall_dec = _dec_or_zero(linked_overrides[-1].get("shortfall"))
        if linked_overrides and loss_dec == ZERO:
            loss_dec = _dec_or_zero(linked_overrides[-1].get("loss_amount"))

        if is_overridden:
            overridden_count += 1
            override_type = (
                str(linked_overrides[-1].get("override_type") or "").strip().upper()
                if linked_overrides
                else guardrail_status
            )
            if "BELOW_COST" in override_type or guardrail_status == "BLOCKED_BELOW_COST":
                overridden_below_cost_count += 1
            else:
                overridden_below_min_margin_count += 1
            overridden_shortfall_total += shortfall_dec
            overridden_loss_total += loss_dec
            overridden_items.append({
                "quote_id": qid,
                "material": q.get("material"),
                "status": status,
                "guardrail_status": guardrail_status,
                "category": "overridden",
                "is_protected": False,
                "shortfall_display": quantize_money_half_up(shortfall_dec),
                "loss_amount_display": quantize_money_half_up(loss_dec),
                "decided_at": q.get("decided_at"),
            })
        elif status == "REJECTED":
            # Explicitly rejected quotes are tracked separately; rejection reason is not recorded.
            rejected_count += 1
            was_blocked = guardrail_status in ("BLOCKED_BELOW_MIN_MARGIN", "BLOCKED_BELOW_COST")
            if was_blocked:
                rejected_with_blocked_guardrail_count += 1
            else:
                rejected_without_blocked_guardrail_count += 1
            rejected_items.append({
                "quote_id": qid,
                "material": q.get("material"),
                "status": status,
                "guardrail_status": guardrail_status,
                "had_blocked_guardrail": was_blocked,
                "counted_as_unoverridden_blocked": False,
                "decided_at": q.get("decided_at"),
            })
        elif guardrail_status == "BLOCKED_BELOW_MIN_MARGIN":
            blocked_min_margin_count += 1
            blocked_min_margin_flagged_shortfall += shortfall_dec
            blocked_min_margin_items.append({
                "quote_id": qid,
                "material": q.get("material"),
                "status": status,
                "guardrail_status": guardrail_status,
                "label": "flagged",
                "flagged_shortfall": shortfall_dec,
                "flagged_shortfall_display": quantize_money_half_up(shortfall_dec),
                "created_at": q.get("created_at"),
            })
        elif guardrail_status == "BLOCKED_BELOW_COST":
            blocked_below_cost_count += 1
            blocked_below_cost_flagged_loss += loss_dec
            blocked_below_cost_flagged_shortfall += shortfall_dec
            blocked_below_cost_items.append({
                "quote_id": qid,
                "material": q.get("material"),
                "status": status,
                "guardrail_status": guardrail_status,
                "label": "flagged",
                "flagged_loss": loss_dec,
                "flagged_loss_display": quantize_money_half_up(loss_dec),
                "flagged_shortfall": shortfall_dec,
                "flagged_shortfall_display": quantize_money_half_up(shortfall_dec),
                "created_at": q.get("created_at"),
            })
        elif status == "APPROVED":
            clean_approved_count += 1
            clean_approved_items.append({
                "quote_id": qid,
                "material": q.get("material"),
                "status": status,
                "guardrail_status": guardrail_status,
                "proposed_price_display": quantize_money_half_up(_dec_or_zero(q.get("proposed_price"))),
                "decided_at": q.get("decided_at"),
            })
        else:
            other_unblocked_count += 1

    return {
        "reporting_period_days": period_days,
        "limitation": QUOTE_PROTECTION_LIMITATION,
        "rejected_quote_policy": QUOTE_PROTECTION_REJECTED_POLICY,
        "evidence_basis": "PERSISTED_CUSTOMER_QUOTES_AND_OVERRIDES_ONLY",
        "quotes_examined": quotes_examined,
        "outside_window_count": outside_window_count,
        "categories": {
            "blocked_below_min_margin_not_overridden": {
                "count": blocked_min_margin_count,
                "label": "flagged",
                "flagged_shortfall": blocked_min_margin_flagged_shortfall,
                "flagged_shortfall_display": quantize_money_half_up(
                    blocked_min_margin_flagged_shortfall
                ),
                "items": blocked_min_margin_items,
            },
            "blocked_below_cost_not_overridden": {
                "count": blocked_below_cost_count,
                "label": "flagged",
                "flagged_loss": blocked_below_cost_flagged_loss,
                "flagged_loss_display": quantize_money_half_up(
                    blocked_below_cost_flagged_loss
                ),
                "flagged_shortfall": blocked_below_cost_flagged_shortfall,
                "flagged_shortfall_display": quantize_money_half_up(
                    blocked_below_cost_flagged_shortfall
                ),
                "items": blocked_below_cost_items,
            },
            "overridden_quotes": {
                "count": overridden_count,
                "below_min_margin_count": overridden_below_min_margin_count,
                "below_cost_count": overridden_below_cost_count,
                "shortfall_total": overridden_shortfall_total,
                "shortfall_total_display": quantize_money_half_up(overridden_shortfall_total),
                "loss_total": overridden_loss_total,
                "loss_total_display": quantize_money_half_up(overridden_loss_total),
                "counted_as_flagged_or_protected": False,
                "items": overridden_items,
            },
            "clean_approved_quotes": {
                "count": clean_approved_count,
                "internal_approval_only": True,
                "items": clean_approved_items,
            },
            "rejected_quotes": {
                "count": rejected_count,
                "with_blocked_guardrail_count": rejected_with_blocked_guardrail_count,
                "without_blocked_guardrail_count": rejected_without_blocked_guardrail_count,
                "counted_as_unoverridden_blocked": False,
                "items": rejected_items,
            },
        },
        "other_non_blocked_count": other_unblocked_count,
    }


def get_quote_protection_summary(
    *,
    reporting_period_days=None,
    as_of=None,
    db_path=None,
):
    """Read-only entrypoint returning customer quote guardrail and override categories."""

    data = fetch_quote_protection_records(db_path=db_path)
    return evaluate_quote_protection_from_records(
        data["quotes"],
        data["overrides"],
        reporting_period_days=reporting_period_days,
        as_of=as_of,
    )


def evaluate_quote_spread_from_records(
    records,
    *,
    material=None,
    specifications=None,
    reporting_period_days=None,
    as_of=None,
):
    """Compute diagnostic landed-cost quote spread across >=2 distinct eligible suppliers."""

    period_days = (
        validate_period_days(reporting_period_days, label="reporting_period_days")
        if reporting_period_days is not None
        else None
    )
    as_of_utc = (
        _parse_utc_timestamp(as_of)
        if as_of is not None
        else _parse_utc_timestamp(datetime.now(timezone.utc))
    )
    if as_of_utc is None:
        raise ValueError("Invalid as_of timestamp.")
    report_start_utc = (
        as_of_utc - timedelta(days=period_days)
        if period_days is not None
        else None
    )

    filter_material_key = (
        normalize_material_key(material)
        if material and str(material).strip()
        else None
    )
    filter_specs = (
        extract_material_spec_tokens(material)
        | extract_material_spec_tokens(specifications)
        if (material and str(material).strip()) or (specifications and str(specifications).strip())
        else frozenset()
    )

    exclusions_by_reason = {}
    excluded_details = []

    def _exclude(qid, reason, detail):
        exclusions_by_reason[reason] = exclusions_by_reason.get(reason, 0) + 1
        excluded_details.append({
            "quotation_id": qid,
            "primary_reason": reason,
            "detail": detail,
        })

    buckets = defaultdict(list)
    eligible_quotes_count = 0

    for row in records or []:
        qid = int(row["quotation_pk"])
        if report_start_utc is not None:
            ts = _parse_utc_timestamp(row.get("quotation_created_at"))
            if ts is None or ts < report_start_utc or ts > as_of_utc:
                _exclude(qid, REASON_OUTSIDE_REPORTING_WINDOW, "Quotation outside reporting window.")
                continue

        pseudo_record = dict(row)
        pseudo_record["decision_id"] = 0
        ok, reason, payload_or_detail = calculate_quotation_landed_cost_decimal(pseudo_record)
        if not ok:
            _exclude(qid, reason, payload_or_detail)
            continue

        if filter_material_key is not None and payload_or_detail["normalized_material"] != filter_material_key:
            _exclude(qid, REASON_UNMATCHED_MATERIAL_OR_SPECS, "Material does not match filter.")
            continue

        if filter_specs and not filter_specs.issubset(payload_or_detail["spec_tokens"]):
            _exclude(qid, REASON_UNMATCHED_MATERIAL_OR_SPECS, "Specifications do not match filter.")
            continue

        eligible_quotes_count += 1
        bucket_key = (
            payload_or_detail["normalized_material"],
            tuple(payload_or_detail["spec_tokens_sorted"]),
            payload_or_detail["unit"],
            payload_or_detail["gst_basis"],
        )
        created_ts = _parse_utc_timestamp(row.get("quotation_created_at"))
        buckets[bucket_key].append({
            **payload_or_detail,
            "created_at": row.get("quotation_created_at"),
            "created_at_utc": created_ts,
        })

    qualifying_groups = []
    single_supplier_groups = []

    for (mat_key, spec_tuple, unit, gst_basis), items in sorted(buckets.items()):
        # Deduplicate within the eligible candidate pool: retain at most ONE quotation
        # per distinct supplier, selecting the latest eligible quotation by
        # (created_at_utc DESC, quotation_id DESC).
        latest_by_supplier = {}
        superseded_quotes = []
        items_newest_first = sorted(
            items,
            key=lambda x: (
                x["created_at_utc"] if x["created_at_utc"] is not None else datetime.min,
                int(x["quotation_id"]),
            ),
            reverse=True,
        )
        for item in items_newest_first:
            sup_id = item["supplier_id"]
            if sup_id not in latest_by_supplier:
                latest_by_supplier[sup_id] = item
            else:
                superseded_quotes.append({
                    "quotation_id": item["quotation_id"],
                    "supplier_id": sup_id,
                    "created_at": item.get("created_at"),
                    "superseded_by_quotation_id": latest_by_supplier[sup_id]["quotation_id"],
                    "reason": REASON_OLDER_SUPPLIER_QUOTE_SUPERSEDED,
                })

        selected_items = list(latest_by_supplier.values())
        if len(selected_items) < 2:
            single_supplier_groups.append({
                "normalized_material": mat_key,
                "spec_tokens": list(spec_tuple),
                "gst_basis_label": items[0]["gst_basis_label"],
                "distinct_supplier_count": len(selected_items),
                "quote_count": len(selected_items),
                "eligible_pool_quotes_count": len(items),
                "reason": REASON_SINGLE_SUPPLIER_ONLY,
            })
            continue

        ordered = sorted(
            selected_items,
            key=lambda x: (x["landed_rate_per_kg"], x["landed_total"], x["quotation_id"]),
        )
        lowest = ordered[0]
        highest = ordered[-1]
        spread_exact = highest["landed_rate_per_kg"] - lowest["landed_rate_per_kg"]
        distinct_rates = sorted({quantize_money_half_up(x["landed_rate_per_kg"]) for x in selected_items})

        qualifying_groups.append({
            "label": QUOTE_SPREAD_LABEL,
            "normalized_material": mat_key,
            "spec_tokens": list(spec_tuple),
            "unit": unit,
            "gst_basis_label": lowest["gst_basis_label"],
            "distinct_supplier_count": len(selected_items),
            "quote_count": len(selected_items),
            "eligible_pool_quotes_count": len(items),
            "superseded_supplier_quotes_count": len(superseded_quotes),
            "superseded_supplier_quotes": superseded_quotes,
            "selected_quotes": [
                {
                    "quotation_id": x["quotation_id"],
                    "supplier_id": x["supplier_id"],
                    "supplier_label": x["supplier_label"],
                    "created_at": x.get("created_at"),
                    "landed_rate_per_kg_display": quantize_money_half_up(x["landed_rate_per_kg"]),
                }
                for x in ordered
            ],
            "distinct_rate_levels_count": len(distinct_rates),
            "distinct_rates_display": distinct_rates,
            "min_landed_rate_per_kg": lowest["landed_rate_per_kg"],
            "min_landed_rate_per_kg_display": quantize_money_half_up(lowest["landed_rate_per_kg"]),
            "lowest_quotation_id": lowest["quotation_id"],
            "lowest_supplier_id": lowest["supplier_id"],
            "lowest_supplier_label": lowest["supplier_label"],
            "max_landed_rate_per_kg": highest["landed_rate_per_kg"],
            "max_landed_rate_per_kg_display": quantize_money_half_up(highest["landed_rate_per_kg"]),
            "highest_quotation_id": highest["quotation_id"],
            "highest_supplier_id": highest["supplier_id"],
            "highest_supplier_label": highest["supplier_label"],
            "spread_per_kg": spread_exact,
            "spread_per_kg_display": quantize_money_half_up(spread_exact),
        })

    has_qualifying = len(qualifying_groups) > 0
    return {
        "status": "OK" if has_qualifying else "NOT_ENOUGH_HISTORY",
        "user_summary": QUOTE_SPREAD_LABEL if has_qualifying else "Not enough history",
        "label": QUOTE_SPREAD_LABEL,
        "selection_policy": QUOTE_SPREAD_SELECTION_POLICY,
        "reporting_period_days": period_days,
        "total_quotations_examined": len(records or []),
        "eligible_quotations_count": eligible_quotes_count,
        "qualifying_groups_count": len(qualifying_groups),
        "single_supplier_groups_count": len(single_supplier_groups),
        "excluded_quotations_count": len(excluded_details),
        "exclusions_by_reason": exclusions_by_reason,
        "excluded_details": excluded_details,
        "single_supplier_groups": single_supplier_groups,
        "groups": qualifying_groups,
    }


def get_quote_spread_summary(
    *,
    material=None,
    specifications=None,
    reporting_period_days=None,
    as_of=None,
    db_path=None,
):
    """Read-only entrypoint computing diagnostic multi-supplier quote spread."""

    records = fetch_quote_spread_records(db_path=db_path)
    return evaluate_quote_spread_from_records(
        records,
        material=material,
        specifications=specifications,
        reporting_period_days=reporting_period_days,
        as_of=as_of,
    )
