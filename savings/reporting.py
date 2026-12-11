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
    DEFAULT_BASELINE_LOOKBACK_DAYS,
    DEFAULT_REPORTING_PERIOD_DAYS,
    LABEL_FIRST_RECORDED_BASELINE,
    LABEL_FIRST_RECORDED_UNPAIRED,
    REASON_UNMATCHED_MATERIAL_OR_SPECS,
    ZERO,
    _parse_utc_timestamp,
    _to_finite_decimal,
    calculate_procurement_savings,
    calculate_quotation_landed_cost_decimal,
    quantize_money_half_up,
    serialize_decimal_safe,
    validate_period_days,
)
from savings.reader import (
    fetch_quote_protection_records,
    fetch_quote_spread_records,
)

QUOTE_PROTECTION_LIMITATION = "Blocked quotes later repriced in place are not recorded."
REJECTED_QUOTE_LABEL = "Rejected by owner (reason not recorded)"
QUOTE_PROTECTION_REJECTED_POLICY = (
    "Quotes with status='REJECTED' are reported separately under rejected_quotes "
    "rather than unoverridden blocked categories because customer_quotes does not record rejection reasons."
)
QUOTE_SPREAD_LABEL = "Quote spread only, not savings."
GST_MATERIAL_ONLY_NOTE = "GST on material only, as in existing cost comparison."
TELEGRAM_MAX_MESSAGE_CHARS = 4096
TELEGRAM_MAX_LIST_ITEMS = 5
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
                "label": REJECTED_QUOTE_LABEL,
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


def _inline_text(value, *, max_len=60, default="Unknown"):
    text = " ".join(str(value or "").split())
    if not text:
        return default
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "..."


def _append_capped_lines(target_lines, item_lines, *, max_items=TELEGRAM_MAX_LIST_ITEMS):
    if not item_lines:
        return
    cap = max(0, int(max_items))
    shown = item_lines[:cap]
    target_lines.extend(shown)
    remaining = len(item_lines) - len(shown)
    if remaining > 0:
        target_lines.append(f"  ... and {remaining} more")


def _fit_telegram_message_limit(text, *, max_chars=TELEGRAM_MAX_MESSAGE_CHARS):
    """Ensure the formatted Telegram message always stays strictly below 4096 characters."""

    if len(text) < max_chars:
        return text
    # Drop detail bullet lines first (those indented by 2 spaces) so required summaries and disclaimers stay intact.
    lines = text.splitlines()
    compact_lines = [
        line
        for line in lines
        if not line.startswith("  - ") and not line.startswith("  ... and ")
    ]
    compact = "\n".join(compact_lines)
    if len(compact) < max_chars:
        return compact
    cutoff = max_chars - 24
    return compact[:cutoff].rstrip() + "\n... (truncated)"


def _format_exclusion_reason_lines(exclusions_by_reason):
    if not isinstance(exclusions_by_reason, dict):
        return []
    return [
        f"  - {reason}: {exclusions_by_reason[reason]}"
        for reason in sorted(exclusions_by_reason.keys())
    ]


def format_savings_telegram_report(
    procurement_summary,
    protection_summary,
    spread_summary,
    *,
    reporting_period_days=DEFAULT_REPORTING_PERIOD_DAYS,
    baseline_lookback_days=DEFAULT_BASELINE_LOOKBACK_DAYS,
    max_items=TELEGRAM_MAX_LIST_ITEMS,
):
    """Format read-only savings, quote protection, and quote spread summaries for Telegram."""

    period_days = validate_period_days(reporting_period_days, label="reporting_period_days")
    lookback_days = validate_period_days(baseline_lookback_days, label="baseline_lookback_days")

    proc = serialize_decimal_safe(procurement_summary or {})
    prot = serialize_decimal_safe(protection_summary or {})
    spr = serialize_decimal_safe(spread_summary or {})

    as_of_utc = proc.get("as_of_utc") or prot.get("as_of_utc") or spr.get("as_of_utc")

    def _render_with_cap(cap):
        header_lines = [
            "FACTORYMATE SAVINGS & PROTECTION REPORT",
            f"Window: Last {period_days} days (Baseline look-back: {lookback_days} days)",
        ]
        if as_of_utc:
            header_lines.append(f"As of (UTC): {as_of_utc}")

        lines = header_lines + [
            "",
            "1. PROCUREMENT SAVINGS (OWNER APPROVAL ONLY)",
            "Note: Based on owner approval only, not confirmed purchase, invoice, or delivery.",
            f"Note: {GST_MATERIAL_ONLY_NOTE}",
        ]

        if proc.get("status") != "OK":
            lines.append("Status: Not enough history")
            lines.append(
                f"Approved decisions examined: {proc.get('actual_approved_decisions_examined', 0)} | "
                f"Eligible pairs: 0 | "
                f"Informational: {proc.get('informational_decisions_count', 0)} | "
                f"Excluded: {proc.get('excluded_records_count', 0)}"
            )
        else:
            lines.append(f"Saving at approval (net): Rs {proc.get('net_saving_display', '0.00')}")
            lines.append(f"Gross savings at approval: Rs {proc.get('gross_savings_display', '0.00')}")
            lines.append(f"Price increases at approval: Rs {proc.get('price_increases_display', '0.00')}")
            lines.append(
                f"Eligible pairs: {proc.get('eligible_pairs_count', 0)} | "
                f"Baseline-only: {proc.get('baseline_only_decisions_count', 0)} | "
                f"Informational: {proc.get('informational_decisions_count', 0)} | "
                f"Excluded: {proc.get('excluded_records_count', 0)}"
            )
            pair_lines = []
            for pair in proc.get("pairs", []):
                actual = pair.get("actual") or {}
                deriv = pair.get("derivation") or {}
                mat = _inline_text(actual.get("material"), max_len=32)
                sup = _inline_text(actual.get("supplier_label"), max_len=24, default="Supplier")
                base_rate = deriv.get("baseline_landed_rate_per_kg_display", "0.00")
                actual_rate = deriv.get("actual_landed_rate_per_kg_display", "0.00")
                qty = deriv.get("actual_quantity_kg_display", "0.00")
                saving_amt = deriv.get("saving_at_approval_display", "0.00")
                pair_lines.append(
                    f"  - {mat} ({sup}): ({base_rate} - {actual_rate}) x {qty} = "
                    f"Rs {saving_amt} [{deriv.get('direction', 'UNCHANGED')}]"
                )
            _append_capped_lines(lines, pair_lines, max_items=cap)

        baseline_only_items = proc.get("baseline_only_decisions") or []
        if baseline_only_items:
            lines.append("Baseline-only decisions:")
            _append_capped_lines(
                lines,
                [
                    f"  - Decision #{item.get('decision_id')} "
                    f"({_inline_text(item.get('material'), max_len=28)}): "
                    f"{item.get('classification_label') or LABEL_FIRST_RECORDED_BASELINE} "
                    f"(Rs {item.get('landed_rate_per_kg_display', '0.00')}/kg)"
                    for item in baseline_only_items
                ],
                max_items=cap,
            )

        informational_items = proc.get("informational_decisions") or []
        if informational_items:
            lines.append("Informational first purchases:")
            _append_capped_lines(
                lines,
                [
                    f"  - Decision #{item.get('decision_id')} "
                    f"({_inline_text(item.get('material'), max_len=28)}): "
                    f"{item.get('classification_label') or LABEL_FIRST_RECORDED_UNPAIRED}"
                    for item in informational_items
                ],
                max_items=cap,
            )

        proc_excl_lines = _format_exclusion_reason_lines(proc.get("exclusions_by_reason"))
        if proc_excl_lines:
            lines.append("Procurement exclusion reasons:")
            _append_capped_lines(lines, proc_excl_lines, max_items=cap)

        lines.extend([
            "",
            "2. CUSTOMER QUOTE PROTECTION",
        ])

        cats = prot.get("categories") or {}
        min_cat = cats.get("blocked_below_min_margin_not_overridden") or {}
        cost_cat = cats.get("blocked_below_cost_not_overridden") or {}
        ovr_cat = cats.get("overridden_quotes") or {}
        clean_cat = cats.get("clean_approved_quotes") or {}
        rej_cat = cats.get("rejected_quotes") or {}

        lines.append(
            f"- Blocked below minimum margin (not overridden): {min_cat.get('count', 0)} | "
            f"Flagged shortfall: Rs {min_cat.get('flagged_shortfall_display', '0.00')}"
        )
        _append_capped_lines(
            lines,
            [
                f"  - Quote #{item.get('quote_id')} ({_inline_text(item.get('material'), max_len=32)}): "
                f"flagged shortfall Rs {item.get('flagged_shortfall_display', '0.00')}"
                for item in (min_cat.get("items") or [])
            ],
            max_items=cap,
        )

        lines.append(
            f"- Blocked below cost (not overridden): {cost_cat.get('count', 0)} | "
            f"Flagged loss: Rs {cost_cat.get('flagged_loss_display', '0.00')} | "
            f"Flagged shortfall: Rs {cost_cat.get('flagged_shortfall_display', '0.00')}"
        )
        _append_capped_lines(
            lines,
            [
                f"  - Quote #{item.get('quote_id')} ({_inline_text(item.get('material'), max_len=32)}): "
                f"flagged loss Rs {item.get('flagged_loss_display', '0.00')}, "
                f"flagged shortfall Rs {item.get('flagged_shortfall_display', '0.00')}"
                for item in (cost_cat.get("items") or [])
            ],
            max_items=cap,
        )

        lines.append(
            f"- Overridden quotes (not counted as flagged/protected): {ovr_cat.get('count', 0)} "
            f"(below-min: {ovr_cat.get('below_min_margin_count', 0)}, "
            f"below-cost: {ovr_cat.get('below_cost_count', 0)}) | "
            f"Override shortfall: Rs {ovr_cat.get('shortfall_total_display', '0.00')}, "
            f"loss: Rs {ovr_cat.get('loss_total_display', '0.00')}"
        )
        _append_capped_lines(
            lines,
            [
                f"  - Quote #{item.get('quote_id')} ({_inline_text(item.get('material'), max_len=32)}): "
                f"overridden (shortfall Rs {item.get('shortfall_display', '0.00')}, "
                f"loss Rs {item.get('loss_amount_display', '0.00')})"
                for item in (ovr_cat.get("items") or [])
            ],
            max_items=cap,
        )

        lines.append(
            f"- Clean approved quotes (internal approval only): {clean_cat.get('count', 0)}"
        )
        _append_capped_lines(
            lines,
            [
                f"  - Quote #{item.get('quote_id')} ({_inline_text(item.get('material'), max_len=32)}): "
                f"proposed Rs {item.get('proposed_price_display', '0.00')}"
                for item in (clean_cat.get("items") or [])
            ],
            max_items=cap,
        )

        rej_label = rej_cat.get("label") or REJECTED_QUOTE_LABEL
        lines.append(
            f"- {rej_label}: {rej_cat.get('count', 0)} "
            f"(blocked-guardrail: {rej_cat.get('with_blocked_guardrail_count', 0)}, "
            f"other: {rej_cat.get('without_blocked_guardrail_count', 0)})"
        )
        _append_capped_lines(
            lines,
            [
                f"  - Quote #{item.get('quote_id')} ({_inline_text(item.get('material'), max_len=32)}): "
                f"{REJECTED_QUOTE_LABEL}"
                for item in (rej_cat.get("items") or [])
            ],
            max_items=cap,
        )

        lines.append(f"Limitation: {prot.get('limitation') or QUOTE_PROTECTION_LIMITATION}")

        lines.extend([
            "",
            "3. SUPPLIER QUOTE SPREAD",
        ])
        if spr.get("status") != "OK":
            lines.append("Status: Not enough history")
            lines.append(f"Note: {spr.get('label') or QUOTE_SPREAD_LABEL}")
            lines.append(
                f"Excluded quotations: {spr.get('excluded_quotations_count', 0)} | "
                f"Single-supplier groups: {spr.get('single_supplier_groups_count', 0)}"
            )
        else:
            lines.append(f"Note: {spr.get('label') or QUOTE_SPREAD_LABEL}")
            lines.append(
                f"Qualifying groups: {spr.get('qualifying_groups_count', 0)} | "
                f"Excluded quotations: {spr.get('excluded_quotations_count', 0)}"
            )
            group_lines = []
            for group in spr.get("groups", []):
                mat = _inline_text(group.get("normalized_material"), max_len=32)
                specs = _inline_text(", ".join(group.get("spec_tokens") or []), max_len=24, default="-")
                group_lines.append(
                    f"  - {mat} [{specs}] ({group.get('gst_basis_label')}): "
                    f"Rs {group.get('min_landed_rate_per_kg_display', '0.00')}/kg to "
                    f"Rs {group.get('max_landed_rate_per_kg_display', '0.00')}/kg "
                    f"(spread Rs {group.get('spread_per_kg_display', '0.00')}/kg, "
                    f"{group.get('distinct_supplier_count', 0)} suppliers)"
                )
            _append_capped_lines(lines, group_lines, max_items=cap)

        spread_excl_lines = _format_exclusion_reason_lines(spr.get("exclusions_by_reason"))
        if spread_excl_lines:
            lines.append("Spread exclusion reasons:")
            _append_capped_lines(lines, spread_excl_lines, max_items=cap)

        return "\n".join(lines).strip()

    caps = [max_items]
    for fallback_cap in (5, 3, 2, 1, 0):
        if fallback_cap < max_items and fallback_cap not in caps:
            caps.append(fallback_cap)

    rendered = ""
    for cap in caps:
        rendered = _render_with_cap(cap)
        if len(rendered) < TELEGRAM_MAX_MESSAGE_CHARS:
            return rendered

    return _fit_telegram_message_limit(rendered)


def get_savings_report_data(
    *,
    reporting_period_days=DEFAULT_REPORTING_PERIOD_DAYS,
    baseline_lookback_days=DEFAULT_BASELINE_LOOKBACK_DAYS,
    as_of=None,
    db_path=None,
):
    """Read-only entrypoint returning the three Decimal savings, protection, and spread summaries."""

    period_days = validate_period_days(reporting_period_days, label="reporting_period_days")
    lookback_days = validate_period_days(baseline_lookback_days, label="baseline_lookback_days")
    ref_as_of = as_of if as_of is not None else datetime.now(timezone.utc)

    proc = calculate_procurement_savings(
        reporting_period_days=period_days,
        baseline_lookback_days=lookback_days,
        as_of=ref_as_of,
        db_path=db_path,
    )
    prot = get_quote_protection_summary(
        reporting_period_days=period_days,
        as_of=ref_as_of,
        db_path=db_path,
    )
    spr = get_quote_spread_summary(
        reporting_period_days=period_days,
        as_of=ref_as_of,
        db_path=db_path,
    )
    return {
        "reporting_period_days": period_days,
        "baseline_lookback_days": lookback_days,
        "as_of_utc": proc.get("as_of_utc"),
        "procurement_savings": proc,
        "quote_protection": prot,
        "quote_spread": spr,
    }


def generate_telegram_savings_report(
    *,
    reporting_period_days=DEFAULT_REPORTING_PERIOD_DAYS,
    baseline_lookback_days=DEFAULT_BASELINE_LOOKBACK_DAYS,
    as_of=None,
    db_path=None,
):
    """Read-only entrypoint producing the formatted Telegram savings report text."""

    data = get_savings_report_data(
        reporting_period_days=reporting_period_days,
        baseline_lookback_days=baseline_lookback_days,
        as_of=as_of,
        db_path=db_path,
    )
    return format_savings_telegram_report(
        data["procurement_savings"],
        data["quote_protection"],
        data["quote_spread"],
        reporting_period_days=data["reporting_period_days"],
        baseline_lookback_days=data["baseline_lookback_days"],
    )
