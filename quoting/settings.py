"""Owner quote settings, landed material lookup, quote persistence, and override logging."""

from datetime import datetime, timezone
from decimal import Decimal

from approval_service import get_owner_telegram_id, is_owner_telegram_id
from cost_service import get_supplier_cost_comparison
from database import get_connection
from quotation_service import get_quotation_by_id
from quoting.calculator import (
    HUNDRED,
    calculate_customer_quote,
    format_inr,
    quantize_money,
    to_decimal,
)

STALE_RATE_DAYS = 30

DEFAULT_OWNER_SETTINGS = {
    "hourly_rate": Decimal("250.00"),
    "power_cost_per_hour": Decimal("60.00"),
    "default_waste_pct": Decimal("5.00"),
    "default_rework_pct": Decimal("2.00"),
    "target_margin_pct": Decimal("25.00"),
    "min_margin_pct": Decimal("15.00"),
}


class BelowCostOverrideError(ValueError):
    """Raised when attempting a standard override on a below-cost loss-making quote."""


def _now_utc_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_timestamp_utc(value):
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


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
    return configured_owner


def get_owner_settings(owner_telegram_id):
    """Return owner quote calculation settings as Decimal values."""

    owner_id = int(owner_telegram_id)
    connection = get_connection()
    try:
        row = connection.execute(
            """
            SELECT *
            FROM owner_quote_settings
            WHERE owner_telegram_id = ?
            """,
            (owner_id,),
        ).fetchone()
    finally:
        connection.close()

    if row is None:
        return {
            "owner_telegram_id": owner_id,
            **DEFAULT_OWNER_SETTINGS,
            "is_configured": False,
            "updated_at": None,
        }

    return {
        "owner_telegram_id": owner_id,
        "hourly_rate": quantize_money(Decimal(str(row["hourly_rate"]))),
        "power_cost_per_hour": quantize_money(Decimal(str(row["power_cost_per_hour"]))),
        "default_waste_pct": quantize_money(Decimal(str(row["default_waste_pct"]))),
        "default_rework_pct": quantize_money(Decimal(str(row["default_rework_pct"]))),
        "target_margin_pct": quantize_money(Decimal(str(row["target_margin_pct"]))),
        "min_margin_pct": quantize_money(Decimal(str(row["min_margin_pct"]))),
        "is_configured": True,
        "updated_at": row["updated_at"],
    }


def update_owner_settings(
    owner_telegram_id,
    *,
    hourly_rate=None,
    power_cost_per_hour=None,
    default_waste_pct=None,
    default_rework_pct=None,
    target_margin_pct=None,
    min_margin_pct=None,
):
    """Validate and persist owner rate/margin settings in SQLite using Decimal strings."""

    owner_id = _require_owner(owner_telegram_id)
    current = get_owner_settings(owner_id)

    new_hourly = (
        to_decimal(hourly_rate, "hourly_rate", allow_zero=True)
        if hourly_rate is not None
        else current["hourly_rate"]
    )
    new_power = (
        to_decimal(power_cost_per_hour, "power_cost_per_hour", allow_zero=True)
        if power_cost_per_hour is not None
        else current["power_cost_per_hour"]
    )
    new_waste = (
        to_decimal(default_waste_pct, "default_waste_pct", allow_zero=True)
        if default_waste_pct is not None
        else current["default_waste_pct"]
    )
    new_rework = (
        to_decimal(default_rework_pct, "default_rework_pct", allow_zero=True)
        if default_rework_pct is not None
        else current["default_rework_pct"]
    )
    new_target = (
        to_decimal(
            target_margin_pct,
            "target_margin_pct",
            allow_zero=True,
            max_exclusive=HUNDRED,
        )
        if target_margin_pct is not None
        else current["target_margin_pct"]
    )
    new_min = (
        to_decimal(
            min_margin_pct,
            "min_margin_pct",
            allow_zero=True,
            max_exclusive=HUNDRED,
        )
        if min_margin_pct is not None
        else current["min_margin_pct"]
    )

    if new_min > new_target:
        raise ValueError(
            "min_margin_pct cannot exceed target_margin_pct."
        )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO owner_quote_settings (
                    owner_telegram_id,
                    hourly_rate,
                    power_cost_per_hour,
                    default_waste_pct,
                    default_rework_pct,
                    target_margin_pct,
                    min_margin_pct,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_telegram_id) DO UPDATE SET
                    hourly_rate = excluded.hourly_rate,
                    power_cost_per_hour = excluded.power_cost_per_hour,
                    default_waste_pct = excluded.default_waste_pct,
                    default_rework_pct = excluded.default_rework_pct,
                    target_margin_pct = excluded.target_margin_pct,
                    min_margin_pct = excluded.min_margin_pct,
                    updated_at = excluded.updated_at
                """,
                (
                    owner_id,
                    str(quantize_money(new_hourly)),
                    str(quantize_money(new_power)),
                    str(quantize_money(new_waste)),
                    str(quantize_money(new_rework)),
                    str(quantize_money(new_target)),
                    str(quantize_money(new_min)),
                    now_str,
                ),
            )
    finally:
        connection.close()

    return get_owner_settings(owner_id)


def format_settings_message(settings, owner_telegram_id=None):
    """Render owner settings along with explicit margin-vs-markup guidance."""

    status_label = "Saved custom settings" if settings.get("is_configured") else "Factory defaults (not yet saved)"
    lines = [
        "OWNER QUOTE & MARGIN SETTINGS",
        f"Profile status: {status_label}",
        "",
        f"Hourly labour rate: Rs {format_inr(settings['hourly_rate'])}/hr",
        f"Power/machine cost: Rs {format_inr(settings['power_cost_per_hour'])}/hr",
        f"Default waste allowance: {settings['default_waste_pct']}%",
        f"Default rework allowance: {settings['default_rework_pct']}%",
        f"Target margin: {settings['target_margin_pct']}%",
        f"Minimum margin guardrail: {settings['min_margin_pct']}%",
        "",
        "MARGIN FORMULA (on selling price, NOT markup on cost):",
        "  margin % = (Price - Cost) / Price x 100",
        "  suggested price = Cost / (1 - target_margin / 100)",
        "  minimum safe price = Cost / (1 - min_margin / 100)",
        "  Example: Cost Rs 8,000 at 20% margin = Rs 10,000 selling price.",
        "",
        "To update margins or rates:",
        "  /setmargin <target_pct> <min_pct>",
        "  /setmargin target=25 min=15 hourly=300 power=75 waste=5 rework=2",
    ]
    return "\n".join(lines)


def lookup_latest_landed_material_rate(material, specifications=None, *, now=None):
    """Look up the latest verified landed Rs/kg rate from cost_service and quotation history.

    Never silently falls back to a default rate. Flags rates older than 30 days.
    """

    candidates = get_supplier_cost_comparison(material, specifications=specifications)
    if not candidates:
        return {
            "found": False,
            "material": material,
            "specifications": specifications,
            "rate_per_kg": None,
            "quotation_id": None,
            "supplier_id": None,
            "supplier_name": None,
            "rate_date": None,
            "age_days": None,
            "is_stale": False,
            "warning": (
                f"No verified landed rate found in supplier history for '{material}'. "
                "Please enter the material rate in Rs/kg."
            ),
            "source_summary": None,
        }

    enriched = []
    for item in candidates:
        q_row = get_quotation_by_id(item["quotation_id"])
        created_raw = q_row.get("created") if q_row else None
        created_dt = _parse_timestamp_utc(created_raw) or datetime.min.replace(tzinfo=timezone.utc)
        enriched.append((created_dt, int(item["quotation_id"]), item, q_row))

    enriched.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    created_dt, q_id, best_item, q_row = enriched[0]

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    raw_date = (q_row.get("created") if q_row else None) or "Unknown date"
    age_days = None
    is_stale = False
    warning = None
    if q_row and q_row.get("created") and _parse_timestamp_utc(q_row.get("created")) is not None:
        age_days = max(0, (ref_now - created_dt).days)
        if age_days > STALE_RATE_DAYS:
            is_stale = True
            warning = (
                f"WARNING: Latest landed rate is {age_days} days old (older than {STALE_RATE_DAYS} days). "
                "Please verify with supplier or enter a fresh Rs/kg rate."
            )

    rate_dec = quantize_money(Decimal(str(best_item["effective_cost_per_kg"])))
    supplier_display = best_item.get("company") or best_item.get("supplier") or "Registered Supplier"
    age_label = f"{age_days} days old" if age_days is not None else "date unknown"

    return {
        "found": True,
        "material": best_item["material"],
        "specifications": best_item.get("specifications"),
        "rate_per_kg": rate_dec,
        "quotation_id": q_id,
        "supplier_id": q_row.get("supplier_id") if q_row else None,
        "supplier_name": supplier_display,
        "rate_date": str(raw_date),
        "age_days": age_days,
        "is_stale": is_stale,
        "warning": warning,
        "source_summary": (
            f"Rs {format_inr(rate_dec)}/kg from {supplier_display} "
            f"(Quote #{q_id}, dated {raw_date}, {age_label})"
        ),
    }


def _row_to_customer_quote(row):
    if row is None:
        return None
    data = dict(row)
    decimal_keys = (
        "quantity_kg",
        "hours_estimate",
        "material_rate_per_kg",
        "hourly_rate",
        "power_cost_per_hour",
        "waste_pct",
        "rework_pct",
        "packing_cost",
        "transport_cost",
        "overhead_cost",
        "target_margin_pct",
        "min_margin_pct",
        "material_cost",
        "waste_cost",
        "labour_cost",
        "power_cost",
        "rework_cost",
        "total_cost",
        "suggested_price",
        "minimum_safe_price",
        "proposed_price",
        "actual_margin_pct",
        "shortfall",
        "loss_amount",
    )
    for key in decimal_keys:
        if data.get(key) is not None:
            data[key] = Decimal(str(data[key]))
    data["rate_is_stale"] = bool(data.get("rate_is_stale"))
    return data


def create_customer_quote(
    owner_telegram_id,
    *,
    material,
    quantity_kg,
    hours_estimate,
    material_rate_per_kg,
    specifications=None,
    deadline=None,
    customer_label=None,
    rate_source=None,
    rate_supplier=None,
    rate_date=None,
    rate_is_stale=False,
    packing_cost=Decimal("0"),
    transport_cost=Decimal("0"),
    overhead_cost=Decimal("0"),
    proposed_price=None,
    settings_override=None,
):
    """Calculate and store a customer quote with Decimal precision."""

    owner_id = _require_owner(owner_telegram_id)
    if not material or not str(material).strip():
        raise ValueError("material is required.")

    settings = settings_override or get_owner_settings(owner_id)
    calc = calculate_customer_quote(
        quantity_kg=quantity_kg,
        material_rate_per_kg=material_rate_per_kg,
        hours_estimate=hours_estimate,
        hourly_rate=settings["hourly_rate"],
        power_cost_per_hour=settings["power_cost_per_hour"],
        waste_pct=settings["default_waste_pct"],
        rework_pct=settings["default_rework_pct"],
        packing_cost=packing_cost,
        transport_cost=transport_cost,
        overhead_cost=overhead_cost,
        target_margin_pct=settings["target_margin_pct"],
        min_margin_pct=settings["min_margin_pct"],
        proposed_price=proposed_price,
    )

    status = "DRAFT"
    if proposed_price is not None:
        status = (
            "READY_FOR_APPROVAL"
            if calc["allowed"]
            else calc["guardrail_status"]
        )

    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO customer_quotes (
                    owner_telegram_id,
                    customer_label,
                    material,
                    specifications,
                    quantity_kg,
                    hours_estimate,
                    deadline,
                    material_rate_per_kg,
                    rate_source,
                    rate_supplier,
                    rate_date,
                    rate_is_stale,
                    hourly_rate,
                    power_cost_per_hour,
                    waste_pct,
                    rework_pct,
                    packing_cost,
                    transport_cost,
                    overhead_cost,
                    target_margin_pct,
                    min_margin_pct,
                    material_cost,
                    waste_cost,
                    labour_cost,
                    power_cost,
                    rework_cost,
                    total_cost,
                    suggested_price,
                    minimum_safe_price,
                    proposed_price,
                    actual_margin_pct,
                    shortfall,
                    loss_amount,
                    guardrail_status,
                    status,
                    created_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    owner_id,
                    customer_label,
                    str(material).strip(),
                    str(specifications).strip() if specifications else None,
                    str(calc["quantity_kg"]),
                    str(calc["hours_estimate"]),
                    str(deadline).strip() if deadline else None,
                    str(calc["material_rate_per_kg"]),
                    rate_source,
                    rate_supplier,
                    rate_date,
                    1 if rate_is_stale else 0,
                    str(quantize_money(settings["hourly_rate"])),
                    str(quantize_money(settings["power_cost_per_hour"])),
                    str(quantize_money(settings["default_waste_pct"])),
                    str(quantize_money(settings["default_rework_pct"])),
                    str(calc["packing_cost"]),
                    str(calc["transport_cost"]),
                    str(calc["overhead_cost"]),
                    str(calc["target_margin_pct"]),
                    str(calc["min_margin_pct"]),
                    str(calc["base_material_cost"]),
                    str(calc["waste_cost"]),
                    str(calc["labour_cost"]),
                    str(calc["power_cost"]),
                    str(calc["rework_cost"]),
                    str(calc["total_cost"]),
                    str(calc["suggested_price"]),
                    str(calc["minimum_safe_price"]),
                    str(calc["proposed_price"]) if calc["proposed_price"] is not None else None,
                    str(calc["actual_margin_pct"]) if calc["actual_margin_pct"] is not None else None,
                    str(calc["shortfall"]) if proposed_price is not None else None,
                    str(calc["loss_amount"]) if proposed_price is not None else None,
                    calc["guardrail_status"],
                    status,
                    _now_utc_iso(),
                ),
            )
            quote_id = cursor.lastrowid
    finally:
        connection.close()

    stored = get_customer_quote(quote_id)
    stored["calculation"] = calc
    return stored


def get_customer_quote(quote_id):
    """Retrieve a customer quote by ID."""

    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT * FROM customer_quotes WHERE id = ?",
            (int(quote_id),),
        ).fetchone()
    finally:
        connection.close()
    return _row_to_customer_quote(row)


def evaluate_quote_proposed_price(quote_id, owner_telegram_id, proposed_price):
    """Evaluate a proposed price against an existing stored quote and persist guardrail result."""

    owner_id = _require_owner(owner_telegram_id)
    quote = get_customer_quote(quote_id)
    if quote is None:
        raise ValueError(f"Quote #{quote_id} not found.")
    if int(quote["owner_telegram_id"]) != int(owner_id):
        raise PermissionError("You do not own this quote.")

    calc = calculate_customer_quote(
        quantity_kg=quote["quantity_kg"],
        material_rate_per_kg=quote["material_rate_per_kg"],
        hours_estimate=quote["hours_estimate"],
        hourly_rate=quote["hourly_rate"],
        power_cost_per_hour=quote["power_cost_per_hour"],
        waste_pct=quote["waste_pct"],
        rework_pct=quote["rework_pct"],
        packing_cost=quote["packing_cost"],
        transport_cost=quote["transport_cost"],
        overhead_cost=quote["overhead_cost"],
        target_margin_pct=quote["target_margin_pct"],
        min_margin_pct=quote["min_margin_pct"],
        proposed_price=proposed_price,
    )

    new_status = "READY_FOR_APPROVAL" if calc["allowed"] else calc["guardrail_status"]

    connection = get_connection()
    try:
        with connection:
            connection.execute(
                """
                UPDATE customer_quotes
                SET proposed_price = ?,
                    actual_margin_pct = ?,
                    shortfall = ?,
                    loss_amount = ?,
                    guardrail_status = ?,
                    status = ?
                WHERE id = ?
                """,
                (
                    str(calc["proposed_price"]),
                    str(calc["actual_margin_pct"]) if calc["actual_margin_pct"] is not None else None,
                    str(calc["shortfall"]),
                    str(calc["loss_amount"]),
                    calc["guardrail_status"],
                    new_status,
                    int(quote_id),
                ),
            )
    finally:
        connection.close()

    updated = get_customer_quote(quote_id)
    updated["calculation"] = calc
    return updated


def approve_customer_quote(quote_id, owner_telegram_id):
    """Owner approves a non-blocked quote for customer sharing (never auto-sends)."""

    owner_id = _require_owner(owner_telegram_id)
    quote = get_customer_quote(quote_id)
    if quote is None:
        raise ValueError(f"Quote #{quote_id} not found.")
    if int(quote["owner_telegram_id"]) != int(owner_id):
        raise PermissionError("You do not own this quote.")
    if quote["proposed_price"] is None:
        raise ValueError("Quote has no proposed price yet.")
    if quote["guardrail_status"] in ("BLOCKED_BELOW_COST", "BLOCKED_BELOW_MIN_MARGIN"):
        raise ValueError(
            f"Quote #{quote_id} is blocked ({quote['guardrail_status']}). "
            "Raise the price or use /override explicitly."
        )

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            connection.execute(
                """
                UPDATE customer_quotes
                SET status = 'APPROVED', decided_at = ?
                WHERE id = ?
                """,
                (now_str, int(quote_id)),
            )
    finally:
        connection.close()
    return get_customer_quote(quote_id)


def reject_customer_quote(quote_id, owner_telegram_id):
    """Owner rejects a draft/evaluated customer quote."""

    owner_id = _require_owner(owner_telegram_id)
    quote = get_customer_quote(quote_id)
    if quote is None:
        raise ValueError(f"Quote #{quote_id} not found.")
    if int(quote["owner_telegram_id"]) != int(owner_id):
        raise PermissionError("You do not own this quote.")

    now_str = _now_utc_iso()
    connection = get_connection()
    try:
        with connection:
            connection.execute(
                """
                UPDATE customer_quotes
                SET status = 'REJECTED', decided_at = ?
                WHERE id = ?
                """,
                (now_str, int(quote_id)),
            )
    finally:
        connection.close()
    return get_customer_quote(quote_id)


def override_customer_quote(
    quote_id,
    owner_telegram_id,
    reason,
    *,
    confirm_loss=False,
):
    """Owner explicitly overrides a blocked quote and logs full audit details.

    - Below minimum margin (cost <= price < min_safe_price):
      requires owner auth + quote_id + typed reason.
    - Below cost (price < cost):
      rejects standard override and requires confirm_loss=True (explicit CONFIRM LOSS).
    """

    owner_id = _require_owner(owner_telegram_id)
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError(
            "An explicit typed reason is required. Use: /override <quote_id> <reason>"
        )

    quote = get_customer_quote(quote_id)
    if quote is None:
        raise ValueError(f"Quote #{quote_id} not found.")
    if int(quote["owner_telegram_id"]) != int(owner_id):
        raise PermissionError("You do not own this quote.")
    if quote["proposed_price"] is None:
        raise ValueError(f"Quote #{quote_id} has no proposed price to override.")
    if quote["guardrail_status"] not in ("BLOCKED_BELOW_MIN_MARGIN", "BLOCKED_BELOW_COST"):
        raise ValueError(
            f"Quote #{quote_id} is not currently blocked (status: {quote['guardrail_status']})."
        )

    if quote["guardrail_status"] == "BLOCKED_BELOW_COST" and not confirm_loss:
        loss_rs = format_inr(quote["loss_amount"])
        raise BelowCostOverrideError(
            f"LOSS WARNING: Quote #{quote_id} is BELOW COST — at Rs {format_inr(quote['proposed_price'])} "
            f"you lose Rs {loss_rs}. Standard override is blocked. "
            f"To confirm selling at a loss, send: /override {quote_id} CONFIRM LOSS <reason>"
        )

    override_type = (
        "BELOW_COST_CONFIRMED"
        if quote["guardrail_status"] == "BLOCKED_BELOW_COST"
        else "BELOW_MIN_MARGIN"
    )
    now_str = _now_utc_iso()

    connection = get_connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO quote_margin_overrides (
                    quote_id,
                    owner_telegram_id,
                    price,
                    margin_pct,
                    shortfall,
                    loss_amount,
                    override_type,
                    reason,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(quote_id),
                    int(owner_id),
                    str(quote["proposed_price"]),
                    str(quote["actual_margin_pct"]) if quote["actual_margin_pct"] is not None else None,
                    str(quote["shortfall"] if quote["shortfall"] is not None else Decimal("0.00")),
                    str(quote["loss_amount"] if quote["loss_amount"] is not None else Decimal("0.00")),
                    override_type,
                    clean_reason,
                    now_str,
                ),
            )
            override_id = cursor.lastrowid
            connection.execute(
                """
                UPDATE customer_quotes
                SET status = 'OVERRIDDEN_APPROVED', decided_at = ?
                WHERE id = ?
                """,
                (now_str, int(quote_id)),
            )
    finally:
        connection.close()

    return {
        "quote": get_customer_quote(quote_id),
        "override": {
            "id": override_id,
            "quote_id": int(quote_id),
            "owner_telegram_id": int(owner_id),
            "price": quote["proposed_price"],
            "margin_pct": quote["actual_margin_pct"],
            "shortfall": quote["shortfall"],
            "loss_amount": quote["loss_amount"],
            "override_type": override_type,
            "reason": clean_reason,
            "created_at": now_str,
        },
    }


def get_quote_overrides(quote_id=None):
    """Return logged margin overrides, newest first."""

    connection = get_connection()
    try:
        if quote_id is not None:
            rows = connection.execute(
                "SELECT * FROM quote_margin_overrides WHERE quote_id = ? ORDER BY id DESC",
                (int(quote_id),),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM quote_margin_overrides ORDER BY id DESC"
            ).fetchall()
    finally:
        connection.close()
    return [dict(r) for r in rows]
