"""Unit and integration tests for FactoryMate Task 1 quoting system."""

from datetime import datetime, timezone
from decimal import Decimal
import shutil
import sqlite3
import pytest

import database
from quotation_service import save_quotation
from supplier_service import register_supplier
from quoting.calculator import (
    calculate_customer_quote,
    evaluate_proposed_price,
    format_inr,
    quantize_money,
)
from quoting.extractor import (
    extract_job_details,
    format_extracted_job_confirmation,
    validate_job_extraction,
)
from quoting.settings import (
    BelowCostOverrideError,
    approve_customer_quote,
    create_customer_quote,
    format_settings_message,
    get_owner_settings,
    get_quote_overrides,
    lookup_latest_landed_material_rate,
    override_customer_quote,
    update_owner_settings,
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


def _setup_temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "quoting_test.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", "999001")
    database.initialize_database()
    return db_file


def test_owner_settings_persistence_validation_and_margin_help_text(tmp_path, monkeypatch):
    """Owner settings persist as Decimals, enforce auth & margin bounds, and explain margin != markup."""

    _setup_temp_db(tmp_path, monkeypatch)

    defaults = get_owner_settings(999001)
    assert defaults["is_configured"] is False
    assert defaults["target_margin_pct"] == Decimal("25.00")
    assert defaults["min_margin_pct"] == Decimal("15.00")

    help_text = format_settings_message(defaults, 999001)
    assert "(Price - Cost) / Price x 100" in help_text
    assert "NOT markup on cost" in help_text
    assert "8,000 at 20% margin = Rs 10,000" in help_text

    updated = update_owner_settings(
        999001,
        hourly_rate="320",
        power_cost_per_hour="75.50",
        default_waste_pct="6",
        default_rework_pct="2.5",
        target_margin_pct="22",
        min_margin_pct="12",
    )
    assert updated["is_configured"] is True
    assert updated["hourly_rate"] == Decimal("320.00")
    assert updated["power_cost_per_hour"] == Decimal("75.50")
    assert updated["target_margin_pct"] == Decimal("22.00")
    assert updated["min_margin_pct"] == Decimal("12.00")

    with pytest.raises(PermissionError):
        update_owner_settings(111222, target_margin_pct="20")

    with pytest.raises(ValueError):
        update_owner_settings(999001, target_margin_pct="100")

    with pytest.raises(ValueError):
        update_owner_settings(999001, min_margin_pct="25", target_margin_pct="20")


def test_override_logging_and_below_cost_stronger_confirmation(tmp_path, monkeypatch):
    """Below-min-margin override requires quote ID + reason + owner; below-cost requires stronger confirmation."""

    _setup_temp_db(tmp_path, monkeypatch)

    update_owner_settings(
        999001,
        hourly_rate="0",
        power_cost_per_hour="0",
        default_waste_pct="0",
        default_rework_pct="0",
        target_margin_pct="25",
        min_margin_pct="20",
    )

    # Cost = 8,000; min safe at 20% = 10,000; proposed = 9,000 -> shortfall 1,000 (below min margin, above cost)
    low_margin_quote = create_customer_quote(
        999001,
        material="Mild Steel Sheet",
        quantity_kg="100",
        hours_estimate="0",
        material_rate_per_kg="80",
        proposed_price="9000",
    )
    assert low_margin_quote["guardrail_status"] == "BLOCKED_BELOW_MIN_MARGIN"

    # Normal approve fails on blocked quote
    with pytest.raises(ValueError):
        approve_customer_quote(low_margin_quote["id"], 999001)

    # Non-owner cannot override
    with pytest.raises(PermissionError):
        override_customer_quote(low_margin_quote["id"], 888777, "Urgent order")

    # Empty reason rejected
    with pytest.raises(ValueError):
        override_customer_quote(low_margin_quote["id"], 999001, "   ")

    # Owner override logs full audit record
    res = override_customer_quote(
        low_margin_quote["id"],
        999001,
        "Strategic repeat buyer discount",
    )
    assert res["quote"]["status"] == "OVERRIDDEN_APPROVED"
    assert res["override"]["override_type"] == "BELOW_MIN_MARGIN"
    assert res["override"]["shortfall"] == Decimal("1000.00")

    logs = get_quote_overrides(low_margin_quote["id"])
    assert len(logs) == 1
    assert logs[0]["owner_telegram_id"] == 999001
    assert Decimal(logs[0]["price"]) == Decimal("9000.00")
    assert logs[0]["reason"] == "Strategic repeat buyer discount"
    assert logs[0]["created_at"]

    # Cost = 8,000; proposed = 7,000 -> BELOW COST (lose 1,000)
    below_cost_quote = create_customer_quote(
        999001,
        material="Mild Steel Sheet",
        quantity_kg="100",
        hours_estimate="0",
        material_rate_per_kg="80",
        proposed_price="7000",
    )
    assert below_cost_quote["guardrail_status"] == "BLOCKED_BELOW_COST"

    # Standard override without explicit loss confirmation MUST fail and log nothing
    with pytest.raises(BelowCostOverrideError):
        override_customer_quote(
            below_cost_quote["id"],
            999001,
            "Trying standard override",
            confirm_loss=False,
        )
    assert get_quote_overrides(below_cost_quote["id"]) == []

    # With confirm_loss=True it succeeds and records BELOW_COST_CONFIRMED
    loss_res = override_customer_quote(
        below_cost_quote["id"],
        999001,
        "Clear dead stock urgently",
        confirm_loss=True,
    )
    assert loss_res["quote"]["status"] == "OVERRIDDEN_APPROVED"
    assert loss_res["override"]["override_type"] == "BELOW_COST_CONFIRMED"
    assert loss_res["override"]["loss_amount"] == Decimal("1000.00")


def test_landed_material_rate_lookup_fresh_stale_and_missing(tmp_path, monkeypatch):
    """Landed material rate returns source info, warns when >30 days old, and never fakes missing history."""

    db_file = _setup_temp_db(tmp_path, monkeypatch)

    # No history -> found=False, no silent default
    missing = lookup_latest_landed_material_rate("Titanium Plate")
    assert missing["found"] is False
    assert missing["rate_per_kg"] is None
    assert "enter the material rate" in missing["warning"].lower()

    sup_id = register_supplier(
        supplier_name="Suresh Metals",
        company_name="Suresh Steel Co",
        telegram_chat_id=555101,
        owner_telegram_id=999001,
    )
    q_id = save_quotation(
        supplier="Suresh Steel Co",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="Mild Steel Sheet 100kg Rs 62/kg + 18% GST + 900 transport",
        supplier_id=sup_id,
        chat_id=555101,
        telegram_chat_id=555101,
    )

    # Set an old created date (> 30 days) on the quotation
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "UPDATE quotations SET created = ? WHERE id = ?",
            ("2026-10-01 10:00:00", q_id),
        )
        conn.commit()

    stale_lookup = lookup_latest_landed_material_rate(
        "Mild Steel Sheet",
        now=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
    )
    assert stale_lookup["found"] is True
    assert stale_lookup["rate_per_kg"] == Decimal("82.16")
    assert stale_lookup["supplier_name"] == "Suresh Steel Co"
    assert stale_lookup["quotation_id"] == q_id
    assert stale_lookup["is_stale"] is True
    assert "older than 30 days" in stale_lookup["warning"].lower()

    fresh_lookup = lookup_latest_landed_material_rate(
        "Mild Steel Sheet",
        now=datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc),
    )
    assert fresh_lookup["found"] is True
    assert fresh_lookup["is_stale"] is False
    assert fresh_lookup["warning"] is None


def test_database_migration_backs_up_copy_is_idempotent_and_preserves_rows(tmp_path, monkeypatch):
    """Test additive quoting migration on an isolated COPY of assistant.db (or pre-quoting DB)."""

    copy_db = tmp_path / "assistant_copy.db"
    real_db = database.BASE_DIR / "assistant.db"

    # Build/copy a pre-quoting database without quoting tables to simulate migration upgrade
    if real_db.exists():
        shutil.copy2(real_db, copy_db)
        with sqlite3.connect(copy_db) as conn:
            for table in database.QUOTING_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.commit()
    else:
        monkeypatch.setattr(database, "DB_PATH", copy_db)
        database.initialize_database()
        with sqlite3.connect(copy_db) as conn:
            for table in database.QUOTING_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.commit()

    # Record row counts of existing tables before migration
    with sqlite3.connect(copy_db) as conn:
        pre_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        pre_counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in pre_tables
        }

    for tbl in database.QUOTING_TABLES:
        assert tbl not in pre_tables

    monkeypatch.setattr(database, "DB_PATH", copy_db)
    database.initialize_database()

    # Verify backup file was created BEFORE/FOR migration and exists non-empty
    backups = list(tmp_path.glob("assistant_copy_before_quoting_migration_*.db"))
    assert len(backups) == 1
    assert backups[0].exists() and backups[0].stat().st_size > 0

    # Verify new tables exist and old row counts are 100% preserved
    with sqlite3.connect(copy_db) as conn:
        post_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        for tbl in database.QUOTING_TABLES:
            assert tbl in post_tables
        for t, count in pre_counts.items():
            assert conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == count

    # Running initialize_database() again is idempotent (no duplicate backups or errors)
    database.initialize_database()
    backups_after = list(tmp_path.glob("assistant_copy_before_quoting_migration_*.db"))
    assert len(backups_after) == 1


def test_extractor_strict_json_null_missing_and_never_invents_numbers():
    """Gemini extractor preserves nulls for missing fields and formats confirmation."""

    def fake_gemini(prompt):
        return (
            '{"material": "Mild Steel Sheet", "quantity_kg": 100, '
            '"size_or_specs": "2mm bracket", "hours_estimate": null, "deadline": "Friday"}'
        )

    res = extract_job_details("100 kg MS sheet 2mm bracket due Friday", gemini_call=fake_gemini)
    assert res["success"] is True
    assert res["fallback_to_manual"] is False
    assert res["attempts"] == 1
    assert res["fields"]["material"] == "Mild Steel Sheet"
    assert res["fields"]["quantity_kg"] == Decimal("100")
    assert res["fields"]["size_or_specs"] == "2mm bracket"
    assert res["fields"]["hours_estimate"] is None
    assert res["fields"]["deadline"] == "Friday"
    assert "hours_estimate" in res["missing_fields"]

    summary = format_extracted_job_confirmation(res["fields"])
    assert "Missing (null" in summary
    assert "Estimated Hours" in summary


def test_extractor_retries_once_on_malformed_output_then_succeeds():
    """On malformed JSON/schema, extractor retries exactly once before succeeding."""

    calls = []

    def flaky_gemini(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return "not json at all {bad"
        return (
            '```json\n'
            '{"material": "Aluminium 6061", "quantity_kg": 50.5, '
            '"size_or_specs": "5mm", "hours_estimate": 6, "deadline": null}\n'
            '```'
        )

    res = extract_job_details("Aluminium 6061 50.5kg 5mm 6 hours", gemini_call=flaky_gemini)
    assert len(calls) == 2
    assert res["success"] is True
    assert res["fallback_to_manual"] is False
    assert res["attempts"] == 2
    assert res["fields"]["quantity_kg"] == Decimal("50.5")
    assert res["fields"]["hours_estimate"] == Decimal("6")
    assert "previous response was malformed" in calls[1].lower()


def test_extractor_falls_back_to_manual_on_repeated_malformed_or_schema_errors():
    """Two malformed/schema-invalid responses fall back to manual entry with all nulls."""

    calls = []

    def bad_schema_gemini(prompt):
        calls.append(prompt)
        # Missing keys / extra invented key
        return '{"material": "Steel", "quantity_kg": 100, "extra_key": 999}'

    res = extract_job_details("Steel 100kg", gemini_call=bad_schema_gemini)
    assert len(calls) == 2
    assert res["success"] is False
    assert res["fallback_to_manual"] is True
    assert res["attempts"] == 2
    assert all(v is None for v in res["fields"].values())

    with pytest.raises(ValueError):
        validate_job_extraction({
            "material": "Steel",
            "quantity_kg": -10,
            "size_or_specs": None,
            "hours_estimate": 4,
            "deadline": None,
        })
