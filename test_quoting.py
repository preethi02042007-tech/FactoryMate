"""Unit and integration tests for FactoryMate Task 1 quoting system."""

from decimal import Decimal
import pytest

from quoting.calculator import (
    calculate_customer_quote,
    evaluate_proposed_price,
    format_inr,
    quantize_money,
)


def test_calculator_hand_checkable_8000_at_20_percent_margin():
    """Cost 8,000 at 20% margin on selling price must yield price 10,000 (not 9,600 markup)."""

    result = calculate_customer_quote(
        quantity_kg="100",
        material_rate_per_kg="80",
        hours_estimate="0",
        hourly_rate="250",
        power_cost_per_hour="0",
        waste_pct="0",
        rework_pct="0",
        packing_cost="0",
        transport_cost="0",
        overhead_cost="0",
        target_margin_pct="20",
        min_margin_pct="10",
        proposed_price="10000",
    )

    assert result["total_cost"] == Decimal("8000.00")
    assert result["suggested_price"] == Decimal("10000.00")
    assert result["actual_margin_pct"] == Decimal("20.00")
    assert result["guardrail_status"] == "ALLOWED"
    assert result["allowed"] is True


def test_calculator_full_breakdown_normal_quote():
    """Verify every deterministic cost component using exact hand math."""

    # base material: 50 * 100 = 5000
    # waste 10%: 500 -> material with waste = 5500
    # labour: 10 * 200 = 2000
    # power: 10 * 50 = 500
    # manufacturing subtotal = 5500 + 2000 + 500 = 8000
    # rework 5% of 8000 = 400
    # packing 300 + transport 600 + overhead 700 = 1600
    # total cost = 8000 + 400 + 1600 = 10000
    # target margin 25% -> 10000 / 0.75 = 13333.333... -> 13333.33
    # min margin 15% -> 10000 / 0.85 = 11764.7058... -> 11764.71
    result = calculate_customer_quote(
        quantity_kg="50",
        material_rate_per_kg="100",
        hours_estimate="10",
        hourly_rate="200",
        power_cost_per_hour="50",
        waste_pct="10",
        rework_pct="5",
        packing_cost="300",
        transport_cost="600",
        overhead_cost="700",
        target_margin_pct="25",
        min_margin_pct="15",
        proposed_price="13333.33",
    )

    assert result["base_material_cost"] == Decimal("5000.00")
    assert result["waste_cost"] == Decimal("500.00")
    assert result["labour_cost"] == Decimal("2000.00")
    assert result["power_cost"] == Decimal("500.00")
    assert result["rework_cost"] == Decimal("400.00")
    assert result["packing_cost"] == Decimal("300.00")
    assert result["transport_cost"] == Decimal("600.00")
    assert result["overhead_cost"] == Decimal("700.00")
    assert result["total_cost"] == Decimal("10000.00")
    assert result["suggested_price"] == Decimal("13333.33")
    assert result["minimum_safe_price"] == Decimal("11764.71")
    assert result["allowed"] is True


def test_calculator_decimal_prevents_float_drift_and_rejects_float_inputs():
    """0.1 + 0.2 style float drift cannot appear; raw float arguments are rejected."""

    # 1 * 0.1 + 0.2 overhead = exact 0.30 (in float, 0.1 + 0.2 == 0.30000000000000004)
    result = calculate_customer_quote(
        quantity_kg="1",
        material_rate_per_kg="0.1",
        hours_estimate="0",
        hourly_rate="0",
        overhead_cost="0.2",
        packing_cost="0.005",  # sum = 0.305 -> HALF_UP = 0.31
        target_margin_pct="0",
        min_margin_pct="0",
    )
    assert result["total_cost_exact"] == Decimal("0.305")
    assert result["total_cost"] == Decimal("0.31")
    assert isinstance(result["total_cost"], Decimal)

    # Confirm 0.1 + 0.2 without 0.005 is exact Decimal("0.30")
    exact_result = calculate_customer_quote(
        quantity_kg="1",
        material_rate_per_kg="0.1",
        hours_estimate="0",
        hourly_rate="0",
        packing_cost="0.2",
        target_margin_pct="0",
        min_margin_pct="0",
    )
    assert exact_result["total_cost_exact"] == Decimal("0.3")
    assert exact_result["total_cost"] == Decimal("0.30")

    with pytest.raises(TypeError):
        calculate_customer_quote(
            quantity_kg=10,
            material_rate_per_kg=0.1,
            hours_estimate=2,
            hourly_rate=250,
        )


def test_calculator_rounding_half_up_only_at_final_step():
    """Intermediate fractional paise are kept in full Decimal precision until final output."""

    # quantity 3 * rate 10.005 = 30.015 (NOT 30.02 prematurely)
    # waste 0, labour 0, packing 0.004 -> exact 30.019 -> rounded HALF_UP = 30.02
    # And check 30.015 * 2? Let's test two half-cents that would double-round wrong if rounded early:
    # item A = 10.005 -> early round would give 10.01
    # item B (packing) = 0.004 -> early round would give 0.00 -> sum = 10.01
    # exact sum = 10.009 -> HALF_UP = 10.01; better: rate=1.004 * 1 = 1.004, packing=1.004 ->
    # early rounds: 1.00 + 1.00 = 2.00; exact sum = 2.008 -> HALF_UP = 2.01!
    result = calculate_customer_quote(
        quantity_kg="1",
        material_rate_per_kg="1.004",
        hours_estimate="0",
        hourly_rate="0",
        packing_cost="1.004",
        target_margin_pct="0",
        min_margin_pct="0",
    )
    assert result["total_cost_exact"] == Decimal("2.008")
    assert result["total_cost"] == Decimal("2.01")
    assert quantize_money(Decimal("12.345")) == Decimal("12.35")
    assert format_inr(Decimal("10000")) == "10,000.00"


def test_calculator_zero_and_negative_inputs():
    """Zero cost adders are allowed, zero quantity and any negative inputs raise ValueError."""

    ok_zero = calculate_customer_quote(
        quantity_kg="10",
        material_rate_per_kg="0",
        hours_estimate="0",
        hourly_rate="0",
        power_cost_per_hour="0",
        waste_pct="0",
        rework_pct="0",
        packing_cost="0",
        transport_cost="0",
        overhead_cost="0",
        target_margin_pct="0",
        min_margin_pct="0",
        proposed_price="0",
    )
    assert ok_zero["total_cost"] == Decimal("0.00")
    assert ok_zero["guardrail_status"] == "ALLOWED"

    with pytest.raises(ValueError):
        calculate_customer_quote(
            quantity_kg="0",
            material_rate_per_kg="70",
            hours_estimate="2",
            hourly_rate="250",
        )

    for bad_kwargs in [
        {"quantity_kg": "-5", "material_rate_per_kg": "70", "hours_estimate": "2", "hourly_rate": "250"},
        {"quantity_kg": "5", "material_rate_per_kg": "-70", "hours_estimate": "2", "hourly_rate": "250"},
        {"quantity_kg": "5", "material_rate_per_kg": "70", "hours_estimate": "-1", "hourly_rate": "250"},
        {"quantity_kg": "5", "material_rate_per_kg": "70", "hours_estimate": "2", "hourly_rate": "-10"},
        {"quantity_kg": "5", "material_rate_per_kg": "70", "hours_estimate": "2", "hourly_rate": "250", "packing_cost": "-1"},
        {"quantity_kg": "5", "material_rate_per_kg": "70", "hours_estimate": "2", "hourly_rate": "250", "proposed_price": "-100"},
    ]:
        with pytest.raises(ValueError):
            calculate_customer_quote(**bad_kwargs)


def test_calculator_rejects_invalid_margins_and_missing_fields():
    """Target or minimum margin >= 100 or < 0 or min > target or missing required fields must fail."""

    for bad_target, bad_min in [
        ("100", "15"),
        ("105", "15"),
        ("-1", "0"),
        ("20", "-5"),
        ("20", "100"),
        ("15", "20"),
    ]:
        with pytest.raises(ValueError):
            calculate_customer_quote(
                quantity_kg="10",
                material_rate_per_kg="50",
                hours_estimate="1",
                hourly_rate="100",
                target_margin_pct=bad_target,
                min_margin_pct=bad_min,
            )

    for bad_val in [None, "", "abc", True, "NaN", "Infinity"]:
        with pytest.raises(ValueError):
            calculate_customer_quote(
                quantity_kg=bad_val,
                material_rate_per_kg="50",
                hours_estimate="1",
                hourly_rate="100",
            )


def test_guardrail_exact_at_minimum_margin_allowed():
    """Quote exactly AT minimum margin must be allowed."""

    # Total cost = 8,500; min_margin = 15% -> minimum_safe_price = 8500 / 0.85 = 10,000
    eval_result = evaluate_proposed_price(
        total_cost_exact=Decimal("8500"),
        proposed_price=Decimal("10000"),
        min_margin_pct=Decimal("15"),
        target_margin_pct=Decimal("25"),
    )
    assert eval_result["minimum_safe_price"] == Decimal("10000.00")
    assert eval_result["actual_margin_pct"] == Decimal("15.00")
    assert eval_result["guardrail_status"] == "ALLOWED"
    assert eval_result["allowed"] is True
    assert eval_result["shortfall"] == Decimal("0.00")


def test_guardrail_below_minimum_margin_blocked_with_shortfall():
    """Quote below minimum margin (even by 1 paisa) is BLOCKED with exact shortfall."""

    # Total cost = 8,500; min_safe_price = 10,000; proposed = 9,200 -> shortfall 800
    eval_result = evaluate_proposed_price(
        total_cost_exact=Decimal("8500"),
        proposed_price=Decimal("9200"),
        min_margin_pct=Decimal("15"),
        target_margin_pct=Decimal("25"),
    )
    assert eval_result["guardrail_status"] == "BLOCKED_BELOW_MIN_MARGIN"
    assert eval_result["allowed"] is False
    assert eval_result["is_below_cost"] is False
    assert eval_result["requires_strong_override"] is False
    assert eval_result["shortfall"] == Decimal("800.00")
    assert "Shortfall to minimum safe price is Rs 800.00" in eval_result["block_message"]

    one_paisa_short = evaluate_proposed_price(
        total_cost_exact=Decimal("8500"),
        proposed_price=Decimal("9999.99"),
        min_margin_pct=Decimal("15"),
        target_margin_pct=Decimal("25"),
    )
    assert one_paisa_short["guardrail_status"] == "BLOCKED_BELOW_MIN_MARGIN"
    assert one_paisa_short["allowed"] is False


def test_guardrail_below_cost_hard_blocked_shows_exact_loss():
    """Any price below total cost is hard BLOCKED_BELOW_COST and states 'you lose Rs X'."""

    # Cost = 40,000; proposed = 32,000 -> lose 8,000
    eval_result = evaluate_proposed_price(
        total_cost_exact=Decimal("40000"),
        proposed_price=Decimal("32000"),
        min_margin_pct=Decimal("15"),
        target_margin_pct=Decimal("25"),
    )
    assert eval_result["guardrail_status"] == "BLOCKED_BELOW_COST"
    assert eval_result["allowed"] is False
    assert eval_result["is_below_cost"] is True
    assert eval_result["requires_strong_override"] is True
    assert eval_result["loss_amount"] == Decimal("8000.00")
    assert "you lose Rs 8,000.00" in eval_result["block_message"]

    zero_price = evaluate_proposed_price(
        total_cost_exact=Decimal("1200"),
        proposed_price=Decimal("0"),
        min_margin_pct=Decimal("15"),
    )
    assert zero_price["guardrail_status"] == "BLOCKED_BELOW_COST"
    assert zero_price["actual_margin_pct"] is None
    assert zero_price["loss_amount"] == Decimal("1200.00")
