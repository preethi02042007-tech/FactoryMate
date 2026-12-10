"""Isolated automated tests for Commit 1 read-only procurement savings engine.

All tests construct temporary SQLite fixture databases inside pytest's
``tmp_path`` and never open, read, initialize, or modify production data.
"""

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import pytest

import database
from savings.engine import (
    DEFAULT_BASELINE_LOOKBACK_DAYS,
    DEFAULT_REPORTING_PERIOD_DAYS,
    LABEL_FIRST_RECORDED_BASELINE,
    LABEL_FIRST_RECORDED_UNPAIRED,
    LABEL_PAIRED_ACTUAL,
    REASON_DUPLICATE_APPROVED_QUOTATION,
    REASON_GST_BASIS_MISMATCH,
    REASON_INCOMPLETE_QUOTATION,
    REASON_INVALID_GST,
    REASON_INVALID_QUANTITY_OR_UNIT,
    REASON_MISSING_TRANSPORT,
    REASON_NO_ELIGIBLE_PRIOR_BASELINE,
    REASON_OUTSIDE_LOOKBACK_WINDOW,
    REASON_SAME_QUOTATION_OR_DECISION,
    REASON_SAMPLE_SUPPLIER,
    REASON_UNAPPROVED_DECISION,
    REASON_UNMATCHED_MATERIAL_OR_SPECS,
    REASON_UNVERIFIED_SUPPLIER,
    _evaluate_baseline_candidate,
    calculate_procurement_savings,
    serialize_decimal_safe,
)
from savings.reader import open_readonly_connection

AS_OF_FIXED = datetime(2026, 12, 10, 8, 0, 0)


def _init_temp_db(tmp_path, monkeypatch, name="savings_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.initialize_database()
    return db_file


def _insert_supplier(db_file, *, name="Supplier One", company="Alpha Steels"):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO suppliers (supplier_name, company_name)
            VALUES (?, ?)
            """,
            (name, company),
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
    rfq_id=None,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO quotations (
                supplier_id, supplier, material, quantity_kg, price_per_kg,
                gst, gst_rate, transport, status, original_message, rfq_id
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
                rfq_id,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_decision(
    db_file,
    *,
    quotation_id,
    decision_status="APPROVED",
    decided_at="2026-12-08 10:00:00",
    created_at="2026-12-08 09:00:00",
    owner_telegram_id=999001,
    rfq_id=None,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO purchase_decisions (
                quotation_id, rfq_id, proposed_by_chat_id, decision_status,
                owner_telegram_id, created_at, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quotation_id,
                rfq_id,
                owner_telegram_id,
                decision_status,
                owner_telegram_id,
                created_at,
                decided_at,
            ),
        )
        conn.commit()
        return cur.lastrowid


def test_01_no_data_returns_not_enough_history(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["total_records_examined"] == 0
    assert res["eligible_pairs_count"] == 0
    assert res["net_saving"] is None


def test_02_one_approved_decision_without_baseline(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup_id = _insert_supplier(db)
    qid = _insert_quotation(db, supplier_id=sup_id)
    d1 = _insert_decision(db, quotation_id=qid, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["eligible_pairs_count"] == 0
    assert res["excluded_records_count"] == 0
    assert res["exclusions_by_reason"] == {}
    assert res["informational_decisions_count"] == 1
    assert res["informational_decisions"][0]["decision_id"] == d1
    assert res["informational_decisions"][0]["classification_label"] == LABEL_FIRST_RECORDED_UNPAIRED
    assert res["informational_decisions"][0]["classification_label"] == "first purchase, nothing to compare yet"


def test_03_matching_baseline_rs_654_example(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels")

    q_base = _insert_quotation(
        db,
        supplier_id=s1,
        supplier_label="Alpha Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet 2mm 100 kg Rs 65/kg GST 18% extra transport 1200",
    )
    d_base = _insert_decision(db, quotation_id=q_base, decided_at="2026-11-15 10:00:00")

    q_actual = _insert_quotation(
        db,
        supplier_id=s2,
        supplier_label="Beta Steels",
        material="MS Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="MS Sheet 2mm 100 kg Rs 62/kg GST 18% extra transport 900",
    )
    d_actual = _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-08 10:00:00")

    res = calculate_procurement_savings(
        reporting_period_days=30,
        baseline_lookback_days=180,
        as_of=AS_OF_FIXED,
    )
    assert res["status"] == "OK"
    assert res["eligible_pairs_count"] == 1
    assert res["gross_savings_display"] == Decimal("654.00")
    assert res["price_increases_display"] == Decimal("0.00")
    assert res["net_saving_display"] == Decimal("654.00")

    pair = res["pairs"][0]
    assert pair["baseline"]["decision_id"] == d_base
    assert pair["baseline"]["material_cost_display"] == Decimal("6500.00")
    assert pair["baseline"]["gst_amount_display"] == Decimal("1170.00")
    assert pair["baseline"]["transport_display"] == Decimal("1200.00")
    assert pair["baseline"]["landed_total_display"] == Decimal("8870.00")
    assert pair["baseline"]["landed_rate_per_kg_display"] == Decimal("88.70")

    assert pair["actual"]["decision_id"] == d_actual
    assert pair["actual"]["material_cost_display"] == Decimal("6200.00")
    assert pair["actual"]["gst_amount_display"] == Decimal("1116.00")
    assert pair["actual"]["transport_display"] == Decimal("900.00")
    assert pair["actual"]["landed_total_display"] == Decimal("8216.00")
    assert pair["actual"]["landed_rate_per_kg_display"] == Decimal("82.16")

    assert pair["derivation"]["difference_per_kg_display"] == Decimal("6.54")
    assert pair["derivation"]["actual_quantity_kg_display"] == Decimal("100.00")
    assert pair["derivation"]["saving_at_approval_display"] == Decimal("654.00")
    assert pair["derivation"]["direction"] == "SAVING"


def test_04_negative_savings_reported_as_price_increase(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q_base = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet 2mm", quantity_kg=100, price_per_kg=60, gst="Included", gst_rate=None, transport=0
    )
    _insert_decision(db, quotation_id=q_base, decided_at="2026-11-20 10:00:00")

    q_actual = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet 2mm", quantity_kg=100, price_per_kg=65, gst="Included", gst_rate=None, transport=0
    )
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-08 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["status"] == "OK"
    assert res["gross_savings_display"] == Decimal("0.00")
    assert res["price_increases_display"] == Decimal("500.00")
    assert res["net_saving_display"] == Decimal("-500.00")
    assert res["pairs"][0]["derivation"]["is_price_increase"] is True
    assert res["pairs"][0]["derivation"]["direction"] == "PRICE_INCREASE"


def test_05_different_gst_basis_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q1 = _insert_quotation(db, supplier_id=sup, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q1, decided_at="2026-11-20 10:00:00")

    q2 = _insert_quotation(db, supplier_id=sup, gst="Extra", gst_rate=18, transport=0)
    _insert_decision(db, quotation_id=q2, decided_at="2026-12-08 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["status"] == "NOT_ENOUGH_HISTORY"
    assert res["user_summary"] == "Not enough history"
    assert res["exclusions_by_reason"][REASON_GST_BASIS_MISMATCH] == 1


def test_06_missing_transport_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q = _insert_quotation(db, supplier_id=sup, transport=None)
    _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["exclusions_by_reason"][REASON_MISSING_TRANSPORT] == 1


def test_07_sample_supplier_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sample_sup = _insert_supplier(db, name="SAMPLE Supplier", company="SAMPLE Metals Demo")
    q = _insert_quotation(db, supplier_id=sample_sup, supplier_label="SAMPLE Metals Demo")
    _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["exclusions_by_reason"][REASON_SAMPLE_SUPPLIER] == 1


def test_08_unverified_supplier_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    q = _insert_quotation(db, supplier_id=None, supplier_label="Unknown Vendor")
    _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["exclusions_by_reason"][REASON_UNVERIFIED_SUPPLIER] == 1


def test_09_mixed_or_unsupported_units_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q = _insert_quotation(
        db,
        supplier_id=sup,
        original_message="Mild Steel Sheet 2mm 100 pieces Rs 65 per piece GST included transport 0",
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["exclusions_by_reason"][REASON_INVALID_QUANTITY_OR_UNIT] == 1


def test_10_incomplete_quotation_excluded(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q = _insert_quotation(db, supplier_id=sup, status="INCOMPLETE", transport=None)
    _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["exclusions_by_reason"][REASON_INCOMPLETE_QUOTATION] == 1


def test_11_empty_specification_tokens_not_paired(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q1 = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet", original_message="Mild Steel Sheet 100 kg", gst="Included", gst_rate=None, transport=0
    )
    q2 = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet", original_message="Mild Steel Sheet 100 kg", gst="Included", gst_rate=None, transport=0
    )
    _insert_decision(db, quotation_id=q1, decided_at="2026-11-20 10:00:00")
    _insert_decision(db, quotation_id=q2, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["user_summary"] == "Not enough history"
    assert res["excluded_records_count"] == 2
    assert res["exclusions_by_reason"][REASON_UNMATCHED_MATERIAL_OR_SPECS] == 2


def test_12_different_specification_tokens_not_paired(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q1 = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet 2mm", original_message="Mild Steel Sheet 2mm 100 kg", gst="Included", gst_rate=None, transport=0
    )
    q2 = _insert_quotation(
        db, supplier_id=sup, material="Mild Steel Sheet 3mm", original_message="Mild Steel Sheet 3mm 100 kg", gst="Included", gst_rate=None, transport=0
    )
    _insert_decision(db, quotation_id=q1, decided_at="2026-11-20 10:00:00")
    _insert_decision(db, quotation_id=q2, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["excluded_records_count"] == 0
    assert res["exclusions_by_reason"] == {}
    assert res["informational_decisions_count"] == 2
    assert all(
        item["classification_label"] == "first purchase, nothing to compare yet"
        for item in res["informational_decisions"]
    )


def test_13_identical_non_empty_specification_tokens_paired(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q1 = _insert_quotation(
        db, supplier_id=sup, material="Stainless Steel 304", original_message="SS 304 2mm 100 kg", gst="Included", gst_rate=None, price_per_kg=180, transport=0
    )
    q2 = _insert_quotation(
        db, supplier_id=sup, material="SS Sheet", original_message="Stainless steel 304 2 mm 100 kg", gst="Included", gst_rate=None, price_per_kg=170, transport=0
    )
    _insert_decision(db, quotation_id=q1, decided_at="2026-11-20 10:00:00")
    _insert_decision(db, quotation_id=q2, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["actual"]["spec_tokens"] == ["2mm", "304"]
    assert res["net_saving_display"] == Decimal("1000.00")


def test_14_same_quotation_never_used_as_own_baseline(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q = _insert_quotation(db, supplier_id=sup, gst="Included", gst_rate=None, transport=0)
    d1 = _insert_decision(db, quotation_id=q, decided_at="2026-11-20 10:00:00")
    d2 = _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["duplicate_approved_decisions_excluded"] == 1

    # Direct helper check also forbids pairing same quotation_id
    actual_stub = {
        "decision_id": d2,
        "quotation_id": q,
        "decided_at_utc": datetime(2026, 12, 5, 10, 0, 0),
        "normalized_material": "mild steel sheet",
        "spec_tokens": frozenset({"2mm"}),
        "unit": "kg",
        "gst_basis": ("included", Decimal("0")),
    }
    cand_stub = {
        "decision_id": d1,
        "quotation_id": q,
        "decided_at_utc": datetime(2026, 11, 20, 10, 0, 0),
        "is_record_eligible": True,
        "record_exclusion_reason": None,
        "payload": actual_stub,
    }
    ok, reason = _evaluate_baseline_candidate(actual_stub, cand_stub, datetime(2026, 6, 8, 10, 0, 0))
    assert ok is False
    assert reason == REASON_SAME_QUOTATION_OR_DECISION


def test_15_same_decision_never_used_as_own_baseline(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q = _insert_quotation(db, supplier_id=sup, gst="Included", gst_rate=None, transport=0)
    d = _insert_decision(db, quotation_id=q, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0

    same_stub = {
        "decision_id": d,
        "quotation_id": q,
        "decided_at_utc": datetime(2026, 12, 5, 10, 0, 0),
        "normalized_material": "mild steel sheet",
        "spec_tokens": frozenset({"2mm"}),
        "unit": "kg",
        "gst_basis": ("included", Decimal("0")),
    }
    cand_same = {
        "decision_id": d,
        "quotation_id": q + 999,
        "decided_at_utc": datetime(2026, 12, 4, 10, 0, 0),
        "is_record_eligible": True,
        "record_exclusion_reason": None,
        "payload": same_stub,
    }
    ok, reason = _evaluate_baseline_candidate(same_stub, cand_same, datetime(2026, 6, 8, 10, 0, 0))
    assert ok is False
    assert reason == REASON_SAME_QUOTATION_OR_DECISION


def test_16_most_recent_eligible_baseline_selected(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q_old = _insert_quotation(db, supplier_id=sup, price_per_kg=90, gst="Included", gst_rate=None, transport=0)
    d_old = _insert_decision(db, quotation_id=q_old, decided_at="2026-10-01 10:00:00")

    q_recent = _insert_quotation(db, supplier_id=sup, price_per_kg=70, gst="Included", gst_rate=None, transport=0)
    d_recent = _insert_decision(db, quotation_id=q_recent, decided_at="2026-11-05 10:00:00")

    q_actual = _insert_quotation(db, supplier_id=sup, price_per_kg=65, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["baseline"]["decision_id"] == d_recent
    assert res["pairs"][0]["baseline"]["decision_id"] != d_old
    assert res["net_saving_display"] == Decimal("500.00")


def test_17_ineligible_latest_prior_skipped_for_earlier_eligible_baseline(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    sample_sup = _insert_supplier(db, name="SAMPLE Sup", company="SAMPLE Demo")

    # Earlier eligible baseline (outside 30d window, inside 180d lookback)
    q_elig = _insert_quotation(db, supplier_id=sup, price_per_kg=80, gst="Included", gst_rate=None, transport=0)
    d_elig = _insert_decision(db, quotation_id=q_elig, decided_at="2026-10-15 10:00:00")

    # Later prior decision (2026-11-01) is INELIGIBLE (sample supplier)
    q_bad = _insert_quotation(
        db, supplier_id=sample_sup, supplier_label="SAMPLE Demo", price_per_kg=50, gst="Included", gst_rate=None, transport=0
    )
    d_bad = _insert_decision(db, quotation_id=q_bad, decided_at="2026-11-01 10:00:00")

    # Actual approved in reporting period
    q_actual = _insert_quotation(db, supplier_id=sup, price_per_kg=75, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["baseline"]["decision_id"] == d_elig
    assert res["net_saving_display"] == Decimal("500.00")
    skipped_ids = [s["decision_id"] for s in res["pairs"][0]["derivation"]["skipped_prior_candidates"]]
    assert d_bad in skipped_ids


def test_18_reporting_period_exact_boundaries(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    q_base = _insert_quotation(db, supplier_id=sup, price_per_kg=80, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_base, decided_at="2026-10-01 10:00:00")

    # Exactly 30 days before AS_OF_FIXED (2026-11-10 08:00:00) -> INCLUDED
    q_in = _insert_quotation(db, supplier_id=sup, price_per_kg=75, gst="Included", gst_rate=None, transport=0)
    d_in = _insert_decision(db, quotation_id=q_in, decided_at="2026-11-10 08:00:00")

    # 30 days + 1 second before AS_OF_FIXED (2026-11-10 07:59:59) -> OUTSIDE reporting window
    q_out = _insert_quotation(db, supplier_id=sup, price_per_kg=78, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_out, decided_at="2026-11-10 07:59:59")

    res = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["actual"]["decision_id"] == d_in


def test_19_lookback_exact_boundaries(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)

    # Actual at 2026-12-08 10:00:00 -> 180 days prior is 2026-06-11 10:00:00
    q_actual = _insert_quotation(db, supplier_id=sup, price_per_kg=70, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-08 10:00:00")

    # Baseline at 180 days + 1 second prior -> TOO OLD
    q_too_old = _insert_quotation(db, supplier_id=sup, price_per_kg=90, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_too_old, decided_at="2026-06-11 09:59:59")

    res_too_old = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res_too_old["eligible_pairs_count"] == 0
    assert res_too_old["exclusions_by_reason"][REASON_OUTSIDE_LOOKBACK_WINDOW] == 1

    # Baseline at exact 180 days prior -> INCLUDED
    q_exact = _insert_quotation(db, supplier_id=sup, price_per_kg=75, gst="Included", gst_rate=None, transport=0)
    d_exact = _insert_decision(db, quotation_id=q_exact, decided_at="2026-06-11 10:00:00")

    res_exact = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res_exact["eligible_pairs_count"] == 1
    assert res_exact["pairs"][0]["baseline"]["decision_id"] == d_exact
    assert res_exact["net_saving_display"] == Decimal("500.00")


def test_20_reporting_period_independent_of_baseline_lookback(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)

    # Baseline 120 days ago
    q_base = _insert_quotation(db, supplier_id=sup, price_per_kg=80, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_base, decided_at="2026-08-10 10:00:00")

    # Actual 45 days ago (outside 30d default, inside 90d)
    q_actual = _insert_quotation(db, supplier_id=sup, price_per_kg=70, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-10-25 10:00:00")

    res_30 = calculate_procurement_savings(reporting_period_days=30, as_of=AS_OF_FIXED)
    assert res_30["baseline_lookback_days"] == DEFAULT_BASELINE_LOOKBACK_DAYS
    assert res_30["eligible_pairs_count"] == 0
    assert res_30["user_summary"] == "Not enough history"

    res_90 = calculate_procurement_savings(reporting_period_days=90, as_of=AS_OF_FIXED)
    assert res_90["reporting_period_days"] == 90
    assert res_90["baseline_lookback_days"] == DEFAULT_BASELINE_LOOKBACK_DAYS
    assert res_90["eligible_pairs_count"] == 1
    assert res_90["net_saving_display"] == Decimal("1000.00")


def test_21_repeating_decimal_preserved_internally_and_rounded_only_for_display(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)

    # Baseline: 3 kg @ 100 + 10 transport = 310 -> 103.333333... / kg
    # Actual:   3 kg @ 100 +  0 transport = 300 -> 100.00 / kg
    # Exact unrounded saving = (310/3 - 100) * 3 = 10.00 (premature rounding would give 9.99)
    q_base = _insert_quotation(db, supplier_id=sup, quantity_kg=3, price_per_kg=100, gst="Included", gst_rate=None, transport=10)
    _insert_decision(db, quotation_id=q_base, decided_at="2026-11-20 10:00:00")

    q_actual = _insert_quotation(db, supplier_id=sup, quantity_kg=3, price_per_kg=100, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_actual, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["net_saving_display"] == Decimal("10.00")
    # Unrounded internal landed rate is repeating, not quantized to 2dp
    assert res["pairs"][0]["baseline"]["landed_rate_per_kg"] > Decimal("103.33")
    assert res["pairs"][0]["baseline"]["landed_rate_per_kg_display"] == Decimal("103.33")


def test_22_each_excluded_record_counted_exactly_once(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sample_sup = _insert_supplier(db, name="SAMPLE Vendor", company="SAMPLE Co")

    # Record fails MULTIPLE checks: sample supplier + incomplete + missing transport + invalid gst + empty specs
    q_multi_fail = _insert_quotation(
        db,
        supplier_id=sample_sup,
        supplier_label="SAMPLE Co",
        material="Mild Steel Sheet",
        original_message="Mild Steel Sheet 100 kg",
        status="INCOMPLETE",
        gst="Unknown",
        gst_rate=None,
        transport=None,
    )
    _insert_decision(db, quotation_id=q_multi_fail, decided_at="2026-12-05 10:00:00")

    # Unapproved decision with missing quotation link -> counted once under unapproved_decision
    _insert_decision(db, quotation_id=None, decision_status="PENDING", decided_at="2026-12-06 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["excluded_records_count"] == 2
    assert sum(res["exclusions_by_reason"].values()) == 2
    assert res["exclusions_by_reason"][REASON_SAMPLE_SUPPLIER] == 1
    assert res["exclusions_by_reason"][REASON_UNAPPROVED_DECISION] == 1


def test_23_duplicate_approved_quotation_handling(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)

    q_base = _insert_quotation(db, supplier_id=sup, price_per_kg=80, gst="Included", gst_rate=None, transport=0)
    _insert_decision(db, quotation_id=q_base, decided_at="2026-11-15 10:00:00")

    q_shared = _insert_quotation(db, supplier_id=sup, price_per_kg=70, gst="Included", gst_rate=None, transport=0)
    d_earliest = _insert_decision(db, quotation_id=q_shared, decided_at="2026-12-01 10:00:00")
    d_dup = _insert_decision(db, quotation_id=q_shared, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["actual"]["decision_id"] == d_earliest
    assert res["duplicate_approved_decisions_excluded"] == 1
    assert res["exclusions_by_reason"][REASON_DUPLICATE_APPROVED_QUOTATION] == 1
    dup_ids = [item["decision_id"] for item in res["excluded_details"] if item["primary_reason"] == REASON_DUPLICATE_APPROVED_QUOTATION]
    assert dup_ids == [d_dup]
    assert res["net_saving_display"] == Decimal("1000.00")


def test_24_same_timestamp_deterministic_ordering(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    same_ts = "2026-12-05 10:00:00"

    # Lower decision ID is prior at identical decided_at timestamp
    q1 = _insert_quotation(db, supplier_id=sup, price_per_kg=80, gst="Included", gst_rate=None, transport=0)
    d1 = _insert_decision(db, quotation_id=q1, decided_at=same_ts)

    q2 = _insert_quotation(db, supplier_id=sup, price_per_kg=72, gst="Included", gst_rate=None, transport=0)
    d2 = _insert_decision(db, quotation_id=q2, decided_at=same_ts)

    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert d1 < d2
    assert res["eligible_pairs_count"] == 1
    assert res["pairs"][0]["baseline"]["decision_id"] == d1
    assert res["pairs"][0]["actual"]["decision_id"] == d2
    assert res["net_saving_display"] == Decimal("800.00")


def test_25_invalid_period_values_rejected(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    assert DEFAULT_REPORTING_PERIOD_DAYS == 30
    for bad in (0, -1, "abc", 99999, "99999", 1.5, True, "", None):
        with pytest.raises(ValueError):
            calculate_procurement_savings(reporting_period_days=bad, as_of=AS_OF_FIXED)
        with pytest.raises(ValueError):
            calculate_procurement_savings(baseline_lookback_days=bad, as_of=AS_OF_FIXED)


def test_26_database_connection_is_strictly_readonly(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)

    with open_readonly_connection(db) as conn:
        query_only = conn.execute("PRAGMA query_only").fetchone()[0]
        assert query_only == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO suppliers (supplier_name) VALUES ('ShouldFail')")

    missing_db = tmp_path / "does_not_exist.db"
    with pytest.raises(FileNotFoundError):
        calculate_procurement_savings(db_path=missing_db, as_of=AS_OF_FIXED)
    assert not missing_db.exists()


def test_27_no_savings_code_or_test_opens_production_database():
    root = Path(__file__).resolve().parent
    for path in (root / "savings" / "reader.py", root / "savings" / "engine.py"):
        source = path.read_text(encoding="utf-8")
        assert "initialize_database(" not in source
        assert "assistant.db" not in source
    test_lines = Path(__file__).read_text(encoding="utf-8").splitlines()
    prod_db_refs = [
        line for line in test_lines
        if "assistant.db" in line
        and "test_27" not in line
        and "assert " not in line
        and '"assistant.db"' not in line
    ]
    assert prod_db_refs == []
    reader_src = (root / "savings" / "reader.py").read_text(encoding="utf-8")
    assert "mode=ro" in reader_src
    assert "PRAGMA query_only = ON" in reader_src


def test_28_same_timestamp_lower_id_accepted_higher_id_and_later_rejected(tmp_path, monkeypatch):
    """Part B1: Lower ID at same timestamp accepted; higher ID and later timestamp rejected."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup = _insert_supplier(db)
    same_ts = "2026-12-05 10:00:00"

    q_actual = _insert_quotation(db, supplier_id=sup, price_per_kg=75, gst="Included", gst_rate=None, transport=0)
    d_low = _insert_decision(db, quotation_id=q_actual, decided_at=same_ts)

    q_higher = _insert_quotation(db, supplier_id=sup, price_per_kg=90, gst="Included", gst_rate=None, transport=0)
    d_high = _insert_decision(db, quotation_id=q_higher, decided_at=same_ts)

    q_later = _insert_quotation(db, supplier_id=sup, price_per_kg=100, gst="Included", gst_rate=None, transport=0)
    d_later = _insert_decision(db, quotation_id=q_later, decided_at="2026-12-06 10:00:00")

    actual_stub = {
        "decision_id": d_low,
        "quotation_id": q_actual,
        "decided_at_utc": datetime(2026, 12, 5, 10, 0, 0),
        "normalized_material": "mild steel sheet",
        "spec_tokens": frozenset({"2mm"}),
        "unit": "kg",
        "gst_basis": ("included", Decimal("0")),
    }
    higher_same_ts = {
        "decision_id": d_high,
        "quotation_id": q_higher,
        "decided_at_utc": datetime(2026, 12, 5, 10, 0, 0),
        "is_record_eligible": True,
        "record_exclusion_reason": None,
        "payload": actual_stub,
    }
    later_ts = {
        "decision_id": d_later,
        "quotation_id": q_later,
        "decided_at_utc": datetime(2026, 12, 6, 10, 0, 0),
        "is_record_eligible": True,
        "record_exclusion_reason": None,
        "payload": actual_stub,
    }

    assert _evaluate_baseline_candidate(actual_stub, higher_same_ts, datetime(2026, 6, 1, 0, 0, 0)) == (False, None)
    assert _evaluate_baseline_candidate(actual_stub, later_ts, datetime(2026, 6, 1, 0, 0, 0)) == (False, None)

    # Full engine: d_high uses d_low (lower ID at same_ts), d_later uses d_high (earlier timestamp), d_low is first purchase
    res = calculate_procurement_savings(as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 2
    assert res["pairs"][0]["baseline"]["decision_id"] == d_low
    assert res["pairs"][0]["actual"]["decision_id"] == d_high
    assert res["pairs"][1]["baseline"]["decision_id"] == d_high
    assert res["pairs"][1]["actual"]["decision_id"] == d_later


def test_29_decimal_safe_serializer():
    """Part B2: Recursively converts Decimals to fixed-point strings for JSON without Decimal('...')."""

    assert serialize_decimal_safe(Decimal("654.00")) == "654.00"
    assert serialize_decimal_safe(Decimal("0.00")) == "0.00"
    assert serialize_decimal_safe(Decimal("-0.00")) == "0.00"
    assert serialize_decimal_safe(Decimal("-500.00")) == "-500.00"

    sample = {
        "net_saving": Decimal("654.00"),
        "nested": [
            {"rate": Decimal("88.70"), "negative": Decimal("-12.34")},
            (Decimal("0"), True, None, 42, "ok"),
        ],
    }
    serialized = serialize_decimal_safe(sample)
    assert serialized == {
        "net_saving": "654.00",
        "nested": [
            {"rate": "88.70", "negative": "-12.34"},
            ["0", True, None, 42, "ok"],
        ],
    }
    dumped = json.dumps(serialized)
    assert "Decimal(" not in dumped
    assert json.loads(dumped) == serialized


def test_30_first_purchase_used_as_baseline_not_excluded(tmp_path, monkeypatch):
    """Part B3: First qualifying purchase used as baseline is labeled clearly and never counted as excluded."""

    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup One", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup Two", company="Beta Steels")

    q1 = _insert_quotation(db, supplier_id=s1, supplier_label="Alpha Steels", material="Mild Steel Sheet 2mm", price_per_kg=65, gst="Extra", gst_rate=18, transport=1200)
    d1 = _insert_decision(db, quotation_id=q1, decided_at="2026-11-15 10:00:00")

    q2 = _insert_quotation(db, supplier_id=s2, supplier_label="Beta Steels", material="MS Sheet 2mm", price_per_kg=62, gst="Extra", gst_rate=18, transport=900)
    d2 = _insert_decision(db, quotation_id=q2, decided_at="2026-12-08 10:00:00")

    res = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res["eligible_decisions_count"] == 2
    assert res["eligible_pairs_count"] == 1
    assert res["baseline_only_decisions_count"] == 1
    assert res["excluded_records_count"] == 0
    assert res["excluded_details"] == []
    assert res["exclusions_by_reason"] == {}
    assert res["net_saving_display"] == Decimal("654.00")

    by_id = {item["decision_id"]: item for item in res["eligible_decisions"]}
    assert by_id[d1]["classification_label"] == LABEL_FIRST_RECORDED_BASELINE
    assert by_id[d1]["classification_label"] == "first recorded purchase of this material, used as baseline"
    assert by_id[d1]["eligible_as_baseline"] is True
    assert by_id[d1]["eligible_as_actual"] is True
    assert by_id[d1]["has_prior_baseline"] is False
    assert by_id[d1]["used_as_baseline"] is True

    assert by_id[d2]["classification_label"] == LABEL_PAIRED_ACTUAL
    assert by_id[d2]["has_prior_baseline"] is True
    assert by_id[d2]["used_as_baseline"] is False


def test_31_multiple_materials_first_purchases_classified_per_material_not_unmatched(tmp_path, monkeypatch):
    """Case A: Multiple materials with first + actual purchases are baseline-only per material, never unmatched."""

    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup A", company="Alpha Steels")
    s2 = _insert_supplier(db, name="Sup B", company="Beta Alloys")

    materials = [
        ("Mild Steel Sheet 2mm", "80", "72"),
        ("Copper Busbar 5mm", "520", "500"),
        ("Aluminium Plate 3mm", "240", "225"),
        ("Stainless Steel 304 10mm", "190", "180"),
        ("Brass Bar 8mm", "410", "395"),
    ]
    first_ids = []
    for idx, (mat, base_rate, actual_rate) in enumerate(materials, start=1):
        q_first = _insert_quotation(
            db,
            supplier_id=s1,
            supplier_label="Alpha Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=base_rate,
            gst="Included",
            gst_rate=None,
            transport=0,
        )
        first_ids.append(
            _insert_decision(db, quotation_id=q_first, decided_at=f"2026-11-{10 + idx:02d} 10:00:00")
        )
        q_next = _insert_quotation(
            db,
            supplier_id=s2,
            supplier_label="Beta Alloys",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=actual_rate,
            gst="Included",
            gst_rate=None,
            transport=0,
        )
        _insert_decision(db, quotation_id=q_next, decided_at=f"2026-12-{idx:02d} 10:00:00")

    res = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 5
    assert res["baseline_only_decisions_count"] == 5
    assert res["informational_decisions_count"] == 0
    assert res["excluded_records_count"] == 0
    assert res["exclusions_by_reason"] == {}
    assert [item["decision_id"] for item in res["baseline_only_decisions"]] == first_ids
    for item in res["baseline_only_decisions"]:
        assert item["classification"] == "BASELINE_ONLY"
        assert item["classification_label"] == "first recorded purchase of this material, used as baseline"


def test_32_first_purchases_not_used_as_baseline_are_informational_while_empty_specs_excluded(tmp_path, monkeypatch):
    """Case B & Case C: Standalone first purchases are informational; empty specs remain excluded."""

    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup A", company="Alpha Steels")

    # 3 distinct materials with valid specs, each purchased once (Case B)
    info_ids = []
    for idx, mat in enumerate(["Copper Strip 2mm", "Brass Rod 6mm", "MS Angle 4mm"], start=1):
        q = _insert_quotation(
            db,
            supplier_id=s1,
            supplier_label="Alpha Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=100,
            gst="Included",
            gst_rate=None,
            transport=0,
        )
        info_ids.append(_insert_decision(db, quotation_id=q, decided_at=f"2026-12-0{idx} 10:00:00"))

    # 1 quotation with empty specification tokens (Case C)
    q_empty = _insert_quotation(
        db,
        supplier_id=s1,
        supplier_label="Alpha Steels",
        material="Mild Steel Sheet",
        original_message="Mild Steel Sheet 100 kg",
        price_per_kg=70,
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    d_empty = _insert_decision(db, quotation_id=q_empty, decided_at="2026-12-05 10:00:00")

    res = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 0
    assert res["baseline_only_decisions_count"] == 0
    assert res["informational_decisions_count"] == 3
    assert [item["decision_id"] for item in res["informational_decisions"]] == info_ids
    for item in res["informational_decisions"]:
        assert item["classification"] == "INFORMATIONAL"
        assert item["classification_label"] == "first purchase, nothing to compare yet"

    assert res["excluded_records_count"] == 1
    assert res["exclusions_by_reason"] == {REASON_UNMATCHED_MATERIAL_OR_SPECS: 1}
    assert res["excluded_details"][0]["decision_id"] == d_empty


def test_33_gst_mismatch_and_lookback_unaffected_by_unrelated_materials(tmp_path, monkeypatch):
    """Unrelated older materials never cause false lookback/material exclusions on a new material."""

    db = _init_temp_db(tmp_path, monkeypatch)
    s1 = _insert_supplier(db, name="Sup A", company="Alpha Steels")

    # Old unrelated purchase outside lookback (> 180d ago)
    q_old_other = _insert_quotation(
        db,
        supplier_id=s1,
        material="Brass Plate 4mm",
        original_message="Brass Plate 4mm 100 kg",
        price_per_kg=300,
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    _insert_decision(db, quotation_id=q_old_other, decided_at="2026-01-10 10:00:00")

    # Valid new material paired properly within window
    q_c1 = _insert_quotation(
        db,
        supplier_id=s1,
        material="Copper Tube 12mm",
        original_message="Copper Tube 12mm 100 kg",
        price_per_kg=600,
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    _insert_decision(db, quotation_id=q_c1, decided_at="2026-12-01 10:00:00")

    q_c2 = _insert_quotation(
        db,
        supplier_id=s1,
        material="Copper Tube 12mm",
        original_message="Copper Tube 12mm 100 kg",
        price_per_kg=580,
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    _insert_decision(db, quotation_id=q_c2, decided_at="2026-12-08 10:00:00")

    # Standalone brand-new material (Case B) must NOT get outside_lookback_window from Brass Plate!
    q_solo = _insert_quotation(
        db,
        supplier_id=s1,
        material="SS Rod 6mm",
        original_message="SS Rod 6mm 100 kg",
        price_per_kg=200,
        gst="Included",
        gst_rate=None,
        transport=0,
    )
    _insert_decision(db, quotation_id=q_solo, decided_at="2026-12-09 10:00:00")

    res = calculate_procurement_savings(reporting_period_days=30, baseline_lookback_days=180, as_of=AS_OF_FIXED)
    assert res["eligible_pairs_count"] == 1
    assert res["baseline_only_decisions_count"] == 1
    assert res["informational_decisions_count"] == 1
    assert res["excluded_records_count"] == 0
    assert res["exclusions_by_reason"] == {}
