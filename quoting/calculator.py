"""Deterministic customer quote calculator with margin guardrail.

ALL money and percentage math uses Python's ``decimal.Decimal`` (never ``float``).
Intermediate calculations keep full ``Decimal`` precision; rounding happens
only at the final output/display step using ``ROUND_HALF_UP`` to 2 decimals.

Margin Definition (Margin on Selling Price, NOT markup on cost):
    margin % = (price - cost) / price * 100
    suggested_price = cost / (1 - target_margin / 100)
    minimum_safe_price = cost / (1 - min_margin / 100)

Example (hand-checkable):
    Total cost = Rs 8,000.00 at 20% target margin:
    suggested_price = 8000 / (1 - 0.20) = 8000 / 0.80 = Rs 10,000.00
    margin % = (10000 - 8000) / 10000 * 100 = 20.00%
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MONEY_QUANT = Decimal("0.01")
HUNDRED = Decimal("100")
ZERO = Decimal("0.00")


def to_decimal(
    value,
    field_name,
    *,
    allow_zero=True,
    allow_none=False,
    max_exclusive=None,
):
    """Convert an int, str, or Decimal strictly to Decimal without float math.

    Note: ``float`` inputs raise ``TypeError`` unless passed cleanly as string/int/Decimal
    Wait: SQLite or programmatic callers should pass ``str``, ``int``, or ``Decimal``.
    If a raw ``float`` is passed directly, reject it cleanly to enforce no-float money math.
    """

    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} is required.")

    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a valid number.")

    if isinstance(value, float):
        raise TypeError(
            f"{field_name} was passed as float; pass Decimal, int, or numeric string."
        )

    try:
        raw_str = str(value).strip().replace(",", "")
        if not raw_str:
            raise ValueError(f"{field_name} is required.")
        dec = Decimal(raw_str)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid number.") from exc

    if not dec.is_finite():
        raise ValueError(f"{field_name} must be a finite number.")

    if allow_zero:
        if dec < Decimal("0"):
            raise ValueError(f"{field_name} cannot be negative.")
    else:
        if dec <= Decimal("0"):
            raise ValueError(f"{field_name} must be greater than zero.")

    if max_exclusive is not None and dec >= max_exclusive:
        raise ValueError(f"{field_name} must be less than {max_exclusive}.")

    return dec


def quantize_money(value):
    """Round a Decimal to 2 decimal places using ROUND_HALF_UP."""

    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def derive_quantity_kg_from_pieces(quantity_pieces, unit_weight_kg):
    """Derive total weight in kg deterministically using Decimal: pieces x unit_weight_kg.

    Rejects zero, negative, non-numeric values, and raw floats.
    """

    pieces_dec = to_decimal(quantity_pieces, "quantity_pieces", allow_zero=False)
    unit_weight_dec = to_decimal(unit_weight_kg, "unit_weight_kg", allow_zero=False)
    return pieces_dec * unit_weight_dec


def resolve_quantity_kg(fields, *, tolerance_pct=Decimal("1")):
    """Resolve total quantity_kg and detect piece-weight discrepancies (> 1%).

    Rules:
    1. When quantity_kg, quantity_pieces, and unit_weight_kg are all present:
       derived_quantity_kg = quantity_pieces * unit_weight_kg
       difference_percentage = abs(derived - explicit) / explicit * 100
       - If difference_percentage > 1%: block silent choice and flag discrepancy.
       - If difference_percentage <= 1%: preserve explicit quantity_kg.
    2. Else if quantity_kg is explicitly supplied, preserve it.
    3. Else if both quantity_pieces and unit_weight_kg are present, derive pieces x unit_weight_kg.
    4. Else if quantity_pieces is present without unit_weight_kg, signal that owner input is needed.
    5. Otherwise quantity_kg remains None.
    """

    explicit_kg = fields.get("quantity_kg")
    pieces = fields.get("quantity_pieces")
    unit_wt = fields.get("unit_weight_kg")

    if explicit_kg is not None and pieces is not None and unit_wt is not None:
        kg_dec = to_decimal(explicit_kg, "quantity_kg", allow_zero=False)
        derived_kg = derive_quantity_kg_from_pieces(pieces, unit_wt)
        diff_pct_exact = (abs(derived_kg - kg_dec) / kg_dec) * HUNDRED
        diff_pct_display = quantize_money(diff_pct_exact)
        if diff_pct_exact > tolerance_pct:
            return {
                "quantity_kg": None,
                "derived": False,
                "needs_unit_weight": False,
                "has_discrepancy": True,
                "explicit_quantity_kg": kg_dec,
                "derived_quantity_kg": derived_kg,
                "difference_pct": diff_pct_display,
                "difference_pct_exact": diff_pct_exact,
            }
        return {
            "quantity_kg": kg_dec,
            "derived": False,
            "needs_unit_weight": False,
            "has_discrepancy": False,
            "explicit_quantity_kg": kg_dec,
            "derived_quantity_kg": derived_kg,
            "difference_pct": diff_pct_display,
            "difference_pct_exact": diff_pct_exact,
        }

    if explicit_kg is not None:
        kg_dec = to_decimal(explicit_kg, "quantity_kg", allow_zero=False)
        if pieces is not None:
            to_decimal(pieces, "quantity_pieces", allow_zero=False)
        if unit_wt is not None:
            to_decimal(unit_wt, "unit_weight_kg", allow_zero=False)
        return {
            "quantity_kg": kg_dec,
            "derived": False,
            "needs_unit_weight": False,
            "has_discrepancy": False,
            "explicit_quantity_kg": kg_dec,
            "derived_quantity_kg": None,
            "difference_pct": None,
            "difference_pct_exact": None,
        }

    if pieces is not None and unit_wt is not None:
        derived_kg = derive_quantity_kg_from_pieces(pieces, unit_wt)
        return {
            "quantity_kg": derived_kg,
            "derived": True,
            "needs_unit_weight": False,
            "has_discrepancy": False,
            "explicit_quantity_kg": None,
            "derived_quantity_kg": derived_kg,
            "difference_pct": None,
            "difference_pct_exact": None,
        }

    if pieces is not None:
        to_decimal(pieces, "quantity_pieces", allow_zero=False)
        return {
            "quantity_kg": None,
            "derived": False,
            "needs_unit_weight": True,
            "has_discrepancy": False,
            "explicit_quantity_kg": None,
            "derived_quantity_kg": None,
            "difference_pct": None,
            "difference_pct_exact": None,
        }

    return {
        "quantity_kg": None,
        "derived": False,
        "needs_unit_weight": False,
        "has_discrepancy": False,
        "explicit_quantity_kg": None,
        "derived_quantity_kg": None,
        "difference_pct": None,
        "difference_pct_exact": None,
    }


def format_inr(value):
    """Format a Decimal money amount cleanly with 2 decimal places and commas."""

    if value is None:
        return "N/A"
    rounded = quantize_money(value)
    return f"{rounded:,.2f}"


def evaluate_proposed_price(
    total_cost_exact,
    proposed_price,
    *,
    min_margin_pct,
    target_margin_pct=None,
):
    """Evaluate a proposed selling price against cost and minimum margin guardrails.

    Exact unrounded Decimals are compared for guardrails so 0.1+0.2 drift cannot occur:
    - If proposed_price < total_cost: hard BLOCKED_BELOW_COST ("you lose Rs X")
    - Else if actual_margin_pct < min_margin_pct: BLOCKED_BELOW_MIN_MARGIN
    - Else (including exactly at min_margin_pct): ALLOWED
    """

    cost_dec = to_decimal(total_cost_exact, "total_cost", allow_zero=True)
    price_dec = to_decimal(proposed_price, "proposed_price", allow_zero=True)
    min_margin_dec = to_decimal(
        min_margin_pct,
        "min_margin_pct",
        allow_zero=True,
        max_exclusive=HUNDRED,
    )

    if target_margin_pct is not None:
        target_dec = to_decimal(
            target_margin_pct,
            "target_margin_pct",
            allow_zero=True,
            max_exclusive=HUNDRED,
        )
        if min_margin_dec > target_dec:
            raise ValueError("min_margin_pct cannot exceed target_margin_pct.")

    min_divisor = Decimal("1") - (min_margin_dec / HUNDRED)
    min_safe_exact = cost_dec / min_divisor
    min_safe_display = quantize_money(min_safe_exact)
    cost_display = quantize_money(cost_dec)
    price_display = quantize_money(price_dec)

    profit_loss_exact = price_dec - cost_dec
    if price_dec > Decimal("0"):
        actual_margin_exact = (profit_loss_exact / price_dec) * HUNDRED
        actual_margin_display = quantize_money(actual_margin_exact)
    else:
        actual_margin_exact = None
        actual_margin_display = None

    # Exact guardrail comparisons (no premature rounding):
    if price_dec < cost_dec:
        loss_exact = cost_dec - price_dec
        loss_display = quantize_money(loss_exact)
        shortfall_display = quantize_money(min_safe_exact - price_dec)
        return {
            "proposed_price": price_display,
            "actual_margin_pct": actual_margin_display,
            "profit_or_loss": quantize_money(profit_loss_exact),
            "loss_amount": loss_display,
            "shortfall": shortfall_display,
            "minimum_safe_price": min_safe_display,
            "guardrail_status": "BLOCKED_BELOW_COST",
            "allowed": False,
            "is_below_cost": True,
            "requires_strong_override": True,
            "block_message": (
                f"BLOCKED (BELOW COST): At Rs {format_inr(price_display)} you lose "
                f"Rs {format_inr(loss_display)} (Total cost is Rs {format_inr(cost_display)}). "
                f"Minimum safe price ({quantize_money(min_margin_dec)}% margin) is "
                f"Rs {format_inr(min_safe_display)}."
            ),
        }

    # Check (price - cost) / price * 100 < min_margin without division inaccuracy:
    # Equivalent to: price * (100 - min_margin) < cost * 100
    below_min = (price_dec * (HUNDRED - min_margin_dec)) < (cost_dec * HUNDRED)
    if below_min:
        shortfall_exact = min_safe_exact - price_dec
        shortfall_display = quantize_money(shortfall_exact)
        margin_text = (
            f"{actual_margin_display}%"
            if actual_margin_display is not None
            else "N/A"
        )
        return {
            "proposed_price": price_display,
            "actual_margin_pct": actual_margin_display,
            "profit_or_loss": quantize_money(profit_loss_exact),
            "loss_amount": ZERO,
            "shortfall": shortfall_display,
            "minimum_safe_price": min_safe_display,
            "guardrail_status": "BLOCKED_BELOW_MIN_MARGIN",
            "allowed": False,
            "is_below_cost": False,
            "requires_strong_override": False,
            "block_message": (
                f"BLOCKED (BELOW MINIMUM MARGIN): At Rs {format_inr(price_display)} your margin is "
                f"{margin_text} vs minimum {quantize_money(min_margin_dec)}%. "
                f"Shortfall to minimum safe price is Rs {format_inr(shortfall_display)}. "
                f"Minimum safe price: Rs {format_inr(min_safe_display)}."
            ),
        }

    return {
        "proposed_price": price_display,
        "actual_margin_pct": actual_margin_display,
        "profit_or_loss": quantize_money(profit_loss_exact),
        "loss_amount": ZERO,
        "shortfall": ZERO,
        "minimum_safe_price": min_safe_display,
        "guardrail_status": "ALLOWED",
        "allowed": True,
        "is_below_cost": False,
        "requires_strong_override": False,
        "block_message": None,
    }


def calculate_customer_quote(
    *,
    quantity_kg,
    material_rate_per_kg,
    hours_estimate,
    hourly_rate,
    power_cost_per_hour=Decimal("0"),
    waste_pct=Decimal("0"),
    rework_pct=Decimal("0"),
    packing_cost=Decimal("0"),
    transport_cost=Decimal("0"),
    overhead_cost=Decimal("0"),
    target_margin_pct=Decimal("25"),
    min_margin_pct=Decimal("15"),
    proposed_price=None,
):
    """Compute full deterministic job cost breakdown, suggested price, and guardrail status.

    Cost formula:
        base_material_cost = quantity_kg * material_rate_per_kg
        waste_cost         = base_material_cost * (waste_pct / 100)
        labour_cost        = hours_estimate * hourly_rate
        power_cost         = hours_estimate * power_cost_per_hour
        rework_cost        = (base_material_cost + waste_cost + labour_cost + power_cost)
                             * (rework_pct / 100)
        total_cost         = base_material_cost + waste_cost + labour_cost + power_cost
                             + rework_cost + packing_cost + transport_cost + overhead_cost

    Selling price & margin formula (on selling price):
        suggested_price    = total_cost / (1 - target_margin_pct / 100)
        minimum_safe_price = total_cost / (1 - min_margin_pct / 100)
        margin %           = (price - total_cost) / price * 100
    """

    qty = to_decimal(quantity_kg, "quantity_kg", allow_zero=False)
    mat_rate = to_decimal(material_rate_per_kg, "material_rate_per_kg", allow_zero=True)
    hours = to_decimal(hours_estimate, "hours_estimate", allow_zero=True)
    labour_rate = to_decimal(hourly_rate, "hourly_rate", allow_zero=True)
    power_rate = to_decimal(power_cost_per_hour, "power_cost_per_hour", allow_zero=True)
    waste = to_decimal(waste_pct, "waste_pct", allow_zero=True)
    rework = to_decimal(rework_pct, "rework_pct", allow_zero=True)
    packing = to_decimal(packing_cost, "packing_cost", allow_zero=True)
    transport = to_decimal(transport_cost, "transport_cost", allow_zero=True)
    overhead = to_decimal(overhead_cost, "overhead_cost", allow_zero=True)

    target_margin = to_decimal(
        target_margin_pct,
        "target_margin_pct",
        allow_zero=True,
        max_exclusive=HUNDRED,
    )
    min_margin = to_decimal(
        min_margin_pct,
        "min_margin_pct",
        allow_zero=True,
        max_exclusive=HUNDRED,
    )
    if min_margin > target_margin:
        raise ValueError("min_margin_pct cannot exceed target_margin_pct.")

    base_material_exact = qty * mat_rate
    waste_cost_exact = base_material_exact * (waste / HUNDRED)
    labour_cost_exact = hours * labour_rate
    power_cost_exact = hours * power_rate
    manufacturing_subtotal = (
        base_material_exact + waste_cost_exact + labour_cost_exact + power_cost_exact
    )
    rework_cost_exact = manufacturing_subtotal * (rework / HUNDRED)

    total_cost_exact = (
        manufacturing_subtotal + rework_cost_exact + packing + transport + overhead
    )

    suggested_price_exact = total_cost_exact / (Decimal("1") - (target_margin / HUNDRED))
    min_safe_price_exact = total_cost_exact / (Decimal("1") - (min_margin / HUNDRED))

    total_cost_display = quantize_money(total_cost_exact)
    suggested_price_display = quantize_money(suggested_price_exact)
    min_safe_price_display = quantize_money(min_safe_price_exact)

    result = {
        "quantity_kg": quantize_money(qty),
        "material_rate_per_kg": quantize_money(mat_rate),
        "hours_estimate": quantize_money(hours),
        "base_material_cost": quantize_money(base_material_exact),
        "waste_cost": quantize_money(waste_cost_exact),
        "material_cost_with_waste": quantize_money(base_material_exact + waste_cost_exact),
        "labour_cost": quantize_money(labour_cost_exact),
        "power_cost": quantize_money(power_cost_exact),
        "rework_cost": quantize_money(rework_cost_exact),
        "packing_cost": quantize_money(packing),
        "transport_cost": quantize_money(transport),
        "overhead_cost": quantize_money(overhead),
        "total_cost": total_cost_display,
        "total_cost_exact": total_cost_exact,
        "cost_per_kg": quantize_money(total_cost_exact / qty),
        "target_margin_pct": quantize_money(target_margin),
        "min_margin_pct": quantize_money(min_margin),
        "suggested_price": suggested_price_display,
        "suggested_profit": quantize_money(suggested_price_exact - total_cost_exact),
        "minimum_safe_price": min_safe_price_display,
        "proposed_price": None,
        "actual_margin_pct": None,
        "profit_or_loss": None,
        "loss_amount": ZERO,
        "shortfall": ZERO,
        "guardrail_status": "CALCULATED",
        "allowed": None,
        "is_below_cost": False,
        "requires_strong_override": False,
        "block_message": None,
    }

    if proposed_price is not None:
        evaluation = evaluate_proposed_price(
            total_cost_exact,
            proposed_price,
            min_margin_pct=min_margin,
            target_margin_pct=target_margin,
        )
        result.update(evaluation)

    return result
