"""Isolated automated tests for Commit 2 quote protection and quote spread reporting.

All tests construct temporary SQLite fixture databases inside pytest's
``tmp_path`` and never open, read, initialize, or modify production data.
"""

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3
import pytest

import database
from savings.engine import REASON_INCOMPLETE_QUOTATION, serialize_decimal_safe
from savings.reporting import (
    QUOTE_PROTECTION_LIMITATION,
    QUOTE_PROTECTION_REJECTED_POLICY,
    QUOTE_SPREAD_LABEL,
    QUOTE_SPREAD_SELECTION_POLICY,
    REASON_OLDER_SUPPLIER_QUOTE_SUPERSEDED,
    REASON_OUTSIDE_REPORTING_WINDOW,
    REASON_SINGLE_SUPPLIER_ONLY,
    REJECTED_QUOTE_LABEL,
    format_savings_telegram_report,
    get_quote_protection_summary,
    get_quote_spread_summary,
)

AS_OF_FIXED = datetime(2026, 12, 10, 8, 0, 0)


def _init_temp_db(tmp_path, monkeypatch, name="savings_reporting_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.initialize_database()
    return db_file


def _insert_supplier(
    db_file,
    *,
    name="Supplier One",
    company="Alpha Steels",
    phone="+919811111111",
    telegram_chat_id=555001,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO suppliers (supplier_name, company_name, phone_number, telegram_chat_id)
            VALUES (?, ?, ?, ?)
            """,
            (name, company, phone, telegram_chat_id),
        )
        conn.commit()
        return cur.lastrowid


def _insert_quotation(
    db_file,
    *,
    supplier_id=1,
    supplier_label="Alpha Steels",
    material="Mild Steel Sheet 2mm",
    quantity_kg=100,
    price_per_kg=65,
    gst="Extra",
    gst_rate=18,
    transport=1200,
    status="COMPLETE",
    original_message="Mild Steel Sheet 2mm 100 kg",
    created="2026-12-08 10:00:00",
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO quotations (
                supplier_id, supplier, material, quantity_kg, price_per_kg,
                gst, gst_rate, transport, status, original_message, created
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                supplier_id,
                supplier_label,
                material,
                quantity_kg,
                price_per_kg,
                gst,
                gst_rate,
                transport,
                status,
                original_message,
                created,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_customer_quote(
    db_file,
    *,
    owner_telegram_id=999001,
    material="Mild Steel Sheet",
    total_cost="10000.00",
    suggested_price="13333.33",
    minimum_safe_price="11764.71",
    proposed_price="11000.00",
    actual_margin_pct="9.09",
    shortfall="764.71",
    loss_amount="0.00",
    min_margin_pct="15.00",
    guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
    status="BLOCKED_BELOW_MIN_MARGIN",
    decided_at=None,
    created_at="2026-12-09 10:00:00",
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO customer_quotes (
                owner_telegram_id, material, quantity_kg, hours_estimate,
                material_rate_per_kg, hourly_rate, power_cost_per_hour,
                waste_pct, rework_pct, target_margin_pct, min_margin_pct,
                material_cost, waste_cost, labour_cost, power_cost, rework_cost,
                total_cost, suggested_price, minimum_safe_price,
                proposed_price, actual_margin_pct, shortfall, loss_amount,
                guardrail_status, status, created_at, decided_at
            ) VALUES (
                ?, ?, '100.00', '5.00',
                '70.00', '250.00', '60.00',
                '5.00', '2.00', '25.00', ?,
                '7000.00', '350.00', '1250.00', '300.00', '178.00',
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            """,
            (
                owner_telegram_id,
                material,
                min_margin_pct,
                total_cost,
                suggested_price,
                minimum_safe_price,
                proposed_price,
                actual_margin_pct,
                shortfall,
                loss_amount,
                guardrail_status,
                status,
                created_at,
                decided_at,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_override(
    db_file,
    *,
    quote_id,
    owner_telegram_id=999001,
    price="11000.00",
    margin_pct="9.09",
    shortfall="764.71",
    loss_amount="0.00",
    override_type="BELOW_MIN_MARGIN",
    reason="Customer retention",
    created_at="2026-12-09 10:05:00",
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO quote_margin_overrides (
                quote_id, owner_telegram_id, price, margin_pct,
                shortfall, loss_amount, override_type, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote_id,
                owner_telegram_id,
                price,
                margin_pct,
                shortfall,
                loss_amount,
                override_type,
                reason,
                created_at,
            ),
        )
        conn.commit()
        return cur.lastrowid


def test_01_quote_spread_single_supplier_returns_not_enough_history(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Ravi", company="ABC Steels")
    _insert_quotation(db, supplier_id=s1, price_per_kg=62, transport=1200)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, transport=1200)
    _insert_quotation(db, supplier_id=s1, price_per_kg=70, transport=1000)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["label"] == "Quote spread only, not savings."
    assert res["qualifying_groups_count"] == 0
    assert res["single_supplier_groups_count"] == 1
    assert res["single_supplier_groups"][0]["reason"] == REASON_SINGLE_SUPPLIER_ONLY


def test_02_quote_spread_two_qualifying_suppliers_succeeds(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels", phone="+919822222221", telegram_chat_id=777001)
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", phone="+919822222222", telegram_chat_id=777002)

    # Alpha: 100 * 65 + 1170 + 1200 = 8870 -> 88.70/kg
    _insert_quotation(db, supplier_id=s1, supplier_label="Alpha Steels", material="Mild Steel Sheet 2mm", price_per_kg=65, gst="Extra", gst_rate=18, transport=1200)
    # Beta: 100 * 62 + 1116 + 900 = 8216 -> 82.16/kg
    _insert_quotation(db, supplier_id=s2, supplier_label="Beta Steels", material="MS Sheet 2mm", price_per_kg=62, gst="Extra", gst_rate=18, transport=900)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "OK"
    assert res["user_summary"] == "Quote spread only, not savings."
    assert res["qualifying_groups_count"] == 1

    grp = res["groups"][0]
    assert grp["label"] == "Quote spread only, not savings."
    assert grp["distinct_supplier_count"] == 2
    assert grp["quote_count"] == 2
    assert grp["min_landed_rate_per_kg_display"] == Decimal("82.16")
    assert grp["max_landed_rate_per_kg_display"] == Decimal("88.70")
    assert grp["spread_per_kg_display"] == Decimal("6.54")


def test_03_quote_spread_empty_specifications_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, material="Mild Steel Sheet", original_message="Mild Steel Sheet 100 kg", price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, material="Mild Steel Sheet", original_message="Mild Steel Sheet 100 kg", price_per_kg=62, gst="Included", gst_rate=None, transport=0)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["qualifying_groups_count"] == 0


def test_04_quote_spread_different_specifications_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, material="Mild Steel Sheet 2mm", original_message="Mild Steel Sheet 2mm 100 kg", price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, material="Mild Steel Sheet 3mm", original_message="Mild Steel Sheet 3mm 100 kg", price_per_kg=62, gst="Included", gst_rate=None, transport=0)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["qualifying_groups_count"] == 0


def test_05_quote_spread_different_gst_bases_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, price_per_kg=62, gst="Extra", gst_rate=18, transport=0)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["qualifying_groups_count"] == 0


def test_06_quote_spread_unknown_transport_does_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, price_per_kg=62, gst="Included", gst_rate=None, transport=None)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"


def test_07_quote_spread_incomplete_quotations_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0, status="COMPLETE")
    _insert_quotation(db, supplier_id=s2, price_per_kg=62, gst="Included", gst_rate=None, transport=0, status="INCOMPLETE")

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"


def test_08_quote_spread_sample_suppliers_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s_sample = _insert_supplier(db, name="SAMPLE Vendor", company="SAMPLE Metals", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s_sample, supplier_label="SAMPLE Metals", price_per_kg=50, gst="Included", gst_rate=None, transport=0)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"


def test_09_quote_spread_unregistered_suppliers_do_not_qualify(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=None, supplier_label="Walk-in Supplier", price_per_kg=50, gst="Included", gst_rate=None, transport=0)

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"


def test_10_overridden_blocked_quote_not_counted_as_protected(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    qid = _insert_customer_quote(
        db,
        shortfall="1414.71",
        loss_amount="0.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="OVERRIDDEN_APPROVED",
        decided_at="2026-12-09 16:52:49",
    )
    _insert_override(db, quote_id=qid, shortfall="1414.71", loss_amount="0.00", override_type="BELOW_MIN_MARGIN")

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cats = res["categories"]
    assert cats["blocked_below_min_margin_not_overridden"]["count"] == 0
    assert cats["blocked_below_min_margin_not_overridden"]["flagged_shortfall_display"] == Decimal("0.00")
    assert cats["overridden_quotes"]["count"] == 1
    assert cats["overridden_quotes"]["counted_as_flagged_or_protected"] is False


def test_11_blocked_below_cost_quote_classified_correctly(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    _insert_customer_quote(
        db,
        total_cost="6000.00",
        min_margin_pct="10.00",
        minimum_safe_price="6666.67",
        proposed_price="5000.00",
        actual_margin_pct="-20.00",
        shortfall="1666.67",
        loss_amount="1000.00",
        guardrail_status="BLOCKED_BELOW_COST",
        status="BLOCKED_BELOW_COST",
    )

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cat = res["categories"]["blocked_below_cost_not_overridden"]
    assert cat["count"] == 1
    assert cat["label"] == "flagged"
    assert cat["flagged_loss_display"] == Decimal("1000.00")
    assert cat["flagged_shortfall_display"] == Decimal("1666.67")


def test_12_blocked_below_min_margin_quote_classified_correctly(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    _insert_customer_quote(
        db,
        shortfall="764.71",
        loss_amount="0.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="BLOCKED_BELOW_MIN_MARGIN",
    )

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cat = res["categories"]["blocked_below_min_margin_not_overridden"]
    assert cat["count"] == 1
    assert cat["label"] == "flagged"
    assert cat["flagged_shortfall_display"] == Decimal("764.71")


def test_13_clean_approved_quotes_reported_separately(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    _insert_customer_quote(
        db,
        total_cost="8637.70",
        suggested_price="11516.93",
        minimum_safe_price="10162.00",
        proposed_price="11516.93",
        actual_margin_pct="25.00",
        shortfall="0.00",
        loss_amount="0.00",
        guardrail_status="ALLOWED",
        status="APPROVED",
        decided_at="2026-12-10 01:23:09",
    )

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cats = res["categories"]
    assert cats["clean_approved_quotes"]["count"] == 1
    assert cats["clean_approved_quotes"]["internal_approval_only"] is True
    assert cats["blocked_below_min_margin_not_overridden"]["count"] == 0
    assert cats["blocked_below_cost_not_overridden"]["count"] == 0


def test_14_exact_repricing_limitation_included(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    assert res["limitation"] == QUOTE_PROTECTION_LIMITATION
    assert QUOTE_PROTECTION_LIMITATION == "Blocked quotes later repriced in place are not recorded."


def test_15_forbidden_labels_never_used_in_protection_or_spread(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", telegram_chat_id=555002)
    _insert_quotation(db, supplier_id=s1, supplier_label="Alpha Steels", price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, supplier_label="Beta Steels", price_per_kg=62, gst="Included", gst_rate=None, transport=0)
    _insert_customer_quote(db, shortfall="764.71", guardrail_status="BLOCKED_BELOW_MIN_MARGIN", status="BLOCKED_BELOW_MIN_MARGIN")

    prot_json = json.dumps(serialize_decimal_safe(get_quote_protection_summary(as_of=AS_OF_FIXED))).lower()
    for forbidden in ("saved", "savings", "avoided", "savings achieved", "loss prevented", "protected money"):
        assert forbidden not in prot_json

    spread_res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert spread_res["label"] == QUOTE_SPREAD_LABEL
    spread_json = json.dumps(serialize_decimal_safe(spread_res)).lower()
    for forbidden in ("money saved", "procurement savings", "competition savings", "savings achieved", "avoided"):
        assert forbidden not in spread_json


def test_16_privacy_readonly_no_float_no_llm_for_reporting(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    secret_owner_id = 999888777
    secret_phone = "+919899998888"
    secret_chat = 777666555

    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels", phone=secret_phone, telegram_chat_id=secret_chat)
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels", phone="+919877776666", telegram_chat_id=777666444)
    _insert_quotation(db, supplier_id=s1, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=s2, price_per_kg=62, gst="Included", gst_rate=None, transport=0)
    qid = _insert_customer_quote(db, owner_telegram_id=secret_owner_id, status="OVERRIDDEN_APPROVED")
    _insert_override(db, quote_id=qid, owner_telegram_id=secret_owner_id)

    prot_txt = json.dumps(serialize_decimal_safe(get_quote_protection_summary(as_of=AS_OF_FIXED)))
    spread_txt = json.dumps(serialize_decimal_safe(get_quote_spread_summary(as_of=AS_OF_FIXED)))

    for txt in (prot_txt, spread_txt):
        assert str(secret_owner_id) not in txt
        assert secret_phone not in txt
        assert str(secret_chat) not in txt
        assert "777666444" not in txt
        assert "9877776666" not in txt

    root = Path(__file__).resolve().parent
    reporting_src = (root / "savings" / "reporting.py").read_text(encoding="utf-8")
    assert re.findall(r"\bfloat\s*\(", reporting_src) == []
    assert "gemini" not in reporting_src.lower()
    assert "assistant.db" not in reporting_src
    assert "initialize_database" not in reporting_src


def test_17_quote_spread_latest_per_supplier_alpha_70_62_beta_68(tmp_path, monkeypatch):
    """Task 1 #1: Alpha Rs 70 (older) & Rs 62 (latest), Beta Rs 68 -> spread Rs 6.00/kg."""

    db = _init_temp_db(tmp_path, monkeypatch)
    alpha = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=555011)
    beta = _insert_supplier(db, name="Beta", company="Beta Steels", telegram_chat_id=555012)

    q_alpha_old = _insert_quotation(
        db,
        supplier_id=alpha,
        supplier_label="Alpha Steels",
        price_per_kg=70,
        gst="Included",
        gst_rate=None,
        transport=0,
        created="2026-12-01 10:00:00",
    )
    q_alpha_new = _insert_quotation(
        db,
        supplier_id=alpha,
        supplier_label="Alpha Steels",
        price_per_kg=62,
        gst="Included",
        gst_rate=None,
        transport=0,
        created="2026-12-05 10:00:00",
    )
    q_beta = _insert_quotation(
        db,
        supplier_id=beta,
        supplier_label="Beta Steels",
        price_per_kg=68,
        gst="Included",
        gst_rate=None,
        transport=0,
        created="2026-12-04 10:00:00",
    )

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["status"] == "OK"
    assert res["label"] == "Quote spread only, not savings."
    assert res["selection_policy"] == QUOTE_SPREAD_SELECTION_POLICY
    assert res["qualifying_groups_count"] == 1

    grp = res["groups"][0]
    assert grp["distinct_supplier_count"] == 2
    assert grp["quote_count"] == 2
    assert grp["eligible_pool_quotes_count"] == 3
    assert grp["superseded_supplier_quotes_count"] == 1
    assert grp["superseded_supplier_quotes"][0]["quotation_id"] == q_alpha_old
    assert grp["superseded_supplier_quotes"][0]["superseded_by_quotation_id"] == q_alpha_new
    assert grp["superseded_supplier_quotes"][0]["reason"] == REASON_OLDER_SUPPLIER_QUOTE_SUPERSEDED

    assert grp["lowest_quotation_id"] == q_alpha_new
    assert grp["lowest_supplier_label"] == "Alpha Steels"
    assert grp["min_landed_rate_per_kg_display"] == Decimal("62.00")

    assert grp["highest_quotation_id"] == q_beta
    assert grp["highest_supplier_label"] == "Beta Steels"
    assert grp["max_landed_rate_per_kg_display"] == Decimal("68.00")

    assert grp["spread_per_kg_display"] == Decimal("6.00")


def test_18_quote_spread_equal_timestamps_picks_highest_quotation_id(tmp_path, monkeypatch):
    """Task 1 #2: Equal creation timestamps use quotation ID as deterministic tie-breaker."""

    db = _init_temp_db(tmp_path, monkeypatch)
    alpha = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=555021)
    beta = _insert_supplier(db, name="Beta", company="Beta Steels", telegram_chat_id=555022)
    same_ts = "2026-12-05 10:00:00"

    q_alpha_id1 = _insert_quotation(
        db, supplier_id=alpha, supplier_label="Alpha Steels", price_per_kg=70, gst="Included", gst_rate=None, transport=0, created=same_ts
    )
    q_alpha_id2 = _insert_quotation(
        db, supplier_id=alpha, supplier_label="Alpha Steels", price_per_kg=62, gst="Included", gst_rate=None, transport=0, created=same_ts
    )
    _insert_quotation(
        db, supplier_id=beta, supplier_label="Beta Steels", price_per_kg=68, gst="Included", gst_rate=None, transport=0, created=same_ts
    )

    assert q_alpha_id2 > q_alpha_id1
    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    grp = res["groups"][0]
    assert grp["lowest_quotation_id"] == q_alpha_id2
    assert grp["min_landed_rate_per_kg_display"] == Decimal("62.00")
    assert grp["spread_per_kg_display"] == Decimal("6.00")


def test_19_quote_spread_ineligible_quotation_cannot_replace_or_enter_spread(tmp_path, monkeypatch):
    """Task 1 #5: Ineligible quotes are excluded from candidate pool and cannot replace eligible quotes."""

    db = _init_temp_db(tmp_path, monkeypatch)
    alpha = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=555031)
    beta = _insert_supplier(db, name="Beta", company="Beta Steels", telegram_chat_id=555032)

    q_alpha_elig = _insert_quotation(
        db, supplier_id=alpha, supplier_label="Alpha Steels", price_per_kg=62, gst="Included", gst_rate=None, transport=0, status="COMPLETE", created="2026-12-01 10:00:00"
    )
    # Newer incomplete Rs 50 quote from Alpha MUST be excluded and never replace Rs 62
    q_alpha_incomp = _insert_quotation(
        db, supplier_id=alpha, supplier_label="Alpha Steels", price_per_kg=50, gst="Included", gst_rate=None, transport=0, status="INCOMPLETE", created="2026-12-08 10:00:00"
    )
    _insert_quotation(
        db, supplier_id=beta, supplier_label="Beta Steels", price_per_kg=68, gst="Included", gst_rate=None, transport=0, status="COMPLETE", created="2026-12-04 10:00:00"
    )

    res = get_quote_spread_summary(as_of=AS_OF_FIXED)
    assert res["exclusions_by_reason"][REASON_INCOMPLETE_QUOTATION] == 1
    assert res["excluded_details"][0]["quotation_id"] == q_alpha_incomp
    grp = res["groups"][0]
    assert grp["lowest_quotation_id"] == q_alpha_elig
    assert grp["min_landed_rate_per_kg_display"] == Decimal("62.00")
    assert grp["spread_per_kg_display"] == Decimal("6.00")


def test_20_quote_protection_duplicate_overrides_counted_once_and_never_blocked(tmp_path, monkeypatch):
    """Task 2 #1 & #2: Multiple override records for one quote count as 1 overridden quote and never blocked."""

    db = _init_temp_db(tmp_path, monkeypatch)
    qid = _insert_customer_quote(
        db,
        shortfall="1414.71",
        loss_amount="0.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="OVERRIDDEN_APPROVED",
        decided_at="2026-12-09 16:52:49",
    )
    _insert_override(db, quote_id=qid, shortfall="1414.71", reason="First audit row")
    _insert_override(db, quote_id=qid, shortfall="1414.71", reason="Duplicate audit row")

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cats = res["categories"]
    assert res["quotes_examined"] == 1
    assert cats["overridden_quotes"]["count"] == 1
    assert cats["overridden_quotes"]["shortfall_total_display"] == Decimal("1414.71")
    assert cats["overridden_quotes"]["counted_as_flagged_or_protected"] is False
    assert cats["blocked_below_min_margin_not_overridden"]["count"] == 0
    assert cats["blocked_below_cost_not_overridden"]["count"] == 0


def test_21_quote_protection_rejected_with_blocked_guardrail_classified_separately(tmp_path, monkeypatch):
    """Task 2 #3: REJECTED quote with blocked guardrail goes to rejected_quotes, not unoverridden blocked."""

    db = _init_temp_db(tmp_path, monkeypatch)
    _insert_customer_quote(
        db,
        shortfall="900.00",
        loss_amount="0.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="REJECTED",
        decided_at="2026-12-09 12:00:00",
    )
    _insert_customer_quote(
        db,
        shortfall="0.00",
        loss_amount="0.00",
        guardrail_status="ALLOWED",
        status="REJECTED",
        decided_at="2026-12-09 12:30:00",
    )

    res = get_quote_protection_summary(as_of=AS_OF_FIXED)
    cats = res["categories"]
    assert res["limitation"] == QUOTE_PROTECTION_LIMITATION
    assert res["rejected_quote_policy"] == QUOTE_PROTECTION_REJECTED_POLICY
    assert cats["blocked_below_min_margin_not_overridden"]["count"] == 0
    assert cats["blocked_below_cost_not_overridden"]["count"] == 0
    assert cats["rejected_quotes"]["count"] == 2
    assert cats["rejected_quotes"]["with_blocked_guardrail_count"] == 1
    assert cats["rejected_quotes"]["without_blocked_guardrail_count"] == 1
    assert cats["rejected_quotes"]["counted_as_unoverridden_blocked"] is False


def test_22_quote_protection_reporting_period_filtering_excludes_outside_window(tmp_path, monkeypatch):
    """Task 2 #4, #5, #6: Reporting period excludes out-of-window quotes; clean approved stays internal."""

    db = _init_temp_db(tmp_path, monkeypatch)
    # Outside 30d window
    _insert_customer_quote(
        db,
        shortfall="500.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="BLOCKED_BELOW_MIN_MARGIN",
        created_at="2026-10-01 10:00:00",
    )
    # Inside 30d window: 1 blocked + 1 clean approved
    _insert_customer_quote(
        db,
        shortfall="764.71",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="BLOCKED_BELOW_MIN_MARGIN",
        created_at="2026-12-09 10:00:00",
    )
    _insert_customer_quote(
        db,
        shortfall="0.00",
        guardrail_status="ALLOWED",
        status="APPROVED",
        created_at="2026-12-09 11:00:00",
        decided_at="2026-12-09 11:05:00",
    )

    res = get_quote_protection_summary(reporting_period_days=30, as_of=AS_OF_FIXED)
    assert res["quotes_examined"] == 2
    assert res["outside_window_count"] == 1
    assert res["categories"]["blocked_below_min_margin_not_overridden"]["count"] == 1
    assert res["categories"]["blocked_below_min_margin_not_overridden"]["flagged_shortfall_display"] == Decimal("764.71")
    assert res["categories"]["clean_approved_quotes"]["count"] == 1
    assert res["categories"]["clean_approved_quotes"]["internal_approval_only"] is True


def test_23_quote_spread_reporting_period_filtering(tmp_path, monkeypatch):
    """Task 3: Quote spread reporting_period_days excludes quotations outside the window."""

    db = _init_temp_db(tmp_path, monkeypatch)
    alpha = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=555041)
    beta = _insert_supplier(db, name="Beta", company="Beta Steels", telegram_chat_id=555042)

    # Alpha quote is 60 days old (outside 30d window)
    _insert_quotation(
        db, supplier_id=alpha, supplier_label="Alpha Steels", price_per_kg=62, gst="Included", gst_rate=None, transport=0, created="2026-10-10 10:00:00"
    )
    # Beta quote is inside 30d window
    _insert_quotation(
        db, supplier_id=beta, supplier_label="Beta Steels", price_per_kg=68, gst="Included", gst_rate=None, transport=0, created="2026-12-08 10:00:00"
    )

    res_30 = get_quote_spread_summary(reporting_period_days=30, as_of=AS_OF_FIXED)
    assert res_30["status"] == "NOT_ENOUGH_HISTORY"
    assert res_30["user_summary"] == "Not enough history"
    assert res_30["exclusions_by_reason"][REASON_OUTSIDE_REPORTING_WINDOW] == 1

    res_90 = get_quote_spread_summary(reporting_period_days=90, as_of=AS_OF_FIXED)
    assert res_90["status"] == "OK"
    assert res_90["groups"][0]["spread_per_kg_display"] == Decimal("6.00")


def test_24_quote_spread_material_and_specification_filters(tmp_path, monkeypatch):
    """Task 3: Material and specification filters isolate matching multi-supplier groups only."""

    db = _init_temp_db(tmp_path, monkeypatch)
    alpha = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=555051)
    beta = _insert_supplier(db, name="Beta", company="Beta Steels", telegram_chat_id=555052)

    # Group A: Mild Steel Sheet 2mm (62 vs 68 -> spread 6)
    _insert_quotation(db, supplier_id=alpha, supplier_label="Alpha Steels", material="Mild Steel Sheet 2mm", price_per_kg=62, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=beta, supplier_label="Beta Steels", material="Mild Steel Sheet 2mm", price_per_kg=68, gst="Included", gst_rate=None, transport=0)

    # Group B: Mild Steel Sheet 3mm (60 vs 65 -> spread 5)
    _insert_quotation(db, supplier_id=alpha, supplier_label="Alpha Steels", material="Mild Steel Sheet 3mm", original_message="Mild Steel Sheet 3mm 100 kg", price_per_kg=60, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=beta, supplier_label="Beta Steels", material="Mild Steel Sheet 3mm", original_message="Mild Steel Sheet 3mm 100 kg", price_per_kg=65, gst="Included", gst_rate=None, transport=0)

    # Group C: Stainless Steel 304 (170 vs 190 -> spread 20)
    _insert_quotation(db, supplier_id=alpha, supplier_label="Alpha Steels", material="Stainless Steel 304", original_message="Stainless Steel 304 100 kg", price_per_kg=170, gst="Included", gst_rate=None, transport=0)
    _insert_quotation(db, supplier_id=beta, supplier_label="Beta Steels", material="Stainless Steel 304", original_message="Stainless Steel 304 100 kg", price_per_kg=190, gst="Included", gst_rate=None, transport=0)

    res_3mm = get_quote_spread_summary(material="Mild Steel Sheet", specifications="3mm", as_of=AS_OF_FIXED)
    assert res_3mm["status"] == "OK"
    assert res_3mm["qualifying_groups_count"] == 1
    assert res_3mm["groups"][0]["normalized_material"] == "mild steel sheet"
    assert res_3mm["groups"][0]["spec_tokens"] == ["3mm"]
    assert res_3mm["groups"][0]["spread_per_kg_display"] == Decimal("5.00")

    res_ss = get_quote_spread_summary(material="Stainless Steel", as_of=AS_OF_FIXED)
    assert res_ss["status"] == "OK"
    assert res_ss["qualifying_groups_count"] == 1
    assert res_ss["groups"][0]["normalized_material"] == "stainless steel"
    assert res_ss["groups"][0]["spread_per_kg_display"] == Decimal("20.00")


def test_25_rejected_quote_exact_wording_and_no_loss_prevention_claims(tmp_path, monkeypatch):
    """Commit 3 pre-req: exact 'Rejected by owner (reason not recorded)' wording without misleading claims."""

    db = _init_temp_db(tmp_path, monkeypatch)
    _insert_customer_quote(
        db,
        material="Mild Steel Flange",
        total_cost="6000.00",
        min_margin_pct="10.00",
        minimum_safe_price="6666.67",
        proposed_price="5000.00",
        actual_margin_pct="-20.00",
        shortfall="1666.67",
        loss_amount="1000.00",
        guardrail_status="BLOCKED_BELOW_COST",
        status="REJECTED",
        decided_at="2026-12-09 15:00:00",
    )

    prot = get_quote_protection_summary(as_of=AS_OF_FIXED)
    rej = prot["categories"]["rejected_quotes"]
    assert rej["count"] == 1
    assert rej["label"] == REJECTED_QUOTE_LABEL
    assert rej["label"] == "Rejected by owner (reason not recorded)"
    assert prot["categories"]["blocked_below_cost_not_overridden"]["count"] == 0
    assert prot["categories"]["blocked_below_min_margin_not_overridden"]["count"] == 0

    rendered = format_savings_telegram_report(
        {"status": "NOT_ENOUGH_HISTORY", "actual_approved_decisions_examined": 0, "excluded_records_count": 0},
        prot,
        {"status": "NOT_ENOUGH_HISTORY", "label": QUOTE_SPREAD_LABEL},
    )
    assert "Rejected by owner (reason not recorded): 1" in rendered
    assert "Blocked quotes later repriced in place are not recorded." in rendered
    lower_rendered = rendered.lower()
    assert "prevented a loss" not in lower_rendered
    assert "avoided" not in lower_rendered
    assert "loss saved" not in lower_rendered
    assert "amount saved" not in lower_rendered
