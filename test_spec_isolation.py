"""Isolated regression tests for supplier vs. RFQ specification isolation.

All tests use temporary SQLite databases under ``tmp_path``.
Production ``assistant.db`` is never opened, read, or modified.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import approval_service
import bot
import cost_service
import database
import quotation_service
import rfq_service
import savings
import supplier_service


OWNER_ID = 999401


def _init_temp_db(tmp_path, monkeypatch, name="spec_isolation.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_ID))
    database.initialize_database()
    return db_file


def _make_update(chat_id, text="", *, user_id=None, chat_type="private"):
    resolved_user_id = chat_id if user_id is None else user_id
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(id=resolved_user_id, is_bot=False),
        message=SimpleNamespace(chat_id=chat_id, text=text, reply_text=AsyncMock()),
    )


def _make_context(args=None):
    return SimpleNamespace(
        args=list(args or []),
        user_data={},
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


def _setup_rfq_and_supplier(
    *,
    sup_name="FactoryMate Test Supplies",
    company="FactoryMate Test Supplies",
    phone="+919800001001",
    chat_id=630001,
    rfq_material="Mild Steel Sheet",
    rfq_specs="2 mm thickness, IS 2062 grade",
):
    sup_id = supplier_service.register_supplier(sup_name, company, phone, telegram_chat_id=chat_id)
    supplier_service.record_supplier_opt_in(chat_id)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, rfq_material, "200 KG", rfq_specs, "2026-12-21")
    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, lambda _c, _t: None))
    return sup_id, rfq


def test_01_q16_photo_18gauge_linked_to_2mm_is2062_rfq_keeps_specs_separate_and_flags_review(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    q16_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: | Material: Mild Steel Sheet (CR Sheet, 18 gauge) | Quantity: 100.0 kg | Price: Rs 65.0/kg | GST: Extra (18.0%) | Transport: 500.0",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="Q16_PHOTO_UNIQ",
    )

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet", specifications="18 gauge")
    assert len(ranked) == 1
    item = ranked[0]
    assert item["quotation_id"] == q16_id
    assert item["specifications"] == "18gauge"
    assert item["supplier_specifications"] == "18gauge"
    assert item["rfq_id"] == rfq["id"]
    assert item["rfq_specifications"] == "2 mm thickness, IS 2062 grade"
    assert item["spec_compatibility_status"] == "UNVERIFIED"
    assert "requires owner review" in item["spec_compatibility_note"]
    assert "18gauge" in item["spec_compatibility_note"]
    assert "2mm" in item["spec_compatibility_note"]
    assert "is2062" in item["spec_compatibility_note"]
    assert item["estimated_total"] == 8170.0
    assert item["effective_cost_per_kg"] == 81.7

    upd = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(upd, _make_context(args=["Mild", "Steel", "Sheet", "18", "gauge"])))
    reply = upd.message.reply_text.call_args[0][0]
    assert "Source: Photo quotation (AI-extracted, supplier-confirmed)" in reply
    assert "Specs: 18gauge" in reply
    assert "18gauge, 2mm, is2062" not in reply
    assert f"RFQ #{rfq['id']} Required Specs: 2 mm thickness, IS 2062 grade" in reply
    assert "Spec Review: Compatibility unverified — requires owner review" in reply


def test_02_q15_empty_spec_quote_linked_to_rfq_remains_visible_unverified_without_inheriting_rfq_specs(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    q15_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet, 100 kg, ₹65 per kg, GST extra 18%, transport ₹1200, delivery 5 days.",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="telegram",
        rfq_id=rfq["id"],
    )

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert len(ranked) == 1
    item = ranked[0]
    assert item["quotation_id"] == q15_id
    assert item["specifications"] is None
    assert item["supplier_specifications"] is None
    assert item["rfq_specifications"] == "2 mm thickness, IS 2062 grade"
    assert item["spec_compatibility_status"] == "UNVERIFIED"
    assert item["estimated_total"] == 8870.0
    assert item["effective_cost_per_kg"] == 88.7

    upd = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(upd, _make_context(args=["Mild", "Steel", "Sheet"])))
    reply = upd.message.reply_text.call_args[0][0]
    assert "Specs: Not specified by supplier" in reply
    assert "Specs: 2mm" not in reply
    assert "is2062" not in reply or f"RFQ #{rfq['id']} Required Specs" in reply
    assert f"RFQ #{rfq['id']} Required Specs: 2 mm thickness, IS 2062 grade" in reply
    assert "Spec Review: Compatibility unverified — requires owner review" in reply


def test_03_unfiltered_compare_keeps_q15_and_q16_visible_ranked_and_preserves_explicit_2mm_vs_3mm_block(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    q15_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet, 100 kg, Rs 65/kg, GST extra 18%, transport 1200",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        rfq_id=rfq["id"],
    )
    q16_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge), 100 kg, Rs 65/kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="Q16_MIXED_UNIQ",
    )

    # Both Q16 and Q15 remain visible and ranked accurately by effective_cost_per_kg ascending
    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert [r["quotation_id"] for r in ranked] == [q16_id, q15_id]
    assert ranked[0]["specifications"] == "18gauge"
    assert ranked[1]["specifications"] is None
    assert all(r["spec_compatibility_status"] == "UNVERIFIED" for r in ranked)

    upd = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(upd, _make_context(args=["Mild", "Steel", "Sheet"])))
    reply = upd.message.reply_text.call_args[0][0]
    assert "with and without supplier-stated specifications" in reply
    assert "Specs: 18gauge" in reply
    assert "Specs: Not specified by supplier" in reply

    # Explicit conflicting supplier specs (3mm vs 18gauge) still block using supplier-only tokens
    sup2 = supplier_service.register_supplier("Beta", "Beta Steels", "+919800001002", telegram_chat_id=630002)
    quotation_service.save_quotation(
        supplier="Beta Steels",
        material="Mild Steel Sheet 3mm",
        quantity_kg=100,
        price_per_kg=60,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 3mm, 100 kg, Rs 60/kg, GST included",
        supplier_id=sup2,
        telegram_chat_id=630002,
    )
    with pytest.raises(ValueError, match="Incompatible grades or specifications") as exc_info:
        cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert "18gauge" in str(exc_info.value)
    assert "3mm" in str(exc_info.value)
    assert "2mm" not in str(exc_info.value)
    assert "is2062" not in str(exc_info.value)


def test_04_exact_matching_supplier_and_rfq_specs_marked_matched(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet 2mm IS2062",
        quantity_kg=100,
        price_per_kg=64,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Mild Steel Sheet 2mm IS2062, 100 kg, Rs 64/kg, GST extra 18%, transport 500",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        rfq_id=rfq["id"],
    )

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert len(ranked) == 1
    assert ranked[0]["specifications"] == "2mm, is2062"
    assert ranked[0]["spec_compatibility_status"] == "MATCHED"
    assert ranked[0]["spec_compatibility_note"] is None


def test_05_propose_and_pending_surface_unverified_review_warning_and_preserve_no_rfq_typed_output(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    q16_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: | Material: Mild Steel Sheet (CR Sheet, 18 gauge) | delivery in 3 days",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="Q16_PROP_UNIQ",
    )

    u_prop = _make_update(OWNER_ID)
    asyncio.run(bot.propose_command(u_prop, _make_context(args=[str(q16_id)])))
    prop_reply = u_prop.message.reply_text.call_args[0][0]
    assert "Source: Photo quotation (AI-extracted, supplier-confirmed)" in prop_reply
    assert "Supplier Specs: 18gauge" in prop_reply
    assert f"RFQ #{rfq['id']} Required Specs: 2 mm thickness, IS 2062 grade" in prop_reply
    assert "Spec Review: Compatibility unverified — requires owner review" in prop_reply

    u_pend = _make_update(OWNER_ID)
    asyncio.run(bot.pending_decisions_command(u_pend, _make_context()))
    pend_reply = u_pend.message.reply_text.call_args[0][0]
    assert "Supplier Specs: 18gauge" in pend_reply
    assert "Spec Review: Compatibility unverified — requires owner review" in pend_reply

    # Owner approval gate still records APPROVED as before
    decision = approval_service.record_owner_decision(1, OWNER_ID, "APPROVED")
    assert decision["decision_status"] == "APPROVED"

    # Typed quotation with no RFQ retains clean output without Spec Review lines
    q_typed = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 2mm, 100 kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
    )
    u_prop_t = _make_update(OWNER_ID)
    asyncio.run(bot.propose_command(u_prop_t, _make_context(args=[str(q_typed)])))
    typed_reply = u_prop_t.message.reply_text.call_args[0][0]
    assert "Spec Review:" not in typed_reply
    assert "Source:" not in typed_reply


def test_06_savings_reports_exclude_rfq_backfill_and_never_pair_18gauge_with_2mm(tmp_path, monkeypatch):
    db_file = _init_temp_db(tmp_path, monkeypatch)

    sup1, rfq = _setup_rfq_and_supplier(
        sup_name="Alpha", company="Alpha Steels", phone="+919800001011", chat_id=630011,
        rfq_material="Mild Steel Sheet", rfq_specs="2 mm thickness, IS 2062 grade",
    )
    sup2 = supplier_service.register_supplier("Beta", "Beta Steels", "+919800001012", telegram_chat_id=630012)
    supplier_service.record_supplier_opt_in(630012)
    with database.get_connection() as conn:
        conn.execute(
            "INSERT INTO rfq_deliveries (rfq_id, supplier_id, supplier_name, telegram_chat_id, delivery_status) "
            "VALUES (?, ?, 'Beta Steels', 630012, 'SENT')",
            (rfq["id"], sup2),
        )
        conn.commit()

    # Case A: Q15-like quote (empty supplier specs, rfq_id=1) vs explicit 2mm IS2062 quote
    # Plus Case B: Q16-like quote (18gauge, rfq_id=1) vs explicit 2mm IS2062 quote
    q_empty = quotation_service.save_quotation(
        supplier="Alpha Steels",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=72,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 100 kg Rs 72 GST included",
        supplier_id=sup1,
        telegram_chat_id=630011,
        rfq_id=rfq["id"],
    )
    q_18g = quotation_service.save_quotation(
        supplier="Alpha Steels",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Included",
        transport=0,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge) 100 kg Rs 65",
        supplier_id=sup1,
        telegram_chat_id=630011,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="S_18G_UNIQ",
    )
    q_2mm = quotation_service.save_quotation(
        supplier="Beta Steels",
        material="Mild Steel Sheet 2mm IS2062",
        quantity_kg=100,
        price_per_kg=60,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 2mm IS2062 100 kg Rs 60 GST included",
        supplier_id=sup2,
        telegram_chat_id=630012,
        rfq_id=rfq["id"],
    )

    # Approve both historical baseline (q_empty at 72/kg) and later actual (q_2mm at 60/kg),
    # and check neither quote_spread nor procurement_savings falsely pairs them via RFQ #1 specs
    now = datetime.now(timezone.utc)
    t_old = (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
    t_new = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "INSERT INTO purchase_decisions (quotation_id, rfq_id, decision_status, owner_telegram_id, decided_at) VALUES (?, ?, 'APPROVED', ?, ?)",
            (q_empty, rfq["id"], OWNER_ID, t_old),
        )
        conn.execute(
            "INSERT INTO purchase_decisions (quotation_id, rfq_id, decision_status, owner_telegram_id, decided_at) VALUES (?, ?, 'APPROVED', ?, ?)",
            (q_2mm, rfq["id"], OWNER_ID, t_new),
        )
        conn.commit()

    rep = savings.get_savings_report_data(db_path=db_file, reporting_period_days=30, baseline_lookback_days=180)
    assert rep["quote_spread"]["status"] == "NOT_ENOUGH_HISTORY"
    assert rep["quote_spread"]["qualifying_groups_count"] == 0
    assert rep["procurement_savings"]["status"] == "NOT_ENOUGH_HISTORY"

    # Also verify q_18g vs q_2mm never pairs in quote_spread or repeat-purchase savings
    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE purchase_decisions SET quotation_id = ? WHERE quotation_id = ?", (q_18g, q_empty))
        conn.commit()
    rep_18g = savings.get_savings_report_data(db_path=db_file, reporting_period_days=30, baseline_lookback_days=180)
    assert rep_18g["quote_spread"]["status"] == "NOT_ENOUGH_HISTORY"
    assert rep_18g["procurement_savings"]["status"] == "NOT_ENOUGH_HISTORY"

    # Positive control: two genuine supplier-confirmed 18gauge quotes pair accurately with Decimal math
    quotation_service.save_quotation(
        supplier="Beta Steels",
        material="Mild Steel Sheet 18 gauge",
        quantity_kg=100,
        price_per_kg=70,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 18 gauge 100 kg Rs 70",
        supplier_id=sup2,
        telegram_chat_id=630012,
        rfq_id=rfq["id"],
    )
    rep_pair = savings.get_savings_report_data(db_path=db_file, reporting_period_days=30, baseline_lookback_days=180)
    assert rep_pair["quote_spread"]["status"] == "OK"
    grp = rep_pair["quote_spread"]["groups"][0]
    assert grp["min_landed_rate_per_kg_display"] == Decimal("65.00")
    assert grp["max_landed_rate_per_kg_display"] == Decimal("70.00")
    assert grp["spread_per_kg_display"] == Decimal("5.00")


def test_07_rfq_linkage_and_all_channels_preserved_with_review_warning(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)

    sup_id, rfq = _setup_rfq_and_supplier()

    # Typed text quote with differing spec still links to rfq #1 and shows Spec Review note
    upd_text = _make_update(630001, "Mild Steel Sheet 18 gauge, 100 kg, Rs 65/kg, GST included, transport 0")
    asyncio.run(bot.on_text(upd_text, _make_context()))
    text_reply = upd_text.message.reply_text.call_args[0][0]
    assert f"Linked RFQ: #{rfq['id']}" in text_reply
    assert "Spec Review: Compatibility unverified — requires owner review" in text_reply

    # Photo YES confirmation flow preserves linkage + warning
    monkeypatch.setattr(
        bot,
        "extract_photo_with_gemini",
        lambda _p: {
            "supplier_name": "FactoryMate Test Supplies",
            "material": "Mild Steel Sheet (CR Sheet, 18 gauge)",
            "quantity": 100,
            "unit": "kg",
            "price_per_unit": 65,
            "gst_status": "Extra",
            "gst_rate": 18,
            "transport": 500,
            "uncertain_fields": [],
        },
    )

    async def dl_photo(target_path):
        from pathlib import Path
        Path(target_path).parent.mkdir(parents=True, exist_ok=True)
        Path(target_path).write_bytes(b"jpg-bytes")

    photo_ctx = _make_context()
    photo_upd = SimpleNamespace(
        effective_chat=SimpleNamespace(id=630001, type="private"),
        effective_user=SimpleNamespace(id=630001, is_bot=False),
        message=SimpleNamespace(
            chat_id=630001,
            message_id=950,
            photo=[SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(download_to_drive=dl_photo)), file_unique_id="P_LINK_07")],
            caption=None,
            reply_text=AsyncMock(),
        ),
    )
    asyncio.run(bot.on_photo(photo_upd, photo_ctx))
    u_yes = _make_update(630001, "YES")
    asyncio.run(bot.on_text(u_yes, photo_ctx))
    yes_reply = u_yes.message.reply_text.call_args[0][0]
    assert f"Linked RFQ: #{rfq['id']}" in yes_reply
    assert "Spec Review: Compatibility unverified — requires owner review" in yes_reply

    # WhatsApp save_quotation preserved cleanly
    wa_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Included",
        transport=0,
        supplier_id=sup_id,
        source_channel="whatsapp",
        sender_id="919800001001",
        source_message_id="wamid.spec.07",
        rfq_id=rfq["id"],
    )
    assert quotation_service.get_quotation_by_id(wa_id)["source_channel"] == "whatsapp"


def test_08_approve_flow_surfaces_unverified_warning_before_approval_and_preserves_owner_authority(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()

    q16_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge)",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="Q16_APPROVE_UNIQ",
    )
    q15_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet, 100 kg, Rs 65/kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="telegram",
        rfq_id=rfq["id"],
    )

    d1 = approval_service.create_purchase_proposal(quotation_id=q16_id, proposed_by_chat_id=OWNER_ID)
    d2 = approval_service.create_purchase_proposal(quotation_id=q15_id, proposed_by_chat_id=OWNER_ID)
    assert d1["spec_compatibility_status"] == "UNVERIFIED"
    assert d2["spec_compatibility_status"] == "UNVERIFIED"

    owner_ctx = _make_context()

    # Step 1: First /approve surfaces UNVERIFIED warning immediately before approval and leaves PENDING
    u1 = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u1, SimpleNamespace(args=[str(d1["id"]), "Urgent", "override"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    warn1 = u1.message.reply_text.call_args[0][0]
    assert f"SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL (Decision #{d1['id']})" in warn1
    assert "Supplier Specs: 18gauge" in warn1
    assert f"RFQ #{rfq['id']} Required Specs: 2 mm thickness, IS 2062 grade" in warn1
    assert "Spec Review: Compatibility unverified — requires owner review" in warn1
    assert approval_service.get_decision_by_id(d1["id"])["decision_status"] == "PENDING"

    # Step 2: CANCEL aborts without deciding
    u_cancel = _make_update(OWNER_ID, "CANCEL")
    asyncio.run(bot.on_text(u_cancel, owner_ctx))
    assert f"Approval cancelled. Decision #{d1['id']} remains PENDING." in u_cancel.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d1["id"])["decision_status"] == "PENDING"

    # Step 3: Non-owner CONFIRM never triggers owner confirmation
    u_rearm = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u_rearm, SimpleNamespace(args=[str(d1["id"]), "Urgent", "override"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    u_stranger = _make_update(630001, "CONFIRM")
    asyncio.run(bot.on_text(u_stranger, SimpleNamespace(args=[], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert approval_service.get_decision_by_id(d1["id"])["decision_status"] == "PENDING"

    # Step 4: Owner replies CONFIRM -> owner retains full authority to approve anyway with notes preserved
    u_confirm = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_confirm, owner_ctx))
    app1_reply = u_confirm.message.reply_text.call_args[0][0]
    assert f"PURCHASE DECISION APPROVED (Decision #{d1['id']})" in app1_reply
    assert f"RFQ ID: {rfq['id']}" in app1_reply
    saved_d1 = approval_service.get_decision_by_id(d1["id"])
    assert saved_d1["decision_status"] == "APPROVED"
    assert saved_d1["decision_notes"] == "Urgent override"

    # Step 5: Alternative explicit confirmation via `/approve <id> confirm` (only after warning was shown)
    u2_direct_confirm = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_direct_confirm, SimpleNamespace(args=[str(d2["id"]), "confirm"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    # Must show warning first if pending_unverified_approve wasn't shown for d2 yet
    assert "SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL" in u2_direct_confirm.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "PENDING"

    u2_exec = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_exec, SimpleNamespace(args=[str(d2["id"]), "confirm"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert f"PURCHASE DECISION APPROVED (Decision #{d2['id']})" in u2_exec.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "APPROVED"

    # Step 6: Ordinary RFQ-less decision still approves in a single `/approve <id>` call
    q_plain = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 2mm 100 kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
    )
    d3 = approval_service.create_purchase_proposal(quotation_id=q_plain, proposed_by_chat_id=OWNER_ID)
    u3 = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u3, SimpleNamespace(args=[str(d3["id"])], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert f"PURCHASE DECISION APPROVED (Decision #{d3['id']})" in u3.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d3["id"])["decision_status"] == "APPROVED"


def test_09_compare_mixed_specified_and_unspecified_without_rfq(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    s1 = supplier_service.register_supplier("Alpha", "Alpha Steels", "+919800002011", telegram_chat_id=640011)
    s2 = supplier_service.register_supplier("Beta", "Beta Steels", "+919800002012", telegram_chat_id=640012)

    q_spec = quotation_service.save_quotation(
        supplier="Alpha Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Included",
        transport=500,
        original_message="Mild Steel Sheet 2mm 100 kg Rs 65/kg GST included transport 500",
        supplier_id=s1,
        telegram_chat_id=640011,
    )
    q_nospec = quotation_service.save_quotation(
        supplier="Beta Steels",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Included",
        transport=500,
        original_message="Mild Steel Sheet 100 kg Rs 62/kg GST included transport 500",
        supplier_id=s2,
        telegram_chat_id=640012,
    )

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert [r["quotation_id"] for r in ranked] == [q_nospec, q_spec]
    assert ranked[0]["specifications"] is None
    assert ranked[1]["specifications"] == "2mm"
    assert all(r["rfq_id"] is None for r in ranked)
    assert all(r["spec_compatibility_status"] == "NOT_APPLICABLE" for r in ranked)

    upd = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(upd, _make_context(args=["Mild", "Steel", "Sheet"])))
    reply = upd.message.reply_text.call_args[0][0]
    assert "Note: Results include quotations with and without supplier-stated specifications; verify compatibility before approving." in reply
    assert "Specs: Not specified by supplier" in reply
    assert "Specs: 2mm" in reply
    assert "RFQ #" not in reply
    assert "Spec Review:" not in reply


def test_10_byte_for_byte_parity_for_ordinary_rfq_less_typed_quotations_in_compare_and_pending(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    s1 = supplier_service.register_supplier("Alpha", "Alpha Steels", "+919800003011", telegram_chat_id=650011)
    s2 = supplier_service.register_supplier("Beta", "Beta Steels", "+919800003012", telegram_chat_id=650012)

    q1 = quotation_service.save_quotation(
        supplier="Alpha Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet 2mm 100 kg Rs 65/kg GST extra 18% transport 1200 delivery 5 days payment 30 days",
        supplier_id=s1,
        telegram_chat_id=650011,
    )
    q2 = quotation_service.save_quotation(
        supplier="Beta Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="Mild Steel Sheet 2mm 100 kg Rs 62/kg GST extra 18% transport 900",
        supplier_id=s2,
        telegram_chat_id=650012,
    )

    u_cmp = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(u_cmp, _make_context(args=["Mild", "Steel", "Sheet"])))
    actual_compare = u_cmp.message.reply_text.call_args[0][0]
    expected_compare = "\n".join([
        "LANDED COST COMPARISON: Mild Steel Sheet",
        "Ranked by effective cost per kg ascending (total cost tie-breaker).",
        "",
        f"Rank 1: Beta (Quote #{q2})",
        "  Quantity: 100.0 kg | Rate: ₹62.0/kg",
        "  Specs: 2mm",
        "  Material Cost: ₹6200.0",
        "  GST (Extra / Calculated): ₹1116.0",
        "  Transport: ₹900.0",
        "  Total Cost: ₹8216.0",
        "  Effective Cost/kg: ₹82.16/kg",
        "",
        f"Rank 2: Alpha (Quote #{q1})",
        "  Quantity: 100.0 kg | Rate: ₹65.0/kg",
        "  Specs: 2mm",
        "  Material Cost: ₹6500.0",
        "  GST (Extra / Calculated): ₹1170.0",
        "  Transport: ₹1200.0",
        "  Total Cost: ₹8870.0",
        "  Effective Cost/kg: ₹88.7/kg",
        "",
        "Use /propose <quotation_id> to submit a quotation for owner approval.",
    ])
    assert actual_compare == expected_compare

    # Unspecified ordinary RFQ-less quotes also retain exact pre-fix layout
    q_plain = quotation_service.save_quotation(
        supplier="Alpha Steels",
        material="Aluminum Rod",
        quantity_kg=50,
        price_per_kg=200,
        gst="Included",
        transport=0,
        original_message="Aluminum Rod 50 kg Rs 200/kg",
        supplier_id=s1,
        telegram_chat_id=650011,
    )
    u_cmp_plain = _make_update(OWNER_ID)
    asyncio.run(bot.compare_command(u_cmp_plain, _make_context(args=["Aluminum", "Rod"])))
    expected_plain_compare = "\n".join([
        "LANDED COST COMPARISON: Aluminum Rod",
        "Ranked by effective cost per kg ascending (total cost tie-breaker).",
        "",
        f"Rank 1: Alpha (Quote #{q_plain})",
        "  Quantity: 50.0 kg | Rate: ₹200.0/kg",
        "  Material Cost: ₹10000.0",
        "  GST (Included / Included in price): ₹0.0",
        "  Transport: ₹0.0",
        "  Total Cost: ₹10000.0",
        "  Effective Cost/kg: ₹200.0/kg",
        "",
        "Use /propose <quotation_id> to submit a quotation for owner approval.",
    ])
    assert u_cmp_plain.message.reply_text.call_args[0][0] == expected_plain_compare

    decision = approval_service.create_purchase_proposal(quotation_id=q1, proposed_by_chat_id=OWNER_ID)
    u_pend = _make_update(OWNER_ID)
    asyncio.run(bot.pending_decisions_command(u_pend, _make_context()))
    actual_pending = u_pend.message.reply_text.call_args[0][0]
    expected_pending = "\n".join([
        "PENDING OWNER DECISIONS",
        "",
        f"Decision #{decision['id']} (Quote #{q1})",
        "  Supplier: Alpha Steels | Material: Mild Steel Sheet 2mm",
        "  Quantity: 100.0 kg | Total Cost: ₹8870.0 | Effective/kg: ₹88.7",
        f"  Delivery Terms: {decision['delivery_terms']} | Payment Terms: {decision['payment_terms']}",
        "  Reliability: No delivery performance data recorded",
        f"  Commands: /approve {decision['id']} | /reject {decision['id']}",
    ])
    assert actual_pending == expected_pending


def test_11_unverified_approve_expiry_after_15_minutes_refreshes_warning_without_approving(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()
    q16_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge)",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="EXPIRY_11_UNIQ",
    )
    d = approval_service.create_purchase_proposal(quotation_id=q16_id, proposed_by_chat_id=OWNER_ID)

    now_box = {"now": datetime(2026, 12, 12, 9, 0, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(bot, "_utc_now", lambda: now_box["now"])

    owner_ctx = _make_context()
    u1 = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u1, SimpleNamespace(args=[str(d["id"]), "Hold", "for", "review"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert "SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL" in u1.message.reply_text.call_args[0][0]
    assert "expires in 15 minutes" in u1.message.reply_text.call_args[0][0]

    # Advance past 15-minute expiry -> plain CONFIRM does NOT approve and refreshes warning
    now_box["now"] = now_box["now"] + timedelta(minutes=16)
    u_exp1 = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_exp1, owner_ctx))
    exp1_reply = u_exp1.message.reply_text.call_args[0][0]
    assert "expired" in exp1_reply.lower()
    assert "SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL" in exp1_reply
    assert approval_service.get_decision_by_id(d["id"])["decision_status"] == "PENDING"

    # Advance past refreshed expiry -> `/approve <id> confirm` also refuses and refreshes warning
    now_box["now"] = now_box["now"] + timedelta(minutes=16)
    u_exp2 = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u_exp2, SimpleNamespace(args=[str(d["id"]), "confirm"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    exp2_reply = u_exp2.message.reply_text.call_args[0][0]
    assert "expired" in exp2_reply.lower()
    assert "SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL" in exp2_reply
    assert approval_service.get_decision_by_id(d["id"])["decision_status"] == "PENDING"

    # Fresh confirmation within 15 minutes approves with original notes preserved
    now_box["now"] = now_box["now"] + timedelta(minutes=5)
    u_ok = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_ok, owner_ctx))
    assert f"PURCHASE DECISION APPROVED (Decision #{d['id']})" in u_ok.message.reply_text.call_args[0][0]
    saved = approval_service.get_decision_by_id(d["id"])
    assert saved["decision_status"] == "APPROVED"
    assert saved["decision_notes"] == "Hold for review"


def test_12_unverified_approve_changed_rfq_specifications_blocks_stale_confirm_and_rewarns(tmp_path, monkeypatch):
    db_file = _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()
    q1 = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge)",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="RFQ_CHG_12A",
    )
    d1 = approval_service.create_purchase_proposal(quotation_id=q1, proposed_by_chat_id=OWNER_ID)

    owner_ctx = _make_context()
    u_warn = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u_warn, SimpleNamespace(args=[str(d1["id"]), "Keep", "note"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert "RFQ #1 Required Specs: 2 mm thickness, IS 2062 grade" in u_warn.message.reply_text.call_args[0][0]

    # Case A: RFQ specs change from 2mm to 3mm (still UNVERIFIED) -> stale CONFIRM blocked and fresh warning shown
    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE rfqs SET specifications = ? WHERE id = ?", ("3 mm thickness, IS 2062 grade", rfq["id"]))
        conn.commit()

    u_stale = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_stale, owner_ctx))
    stale_reply = u_stale.message.reply_text.call_args[0][0]
    assert "changed" in stale_reply.lower()
    assert f"RFQ #{rfq['id']} Required Specs: 3 mm thickness, IS 2062 grade" in stale_reply
    assert "3mm, is2062" in stale_reply
    assert approval_service.get_decision_by_id(d1["id"])["decision_status"] == "PENDING"

    # Confirming after reviewing updated warning succeeds with notes preserved
    u_ok = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_ok, owner_ctx))
    assert f"PURCHASE DECISION APPROVED (Decision #{d1['id']})" in u_ok.message.reply_text.call_args[0][0]
    saved_d1 = approval_service.get_decision_by_id(d1["id"])
    assert saved_d1["decision_status"] == "APPROVED"
    assert saved_d1["decision_notes"] == "Keep note"

    # Case B: RFQ specs change from UNVERIFIED to MATCHED -> stale `/approve <id> confirm` still must NOT auto-approve silently
    q2 = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=66,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge)",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="RFQ_CHG_12B",
    )
    d2 = approval_service.create_purchase_proposal(quotation_id=q2, proposed_by_chat_id=OWNER_ID)
    u2_warn = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_warn, SimpleNamespace(args=[str(d2["id"])], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert "SPECIFICATION REVIEW REQUIRED BEFORE APPROVAL" in u2_warn.message.reply_text.call_args[0][0]

    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE rfqs SET specifications = ? WHERE id = ?", ("18 gauge", rfq["id"]))
        conn.commit()

    u2_stale = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_stale, SimpleNamespace(args=[str(d2["id"]), "confirm"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    u2_stale_reply = u2_stale.message.reply_text.call_args[0][0]
    assert "changed" in u2_stale_reply.lower()
    assert "MATCHED" in u2_stale_reply
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "PENDING"

    # Fresh `/approve 2` now proceeds cleanly as MATCHED
    u2_final = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_final, SimpleNamespace(args=[str(d2["id"])], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert f"PURCHASE DECISION APPROVED (Decision #{d2['id']})" in u2_final.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "APPROVED"


def test_13_unverified_approve_changed_supplier_specifications_or_cost_blocks_stale_confirm_and_rewarns(tmp_path, monkeypatch):
    db_file = _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()
    q15_id = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=1200,
        original_message="Mild Steel Sheet, 100 kg, Rs 65/kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="telegram",
        rfq_id=rfq["id"],
    )
    d = approval_service.create_purchase_proposal(quotation_id=q15_id, proposed_by_chat_id=OWNER_ID)

    owner_ctx = _make_context()
    u_warn = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u_warn, SimpleNamespace(args=[str(d["id"])], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    warn_reply = u_warn.message.reply_text.call_args[0][0]
    assert "Supplier Specs: Not specified by supplier" in warn_reply
    assert "Total Cost: ₹8870.0" in warn_reply

    # Underlying quotation changes supplier specs & rate before owner confirms
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "UPDATE quotations SET material = ?, price_per_kg = ?, original_message = ? WHERE id = ?",
            ("Mild Steel Sheet 3mm", 70.0, "Mild Steel Sheet 3mm, 100 kg, Rs 70/kg", q15_id),
        )
        conn.commit()

    u_stale = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u_stale, SimpleNamespace(args=[str(d["id"]), "confirm"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    stale_reply = u_stale.message.reply_text.call_args[0][0]
    assert "changed" in stale_reply.lower()
    assert "Supplier Specs: 3mm" in stale_reply
    assert "Total Cost: ₹9460.0" in stale_reply
    assert approval_service.get_decision_by_id(d["id"])["decision_status"] == "PENDING"

    # Re-confirming against refreshed warning succeeds
    u_ok = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u_ok, owner_ctx))
    assert f"PURCHASE DECISION APPROVED (Decision #{d['id']})" in u_ok.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d["id"])["decision_status"] == "APPROVED"


def test_14_unverified_approve_unchanged_within_15_minutes_approves_normally(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    sup_id, rfq = _setup_rfq_and_supplier()
    q1 = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet (CR Sheet, 18 gauge)",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Confirmed photo quotation: Mild Steel Sheet (CR Sheet, 18 gauge)",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        source_channel="photo",
        rfq_id=rfq["id"],
        media_file_unique_id="VALID_14_A",
    )
    q2 = quotation_service.save_quotation(
        supplier="FactoryMate Test Supplies",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=66,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 100 kg Rs 66/kg",
        supplier_id=sup_id,
        telegram_chat_id=630001,
        rfq_id=rfq["id"],
    )
    d1 = approval_service.create_purchase_proposal(quotation_id=q1, proposed_by_chat_id=OWNER_ID)
    d2 = approval_service.create_purchase_proposal(quotation_id=q2, proposed_by_chat_id=OWNER_ID)

    t0 = datetime(2026, 12, 12, 9, 0, 0, tzinfo=timezone.utc)
    now_box = {"now": t0}
    monkeypatch.setattr(bot, "_utc_now", lambda: now_box["now"])

    owner_ctx = _make_context()

    # Path A: CONFIRM at +14 minutes with unchanged details succeeds
    u1_warn = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u1_warn, SimpleNamespace(args=[str(d1["id"]), "Note", "A"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    now_box["now"] = t0 + timedelta(minutes=14)
    u1_ok = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u1_ok, owner_ctx))
    assert f"PURCHASE DECISION APPROVED (Decision #{d1['id']})" in u1_ok.message.reply_text.call_args[0][0]
    assert approval_service.get_decision_by_id(d1["id"])["decision_notes"] == "Note A"

    # Path B: `/approve <id> confirm` after `/reject` cannot approve and pending state is cleared
    u2_warn = _make_update(OWNER_ID)
    asyncio.run(bot.approve_command(u2_warn, SimpleNamespace(args=[str(d2["id"])], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    u2_rej = _make_update(OWNER_ID)
    asyncio.run(bot.reject_command(u2_rej, SimpleNamespace(args=[str(d2["id"]), "Rejected"], user_data=owner_ctx.user_data, bot=owner_ctx.bot)))
    assert "pending_unverified_approve" not in owner_ctx.user_data
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "REJECTED"

    # Late CONFIRM after `/reject` cannot approve
    u2_late = _make_update(OWNER_ID, "CONFIRM")
    asyncio.run(bot.on_text(u2_late, owner_ctx))
    assert approval_service.get_decision_by_id(d2["id"])["decision_status"] == "REJECTED"
