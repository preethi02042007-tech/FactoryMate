import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import approval_service
import bot
import cost_service
import database
import factorymate_api
import price_history
import quotation_service
import quote_parser
import rfq_service
import supplier_service


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Provide an isolated temporary SQLite database without touching assistant.db."""
    db_file = tmp_path / "test_factorymate.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.initialize_database()
    return db_file


def _make_update(chat_id, text="", *, chat_type="private", user_id=None, is_bot=False):
    reply_mock = AsyncMock()
    resolved_user_id = chat_id if user_id is None else user_id
    message = SimpleNamespace(
        chat_id=chat_id,
        text=text,
        message_id=101,
        reply_text=reply_mock,
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(id=resolved_user_id, is_bot=is_bot),
        message=message,
    )


def _make_context(args=None, user_data=None):
    return SimpleNamespace(
        args=args or [],
        user_data={} if user_data is None else user_data,
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


# ============================================================
# 1. AUTO-RFQ TO SUPPLIERS TESTS
# ============================================================


def test_rfq_recipient_filtering_excludes_owner_sample_and_unlinked(isolated_db):
    owner_id = 900001
    other_supplier_tg = 900002

    ravi_id = supplier_service.register_supplier("Ravi", "Ravi Metals", "+919876543210")
    supplier_service.link_telegram_account(ravi_id, owner_id)

    sample_id = supplier_service.register_supplier("SAMPLE Supplier", "SAMPLE Demo", "+919876543211")
    supplier_service.link_telegram_account(sample_id, 900003)

    no_tg_id = supplier_service.register_supplier("No Telegram", "Plain Traders", "+919876543212")

    genuine_id = supplier_service.register_supplier("Meera", "Meera Alloys", "+919876543213")
    supplier_service.link_telegram_account(genuine_id, other_supplier_tg)
    supplier_service.record_supplier_opt_in(other_supplier_tg)

    summary = rfq_service.get_eligible_rfq_recipients(owner_telegram_id=owner_id)

    assert len(summary["eligible"]) == 1
    assert summary["eligible"][0]["supplier_id"] == genuine_id
    assert summary["eligible"][0]["telegram_chat_id"] == other_supplier_tg

    excluded_reasons = {item["supplier_id"]: item["reason"] for item in summary["excluded"]}
    assert ravi_id in excluded_reasons
    assert sample_id in excluded_reasons
    assert no_tg_id in excluded_reasons


def test_rfq_preview_and_confirmed_delivery_records_success_and_failure(isolated_db):
    owner_id = 800001
    sup1 = supplier_service.register_supplier("Supplier One", "Alpha Steels", "+919811111111")
    supplier_service.link_telegram_account(sup1, 800002)
    supplier_service.record_supplier_opt_in(800002)
    sup2 = supplier_service.register_supplier("Supplier Two", "Beta Steels", "+919822222222")
    supplier_service.link_telegram_account(sup2, 800003)
    supplier_service.record_supplier_opt_in(800003)

    rfq = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Mild Steel Sheet",
        quantity="250 kg",
        specifications="2mm IS2062",
        required_by_date="2026-12-20",
    )
    assert rfq["status"] == "DRAFT"

    recipients = rfq_service.get_eligible_rfq_recipients(owner_id)
    preview = rfq_service.format_rfq_preview(rfq, recipients)
    assert "RFQ PREVIEW" in preview
    assert "Alpha Steels" in preview
    assert "Beta Steels" in preview
    assert rfq_service.get_rfq_deliveries(rfq["id"]) == []

    # Non-owner cannot send
    with pytest.raises(PermissionError):
        asyncio.run(rfq_service.send_rfq(rfq["id"], 999999, AsyncMock()))

    async def fake_send(chat_id, text):
        if chat_id == 800003:
            raise RuntimeError("Simulated Telegram send failure")

    result = asyncio.run(rfq_service.send_rfq(rfq["id"], owner_id, fake_send))
    assert result["status"] == "PARTIAL_FAILURE"
    assert len(result["sent"]) == 1
    assert len(result["failed"]) == 1

    deliveries = rfq_service.get_rfq_deliveries(rfq["id"])
    assert len(deliveries) == 2
    statuses = {d["supplier_name"]: d["delivery_status"] for d in deliveries}
    assert statuses["Alpha Steels"] == "SENT"
    assert statuses["Beta Steels"] == "FAILED"


def test_rfq_when_only_owner_linked_supplier_exists(isolated_db, monkeypatch):
    owner_id = 700001
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    ravi_id = supplier_service.register_supplier("Ravi", "ABC steesl", "+919833333333")
    # Simulate legacy DB state where Ravi was already linked to owner_id before guard existed
    with database.get_connection() as con:
        con.execute("UPDATE suppliers SET telegram_chat_id = ? WHERE id = ?", (owner_id, ravi_id))
        con.commit()

    update = _make_update(owner_id)
    context = _make_context(args=["Mild", "Steel", "|", "100", "kg", "|", "2mm", "|", "2026-12-18"])
    asyncio.run(bot.rfq_command(update, context))

    preview_text = update.message.reply_text.call_args[0][0]
    assert "Cannot send: no eligible registered suppliers" in preview_text

    rfq_id = context.user_data["pending_rfq_id"]
    confirm_update = _make_update(owner_id)
    asyncio.run(bot.confirm_rfq_command(confirm_update, _make_context(args=[str(rfq_id)])))
    confirm_reply = confirm_update.message.reply_text.call_args[0][0]
    assert "Sent: 0" in confirm_reply
    assert context.bot.send_message.await_count == 0
    assert rfq_service.get_rfq_by_id(rfq_id)["status"] == "DRAFT"


def test_rfq_concurrent_confirmations_prevent_duplicate_send(isolated_db):
    owner_id = 700010
    sup_id = supplier_service.register_supplier("Meera", "Meera Alloys", "+919833333334")
    supplier_service.link_telegram_account(sup_id, 700011)
    supplier_service.record_supplier_opt_in(700011)

    rfq = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Mild Steel Sheet",
        quantity="300 kg",
        specifications="2mm",
        required_by_date="2026-12-22",
    )

    sent_calls = []

    async def slow_send(chat_id, text):
        await asyncio.sleep(0.05)
        sent_calls.append(chat_id)

    async def race_two_sends():
        return await asyncio.gather(
            rfq_service.send_rfq(rfq["id"], owner_id, slow_send),
            rfq_service.send_rfq(rfq["id"], owner_id, slow_send),
            return_exceptions=True,
        )

    outcomes = asyncio.run(race_two_sends())
    successes = [o for o in outcomes if isinstance(o, dict)]
    errors = [o for o in outcomes if isinstance(o, Exception)]

    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValueError)
    assert sent_calls == [700011]
    assert len(rfq_service.get_rfq_deliveries(rfq["id"])) == 1
    assert rfq_service.get_rfq_by_id(rfq["id"])["status"] == "SENT"

    # Cancellation after sending is rejected
    with pytest.raises(ValueError):
        rfq_service.cancel_rfq_draft(rfq["id"], owner_id)


def test_rfq_retry_failed_only_and_never_resends_to_sent(isolated_db, monkeypatch):
    owner_id = 700020
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919833333341")
    supplier_service.link_telegram_account(s1, 700021)
    supplier_service.record_supplier_opt_in(700021)
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919833333342")
    supplier_service.link_telegram_account(s2, 700022)
    supplier_service.record_supplier_opt_in(700022)

    rfq = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Mild Steel Sheet",
        quantity="200 kg",
        specifications="2mm",
        required_by_date="2026-12-23",
    )

    initial_calls = []

    async def initial_send(chat_id, text):
        initial_calls.append(chat_id)
        if chat_id == 700022:
            raise RuntimeError("Network timeout")

    res1 = asyncio.run(rfq_service.send_rfq(rfq["id"], owner_id, initial_send))
    assert res1["status"] == "PARTIAL_FAILURE"
    assert initial_calls == [700021, 700022]

    # Non-owner cannot retry
    with pytest.raises(PermissionError):
        asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], 999999, AsyncMock()))

    unauth_update = _make_update(999999)
    asyncio.run(bot.retry_rfq_command(unauth_update, _make_context(args=[str(rfq["id"])])))
    assert "Unauthorized" in unauth_update.message.reply_text.call_args[0][0]

    # Retry that still fails preserves PARTIAL_FAILURE and does NOT touch SENT supplier
    retry_fail_calls = []

    async def fail_again(chat_id, text):
        retry_fail_calls.append(chat_id)
        raise RuntimeError("Still down")

    res2 = asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], owner_id, fail_again))
    assert res2["status"] == "PARTIAL_FAILURE"
    assert retry_fail_calls == [700022]
    assert len(res2["failed"]) == 1
    assert len(res2["sent"]) == 0

    # Successful retry sends ONLY to 700022, never re-sending to 700021
    retry_ok_calls = []

    async def succeed_now(chat_id, text):
        retry_ok_calls.append(chat_id)

    res3 = asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], owner_id, succeed_now))
    assert res3["status"] == "SENT"
    assert retry_ok_calls == [700022]
    assert len(res3["sent"]) == 1
    assert rfq_service.get_rfq_by_id(rfq["id"])["status"] == "SENT"

    # Retrying after all SENT is rejected (duplicate prevention)
    with pytest.raises(ValueError):
        asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], owner_id, succeed_now))


def test_rfq_concurrent_retry_prevents_duplicate_delivery(isolated_db):
    owner_id = 700030
    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919833333343")
    supplier_service.link_telegram_account(s1, 700031)
    supplier_service.record_supplier_opt_in(700031)

    rfq = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Copper",
        quantity="50 kg",
        specifications="Standard",
        required_by_date="2026-12-24",
    )

    async def fail_first(chat_id, text):
        raise RuntimeError("Temporary failure")

    res1 = asyncio.run(rfq_service.send_rfq(rfq["id"], owner_id, fail_first))
    assert res1["status"] == "FAILED"

    retry_calls = []

    async def slow_retry(chat_id, text):
        await asyncio.sleep(0.05)
        retry_calls.append(chat_id)

    async def race_retries():
        return await asyncio.gather(
            rfq_service.retry_failed_rfq_deliveries(rfq["id"], owner_id, slow_retry),
            rfq_service.retry_failed_rfq_deliveries(rfq["id"], owner_id, slow_retry),
            return_exceptions=True,
        )

    outcomes = asyncio.run(race_retries())
    successes = [o for o in outcomes if isinstance(o, dict)]
    errors = [o for o in outcomes if isinstance(o, Exception)]

    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValueError)
    assert retry_calls == [700031]
    assert rfq_service.get_rfq_by_id(rfq["id"])["status"] == "SENT"


def test_retry_rfq_single_definition_and_command_dispatch(isolated_db, monkeypatch):
    import ast
    from pathlib import Path

    bot_src = (Path(__file__).resolve().parent / "bot.py").read_text(encoding="utf-8")
    tree = ast.parse(bot_src)
    retry_defs = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "retry_rfq_command"
    ]
    assert len(retry_defs) == 1

    handler_map = dict(bot._get_command_handlers())
    assert handler_map["retryrfq"] is bot.retry_rfq_command

    owner_id = 700035
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919833333345")
    supplier_service.link_telegram_account(s1, 700036)
    supplier_service.record_supplier_opt_in(700036)

    async def fail_send(chat_id, text):
        raise RuntimeError("Transient outage")

    # 1. Direct command handler dispatch via _get_command_handlers()["retryrfq"]
    rfq1 = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Mild Steel Sheet",
        quantity="100 kg",
        specifications="2mm",
        required_by_date="2026-12-25",
    )
    assert asyncio.run(rfq_service.send_rfq(rfq1["id"], owner_id, fail_send))["status"] == "FAILED"

    upd1 = _make_update(owner_id, text=f"/retryrfq {rfq1['id']}")
    ctx1 = _make_context(args=[str(rfq1["id"])])
    asyncio.run(handler_map["retryrfq"](upd1, ctx1))

    assert ctx1.bot.send_message.await_count == 1
    assert ctx1.bot.send_message.await_args.kwargs["chat_id"] == 700036
    assert f"RFQ #{rfq1['id']} RETRY RESULT (Status: SENT)" in upd1.message.reply_text.call_args[0][0]
    assert rfq_service.get_rfq_by_id(rfq1["id"])["status"] == "SENT"

    # 2. Fallback slash command dispatcher via bot.on_text (leading space)
    rfq2 = rfq_service.create_rfq_draft(
        owner_telegram_id=owner_id,
        material="Copper",
        quantity="50 kg",
        specifications="Standard",
        required_by_date="2026-12-26",
    )
    assert asyncio.run(rfq_service.send_rfq(rfq2["id"], owner_id, fail_send))["status"] == "FAILED"

    upd2 = _make_update(owner_id, text=f"  /retryrfq {rfq2['id']}")
    ctx2 = _make_context()
    asyncio.run(bot.on_text(upd2, ctx2))

    assert ctx2.bot.send_message.await_count == 1
    assert ctx2.bot.send_message.await_args.kwargs["chat_id"] == 700036
    assert f"RFQ #{rfq2['id']} RETRY RESULT (Status: SENT)" in upd2.message.reply_text.call_args[0][0]
    assert rfq_service.get_rfq_by_id(rfq2["id"])["status"] == "SENT"

    # Non-owner fallback dispatch is also refused
    upd_non_owner = _make_update(999888, text=f"/retryrfq {rfq2['id']}")
    ctx_non_owner = _make_context()
    asyncio.run(bot.on_text(upd_non_owner, ctx_non_owner))
    assert "Unauthorized" in upd_non_owner.message.reply_text.call_args[0][0]
    assert ctx_non_owner.bot.send_message.await_count == 0


def test_rfq_to_quotation_linkage_rules_and_safeguards(isolated_db, monkeypatch):
    owner_id = 700040
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919833333344")
    supplier_service.link_telegram_account(s1, 700041)
    supplier_service.record_supplier_opt_in(700041)
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919833333345")
    supplier_service.link_telegram_account(s2, 700042)
    supplier_service.record_supplier_opt_in(700042)
    s_owner_colliding = supplier_service.register_supplier("OwnerClone", "Owner Co", "+919833333346")
    # Force-link owner ID directly for ownership validation test
    with database.get_connection() as con:
        con.execute("UPDATE suppliers SET telegram_chat_id = ? WHERE id = ?", (owner_id, s_owner_colliding))
        con.commit()

    # Send RFQ 1 for Mild Steel Sheet (only s1 and s2 eligible)
    rfq1 = rfq_service.create_rfq_draft(owner_id, "Mild Steel Sheet", "100 kg", "2mm", "2026-12-25")

    async def send_only_s1(chat_id, text):
        if chat_id == 700042:
            raise RuntimeError("Failed for s2")

    res1 = asyncio.run(rfq_service.send_rfq(rfq1["id"], owner_id, send_only_s1))
    assert res1["status"] == "PARTIAL_FAILURE"

    # 1. Unambiguous automatic linkage for s1 (SENT) on matching material
    u_s1 = _make_update(700041, "Mild Steel Sheet, 100 kg, Rs 64/kg, GST included, transport 500")
    asyncio.run(bot.on_text(u_s1, _make_context()))
    assert "Linked RFQ: #" + str(rfq1["id"]) in u_s1.message.reply_text.call_args[0][0]
    q_s1 = quotation_service.get_all_quotations()[0]
    assert q_s1["rfq_id"] == rfq1["id"]

    # 2. Unrelated material from s1 must NOT link to rfq1
    u_s1_copper = _make_update(700041, "Copper, 20 kg, Rs 850/kg, GST included, transport 0")
    asyncio.run(bot.on_text(u_s1_copper, _make_context()))
    q_s1_copper = quotation_service.get_all_quotations()[0]
    assert q_s1_copper["rfq_id"] is None

    # 3. s2 (delivery FAILED, not SENT) cannot link to rfq1 even with explicit "RFQ #1"
    u_s2 = _make_update(700042, f"RFQ #{rfq1['id']}: Mild Steel Sheet, 100 kg, Rs 63/kg, GST included, transport 400")
    asyncio.run(bot.on_text(u_s2, _make_context()))
    q_s2 = quotation_service.get_all_quotations()[0]
    assert q_s2["rfq_id"] is None

    # Direct explicit linkage without SENT delivery raises PermissionError
    with pytest.raises(PermissionError):
        quotation_service.save_quotation(
            "Beta Steels", "Mild Steel Sheet", 100, 63, "Included", None, 0,
            supplier_id=s2, rfq_id=rfq1["id"],
        )

    # Direct explicit linkage with wrong material raises ValueError
    with pytest.raises(ValueError):
        quotation_service.save_quotation(
            "Alpha Steels", "Copper", 10, 850, "Included", None, 0,
            supplier_id=s1, rfq_id=rfq1["id"],
        )

    # Direct explicit linkage by owner-colliding supplier raises PermissionError
    with pytest.raises(PermissionError):
        quotation_service.save_quotation(
            "Owner Co", "Mild Steel Sheet", 100, 60, "Included", None, 0,
            supplier_id=s_owner_colliding, rfq_id=rfq1["id"],
        )

    # 4. Ambiguous matching: send RFQ 2 also for Mild Steel Sheet to s1
    rfq2 = rfq_service.create_rfq_draft(owner_id, "Mild Steel Sheet", "250 kg", "3mm", "2026-12-28")
    asyncio.run(rfq_service.send_rfq(rfq2["id"], owner_id, AsyncMock()))

    # Without explicit RFQ #id, s1 matches both rfq1 & rfq2 -> rfq_id MUST be None (never guess)
    u_ambig = _make_update(700041, "Mild Steel Sheet, 250 kg, Rs 61/kg, GST included, transport 0")
    asyncio.run(bot.on_text(u_ambig, _make_context()))
    q_ambig = quotation_service.get_all_quotations()[0]
    assert q_ambig["rfq_id"] is None

    # With explicit "RFQ #rfq2", s1 links cleanly to rfq2
    u_explicit = _make_update(700041, f"RFQ #{rfq2['id']} Mild Steel Sheet, 250 kg, Rs 61/kg, GST included, transport 0")
    asyncio.run(bot.on_text(u_explicit, _make_context()))
    q_explicit = quotation_service.get_all_quotations()[0]
    assert q_explicit["rfq_id"] == rfq2["id"]


# ============================================================
# 2. QUOTE READER TESTS
# ============================================================


def test_quote_parser_never_invents_missing_values():
    incomplete = quote_parser.extract_quote(
        "Ravi",
        "Material: Mild Steel Sheet, Quantity: 100 kg, Price: 65 rupees per kg, Transport: Extra (as applicable)",
    )
    assert incomplete["material"] == "Mild Steel Sheet"
    assert incomplete["quantity_kg"] == 100.0
    assert incomplete["price_per_kg"] == 65.0
    assert incomplete["gst"] == "Unknown"
    assert incomplete["gst_rate"] is None
    assert incomplete["transport"] is None
    assert incomplete["transport_status"] == "EXTRA_AMOUNT_PENDING"
    assert incomplete["is_complete"] is False

    complete = quote_parser.extract_quote(
        "Ravi",
        "Mild steel sheet, 100 kg, Rs 62 per kg, GST 18% extra, transport Rs 900",
    )
    assert complete["gst"] == "Extra"
    assert complete["gst_rate"] == 18.0
    assert complete["transport"] == 900.0
    assert complete["is_complete"] is True


def test_bot_multiturn_quote_preserves_transport_pending_and_completes(isolated_db, monkeypatch):
    monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
    supplier_tg = 600001
    sup_id = supplier_service.register_supplier("Ravi", "Ravi Metals", "+919844444444")
    supplier_service.link_telegram_account(sup_id, supplier_tg)

    ctx = _make_context()

    # Turn 1: material + transport pending, missing quantity & price
    u1 = _make_update(supplier_tg, "Mild steel sheet, Transport: Extra (as applicable)")
    asyncio.run(bot.on_text(u1, ctx))
    assert ctx.user_data["pending_quote"]["quote"]["transport_status"] == "EXTRA_AMOUNT_PENDING"

    # Turn 2: quantity + price without transport info
    u2 = _make_update(supplier_tg, "100 kg, Rs 65 per kg")
    asyncio.run(bot.on_text(u2, ctx))
    reply2 = u2.message.reply_text.call_args[0][0]
    assert "QUOTATION SAVED AS INCOMPLETE" in reply2

    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    assert quotes[0]["transport_status"] == "EXTRA_AMOUNT_PENDING"
    assert quotes[0]["status"] == "INCOMPLETE"

    # Complete quotation via /completequote
    qid = quotes[0]["id"]
    u3 = _make_update(supplier_tg)
    asyncio.run(bot.complete_quote_command(u3, _make_context(args=[str(qid)])))
    # Note: use same ctx for completion flow
    ctx_comp = _make_context(args=[str(qid)])
    asyncio.run(bot.complete_quote_command(u3, ctx_comp))
    u4 = _make_update(supplier_tg, "GST: Extra 18%, Transport: 900")
    asyncio.run(bot.on_text(u4, ctx_comp))

    updated = quotation_service.get_quotation_by_id(qid)
    assert updated["status"] == "COMPLETE"
    assert updated["gst_rate"] == 18.0
    assert updated["transport"] == 900.0


def test_photo_display_helper_never_invents_missing_values():
    assert bot.display_photo_value(None) == "Not detected"
    assert bot.display_photo_value("") == "Not detected"
    assert bot.display_photo_value([]) == "None"
    assert bot.display_photo_value("Mild Steel") == "Mild Steel"


def test_complete_quotation_with_colon_gst_percent_extra_saves_normally(isolated_db, monkeypatch):
    monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
    supplier_tg = 600002
    sup_id = supplier_service.register_supplier("Ravi", "ABC steesl", "+919844444445")
    supplier_service.link_telegram_account(sup_id, supplier_tg)

    ctx = _make_context()
    msg = (
        "Material: Mild Steel Sheet\n"
        "Quantity: 100 kg\n"
        "Price: ₹65 per kg\n"
        "GST: 18% extra\n"
        "Transport: ₹1200"
    )
    u = _make_update(supplier_tg, msg)
    asyncio.run(bot.on_text(u, ctx))

    reply = u.message.reply_text.call_args[0][0]
    assert "QUOTATION COMPLETED AND SAVED" in reply
    assert "completion_quote_id" not in ctx.user_data

    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    assert quotes[0]["status"] == "COMPLETE"
    assert quotes[0]["gst"] == "Extra"
    assert quotes[0]["gst_rate"] == 18.0
    assert quotes[0]["transport"] == 1200.0


def test_incomplete_quote_auto_followup_gst_is_extra_preserves_fields(isolated_db, monkeypatch):
    monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
    supplier_tg = 600003
    sup_id = supplier_service.register_supplier("Ravi", "ABC steesl", "+919844444446")
    supplier_service.link_telegram_account(sup_id, supplier_tg)

    ctx = _make_context()

    # Quote with GST: 18% (no explicit extra/included) and Transport: ₹1200 -> must NOT assume GST status
    msg = (
        "Material: Mild Steel Sheet\n"
        "Quantity: 100 kg\n"
        "Price: ₹65 per kg\n"
        "GST: 18%\n"
        "Transport: ₹1200"
    )
    u1 = _make_update(supplier_tg, msg)
    asyncio.run(bot.on_text(u1, ctx))

    reply1 = u1.message.reply_text.call_args[0][0]
    assert "QUOTATION SAVED AS INCOMPLETE" in reply1

    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    qid = quotes[0]["id"]
    assert quotes[0]["status"] == "INCOMPLETE"
    assert quotes[0]["gst"] == "Unknown"
    assert quotes[0]["gst_rate"] == 18.0
    assert quotes[0]["transport"] == 1200.0

    # Follow-up state must be automatically initialized with preserved fields
    assert ctx.user_data["completion_quote_id"] == qid
    assert ctx.user_data["completion_details"]["gst"] is None
    assert ctx.user_data["completion_details"]["gst_rate"] == 18.0
    assert ctx.user_data["completion_details"]["transport"] == 1200.0

    # Supplier replies "GST is extra" -> updates existing quotation without duplicate
    u2 = _make_update(supplier_tg, "GST is extra")
    asyncio.run(bot.on_text(u2, ctx))

    reply2 = u2.message.reply_text.call_args[0][0]
    assert "QUOTATION COMPLETED SUCCESSFULLY" in reply2
    assert "No duplicate was created" in reply2
    assert "completion_quote_id" not in ctx.user_data

    all_quotes = quotation_service.get_all_quotations()
    assert len(all_quotes) == 1
    updated = all_quotes[0]
    assert updated["id"] == qid
    assert updated["status"] == "COMPLETE"
    assert updated["material"] == "Mild Steel Sheet"
    assert updated["quantity_kg"] == 100.0
    assert updated["price_per_kg"] == 65.0
    assert updated["gst"] == "Extra"
    assert updated["gst_rate"] == 18.0
    assert updated["transport"] == 1200.0


def test_multiple_followup_messages_update_same_quotation(isolated_db, monkeypatch):
    monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
    supplier_tg = 600004
    sup_id = supplier_service.register_supplier("Ravi", "ABC steesl", "+919844444447")
    supplier_service.link_telegram_account(sup_id, supplier_tg)

    ctx = _make_context()

    # Missing GST status, GST rate, and Transport
    u1 = _make_update(supplier_tg, "Material: Mild Steel Sheet, Quantity: 100 kg, Price: 65 per kg")
    asyncio.run(bot.on_text(u1, ctx))
    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    qid = quotes[0]["id"]
    assert quotes[0]["status"] == "INCOMPLETE"

    # Follow-up 1: GST is extra 18% (still missing Transport -> remains INCOMPLETE)
    u2 = _make_update(supplier_tg, "GST is extra 18%")
    asyncio.run(bot.on_text(u2, ctx))
    reply2 = u2.message.reply_text.call_args[0][0]
    assert "STILL INCOMPLETE" in reply2
    assert "Transport" in reply2

    mid_quote = quotation_service.get_quotation_by_id(qid)
    assert mid_quote["status"] == "INCOMPLETE"
    assert mid_quote["gst"] == "Extra"
    assert mid_quote["gst_rate"] == 18.0
    assert mid_quote["transport"] is None

    # Follow-up 2: Transport 1200 -> now COMPLETE, still only 1 quotation
    u3 = _make_update(supplier_tg, "Transport 1200")
    asyncio.run(bot.on_text(u3, ctx))
    reply3 = u3.message.reply_text.call_args[0][0]
    assert "QUOTATION COMPLETED SUCCESSFULLY" in reply3

    all_quotes = quotation_service.get_all_quotations()
    assert len(all_quotes) == 1
    assert all_quotes[0]["status"] == "COMPLETE"
    assert all_quotes[0]["transport"] == 1200.0
    assert all_quotes[0]["gst"] == "Extra"
    assert all_quotes[0]["gst_rate"] == 18.0


def test_unauthorized_user_cannot_complete_another_suppliers_quotation(isolated_db):
    owner_tg = 600005
    other_tg = 600006
    sup_id = supplier_service.register_supplier("Ravi", "ABC steesl", "+919844444448")
    supplier_service.link_telegram_account(sup_id, owner_tg)

    qid = quotation_service.save_quotation(
        supplier="ABC steesl",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Unknown",
        gst_rate=18,
        transport=1200,
        supplier_id=sup_id,
        chat_id=owner_tg,
        telegram_chat_id=owner_tg,
    )

    u_unauth = _make_update(other_tg)
    ctx_unauth = _make_context(args=[str(qid)])
    asyncio.run(bot.complete_quote_command(u_unauth, ctx_unauth))
    assert "not authorized" in u_unauth.message.reply_text.call_args[0][0].lower()
    assert "completion_quote_id" not in ctx_unauth.user_data

    with pytest.raises(PermissionError):
        quotation_service.update_incomplete_quotation_details(qid, other_tg, gst="Extra")

    still_incomplete = quotation_service.get_quotation_by_id(qid)
    assert still_incomplete["status"] == "INCOMPLETE"

    # Authorized owner can complete via /completequote ID with only the missing field
    u_auth = _make_update(owner_tg)
    ctx_auth = _make_context(args=[str(qid)])
    asyncio.run(bot.complete_quote_command(u_auth, ctx_auth))
    assert ctx_auth.user_data["completion_details"]["gst_rate"] == 18.0
    assert ctx_auth.user_data["completion_details"]["transport"] == 1200.0

    u_reply = _make_update(owner_tg, "GST is extra")
    asyncio.run(bot.on_text(u_reply, ctx_auth))
    completed = quotation_service.get_quotation_by_id(qid)
    assert completed["status"] == "COMPLETE"
    assert completed["gst"] == "Extra"
    assert completed["gst_rate"] == 18.0
    assert completed["transport"] == 1200.0


def test_cancelquote_clears_pending_and_followup_without_affecting_rfq(isolated_db, monkeypatch):
    owner_id = 600007
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    ctx = _make_context()

    # Save incomplete quote -> auto-enters follow-up mode
    u1 = _make_update(owner_id, "Mild Steel Sheet, 100 kg, Rs 65/kg, Transport 1200")
    asyncio.run(bot.on_text(u1, ctx))
    assert "completion_quote_id" in ctx.user_data

    # Start /rfq wizard -> must work cleanly without follow-up interfering
    u_rfq = _make_update(owner_id)
    asyncio.run(bot.rfq_command(u_rfq, ctx))
    assert ctx.user_data["rfq_draft"]["step"] == "material"

    # /cancelquote clears quote pending/completion state, preserves rfq_draft
    u_cancel = _make_update(owner_id)
    asyncio.run(bot.cancel_quote(u_cancel, ctx))
    assert "completion_quote_id" not in ctx.user_data
    assert "completion_details" not in ctx.user_data
    assert "pending_quote" not in ctx.user_data
    assert ctx.user_data["rfq_draft"]["step"] == "material"

    # RFQ wizard still completes normally
    asyncio.run(bot.on_text(_make_update(owner_id, "Copper"), ctx))
    asyncio.run(bot.on_text(_make_update(owner_id, "50 kg"), ctx))
    asyncio.run(bot.on_text(_make_update(owner_id, "Standard"), ctx))
    u_date = _make_update(owner_id, "2026-12-25")
    asyncio.run(bot.on_text(u_date, ctx))
    assert "RFQ PREVIEW" in u_date.message.reply_text.call_args[0][0]


# ============================================================
# 3. LANDED-COST COMPARISON TESTS
# ============================================================


def test_landed_cost_comparison_ranking_and_effective_cost_per_kg(isolated_db, monkeypatch):
    owner_id = 500001
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919855555551")
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919855555552")
    sample_s = supplier_service.register_supplier("SAMPLE Sup", "SAMPLE Co", "+919855555553")

    # Alpha: 100 * 65 = 6500 + 18% GST (1170) + 1200 transport = 8870 -> 88.70/kg
    quotation_service.save_quotation("Alpha Steels", "Mild Steel Sheet", 100, 65, "Extra", 18, 1200, supplier_id=s1)
    # Beta: 100 * 62 = 6200 + 18% GST (1116) + 900 transport = 8216 -> 82.16/kg
    quotation_service.save_quotation("Beta Steels", "Mild Steel Sheet", 100, 62, "Extra", 18, 900, supplier_id=s2)
    # Incomplete quote (must be excluded)
    quotation_service.save_quotation("Alpha Steels", "Mild Steel Sheet", 100, 50, "Unknown", None, None, supplier_id=s1)
    # Sample quote (must be excluded)
    quotation_service.save_quotation("SAMPLE Sup", "Mild Steel Sheet", 100, 40, "Included", None, 0, supplier_id=sample_s)
    # Unregistered quote (must be excluded)
    quotation_service.save_quotation("Random", "Mild Steel Sheet", 100, 45, "Included", None, 0, supplier_id=None)

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet")
    assert len(ranked) == 2
    assert ranked[0]["supplier"] == "Sup2"
    assert ranked[0]["material_cost"] == 6200.0
    assert ranked[0]["gst_amount"] == 1116.0
    assert ranked[0]["transport"] == 900.0
    assert ranked[0]["estimated_total"] == 8216.0
    assert ranked[0]["effective_cost_per_kg"] == 82.16

    assert ranked[1]["supplier"] == "Sup1"
    assert ranked[1]["effective_cost_per_kg"] == 88.70

    # Verify Telegram /compare output
    update = _make_update(owner_id)
    asyncio.run(bot.compare_command(update, _make_context(args=["Mild", "Steel", "Sheet"])))
    reply = update.message.reply_text.call_args[0][0]
    assert "Effective Cost/kg: ₹82.16/kg" in reply
    assert "Total Cost: ₹8216.0" in reply


def test_cost_comparison_ranks_by_effective_cost_per_kg_with_total_tiebreaker_and_compatibility(isolated_db):
    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919855555561")
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919855555562")
    s3 = supplier_service.register_supplier("Sup3", "Gamma Steels", "+919855555563")

    # Sup1: 50 kg @ 70 + 500 transport, GST incl -> total 4000, effective 80.00/kg
    quotation_service.save_quotation(
        "Alpha Steels", "Mild Steel Sheet", 50, 70, "Included", None, 500,
        supplier_id=s1, original_message="Mild Steel Sheet 2mm, 50 kg, Rs 70/kg, GST included, transport 500"
    )
    # Sup2: 200 kg @ 60 + 1000 transport, GST incl -> total 13000, effective 65.00/kg (cheapest per kg!)
    quotation_service.save_quotation(
        "Beta Steels", "Mild Steel Sheet", 200, 60, "Included", None, 1000,
        supplier_id=s2, original_message="Mild Steel Sheet 2mm, 200 kg, Rs 60/kg, GST included, transport 1000"
    )
    # Sup3: 100 kg @ 75 + 500 transport, GST incl -> total 8000, effective 80.00/kg (ties Sup1 per kg, higher total)
    quotation_service.save_quotation(
        "Gamma Steels", "Mild Steel Sheet", 100, 75, "Included", None, 500,
        supplier_id=s3, original_message="Mild Steel Sheet 2mm, 100 kg, Rs 75/kg, GST included, transport 500"
    )
    # Incompatible spec (3mm) and incompatible unit (pcs) and incompatible material (Stainless Steel)
    quotation_service.save_quotation(
        "Alpha Steels", "Mild Steel Sheet", 100, 50, "Included", None, 0,
        supplier_id=s1, original_message="Mild Steel Sheet 3mm, 100 kg, Rs 50/kg, GST included, transport 0"
    )
    quotation_service.save_quotation(
        "Beta Steels", "Mild Steel Sheet", 100, 40, "Included", None, 0,
        supplier_id=s2, original_message="Mild Steel Sheet 2mm, 100 pcs, Rs 40 per piece, GST included, transport 0"
    )
    quotation_service.save_quotation(
        "Gamma Steels", "Stainless Steel", 100, 120, "Included", None, 0,
        supplier_id=s3, original_message="Stainless Steel 304, 100 kg, Rs 120/kg, GST included, transport 0"
    )

    ranked_2mm = cost_service.get_supplier_cost_comparison("Mild Steel Sheet", specifications="2mm")
    assert [r["supplier"] for r in ranked_2mm] == ["Sup2", "Sup1", "Sup3"]
    assert ranked_2mm[0]["effective_cost_per_kg"] == 65.0
    assert ranked_2mm[1]["effective_cost_per_kg"] == 80.0
    assert ranked_2mm[1]["estimated_total"] == 4000.0
    assert ranked_2mm[2]["effective_cost_per_kg"] == 80.0
    assert ranked_2mm[2]["estimated_total"] == 8000.0

    # Without specifications filter, 2mm and 3mm conflict -> raises ValueError instead of mixing
    with pytest.raises(ValueError, match="Incompatible grades or specifications"):
        cost_service.get_supplier_cost_comparison("Mild Steel Sheet")


# ============================================================
# 4. PRICE MEMORY TESTS
# ============================================================


def test_price_memory_no_fabricated_history_and_alert_threshold(isolated_db):
    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919866666661")
    sample_s = supplier_service.register_supplier("SAMPLE Sup", "SAMPLE Co", "+919866666662")

    # Single quote -> insufficient history, no alert
    q1 = quotation_service.save_quotation("Alpha Steels", "Mild Steel Sheet", 100, 60, "Included", None, 0, supplier_id=s1)
    # Sample quote -> must be ignored
    quotation_service.save_quotation("SAMPLE Sup", "Mild Steel Sheet", 100, 30, "Included", None, 0, supplier_id=sample_s)
    # Unregistered quote -> must be ignored
    quotation_service.save_quotation("Unregistered", "Mild Steel Sheet", 100, 20, "Included", None, 0, supplier_id=None)

    summaries1 = price_history.get_price_memory_summary("Mild Steel Sheet")
    assert len(summaries1) == 1
    assert summaries1[0]["has_sufficient_history"] is False
    assert summaries1[0]["previous_price"] is None
    assert summaries1[0]["percentage_change"] is None
    assert summaries1[0]["alert_triggered"] is False

    # Second real quote at 66 (+10%) -> sufficient history & alert triggered
    q2 = quotation_service.save_quotation("Alpha Steels", "Mild Steel Sheet", 100, 66, "Included", None, 0, supplier_id=s1)
    alert_summary = price_history.get_quotation_price_alert(q2, alert_threshold_pct=5.0)
    assert alert_summary is not None
    assert alert_summary["has_sufficient_history"] is True
    assert alert_summary["previous_price"] == 60.0
    assert alert_summary["current_price"] == 66.0
    assert alert_summary["price_change"] == 6.0
    assert alert_summary["percentage_change"] == 10.0
    assert alert_summary["alert_triggered"] is True
    assert alert_summary["alert_type"] == "PRICE_INCREASE"


def test_price_memory_material_normalization_and_private_owner_alert(isolated_db, monkeypatch):
    owner_id = 450001
    supplier_tg = 450002
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919866666671")
    supplier_service.link_telegram_account(s1, supplier_tg)

    # Alias "MS Sheet" and "Mild Steel Sheet" group together; Stainless Steel 304 vs 316 do NOT mix
    quotation_service.save_quotation("Alpha Steels", "MS Sheet", 100, 60, "Included", None, 0, supplier_id=s1)
    quotation_service.save_quotation("Alpha Steels", "Stainless Steel 304", 50, 120, "Included", None, 0, supplier_id=s1)
    quotation_service.save_quotation("Alpha Steels", "Stainless Steel 316", 50, 180, "Included", None, 0, supplier_id=s1)

    ss_summaries = price_history.get_price_memory_summary("Stainless Steel")
    assert len(ss_summaries) == 2
    assert all(s["has_sufficient_history"] is False for s in ss_summaries)

    # Non-owner supplier sends a Mild Steel Sheet quote at 70 (+16.67% over 60) -> private alert to owner only!
    u_sup = _make_update(supplier_tg, "Mild Steel Sheet, 100 kg, Rs 70/kg, GST included, transport 0")
    ctx_sup = _make_context()
    asyncio.run(bot.on_text(u_sup, ctx_sup))

    sup_reply = u_sup.message.reply_text.call_args[0][0]
    assert "ALERT:" not in sup_reply
    assert ctx_sup.bot.send_message.await_count == 1
    sent_call = ctx_sup.bot.send_message.call_args.kwargs
    assert sent_call["chat_id"] == owner_id
    assert "ALERT:" in sent_call["text"]
    assert "16.67%" in sent_call["text"]


# ============================================================
# 5. OWNER APPROVAL GATE TESTS
# ============================================================


def test_owner_approval_gate_authorization_and_recording(isolated_db, monkeypatch):
    owner_id = 400001
    non_owner_id = 400002
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919877777771")
    complete_qid = quotation_service.save_quotation(
        "Alpha Steels", "Mild Steel Sheet", 100, 62, "Extra", 18, 900, supplier_id=s1
    )
    incomplete_qid = quotation_service.save_quotation(
        "Alpha Steels", "Mild Steel Sheet", 100, 60, "Unknown", None, None, supplier_id=s1
    )

    # Cannot propose incomplete quote
    with pytest.raises(ValueError):
        approval_service.create_purchase_proposal(quotation_id=incomplete_qid)

    # Create valid proposal
    proposal = approval_service.create_purchase_proposal(quotation_id=complete_qid, proposed_by_chat_id=owner_id)
    assert proposal["decision_status"] == "PENDING"
    assert proposal["estimated_total"] == 8216.0

    # Duplicate PENDING proposal for the same quotation is rejected
    with pytest.raises(ValueError, match="already has a pending decision"):
        approval_service.create_purchase_proposal(quotation_id=complete_qid, proposed_by_chat_id=owner_id)

    # Non-owner cannot approve via service or command
    with pytest.raises(PermissionError):
        approval_service.record_owner_decision(proposal["id"], non_owner_id, "APPROVED")

    non_owner_update = _make_update(non_owner_id)
    asyncio.run(bot.approve_command(non_owner_update, _make_context(args=[str(proposal["id"])])))
    assert "Unauthorized" in non_owner_update.message.reply_text.call_args[0][0]

    # Owner reviews pending and approves
    pending_update = _make_update(owner_id)
    asyncio.run(bot.pending_decisions_command(pending_update, _make_context()))
    assert f"Decision #{proposal['id']}" in pending_update.message.reply_text.call_args[0][0]

    approve_update = _make_update(owner_id)
    asyncio.run(bot.approve_command(approve_update, _make_context(args=[str(proposal["id"]), "Best", "total", "cost"])))
    approve_reply = approve_update.message.reply_text.call_args[0][0]
    assert "PURCHASE DECISION APPROVED" in approve_reply
    assert "No order was placed and no payment was made" in approve_reply

    saved = approval_service.get_decision_by_id(proposal["id"])
    assert saved["decision_status"] == "APPROVED"
    assert saved["owner_telegram_id"] == owner_id
    assert saved["decided_at"] is not None

    # Cannot re-decide finalized decision
    with pytest.raises(ValueError):
        approval_service.record_owner_decision(proposal["id"], owner_id, "REJECTED")


def test_owner_approval_gate_requires_configured_env_id(isolated_db, monkeypatch):
    monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919877777772")
    qid = quotation_service.save_quotation("Alpha Steels", "Copper", 10, 850, "Included", None, 0, supplier_id=s1)
    proposal = approval_service.create_purchase_proposal(quotation_id=qid)

    with pytest.raises(PermissionError):
        approval_service.record_owner_decision(proposal["id"], 123456, "APPROVED")


def test_owner_approval_summary_enriches_real_terms_and_reliability_without_fabrication(isolated_db, monkeypatch):
    import performance_service

    owner_id = 400010
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919877777781")
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919877777782")

    # s1 has real terms and 1 performance record
    performance_service.record_performance(s1, "On Time", quality_issue=False, notes="Good")
    q1 = quotation_service.save_quotation(
        "Alpha Steels", "Mild Steel Sheet", 100, 62, "Extra", 18, 900,
        supplier_id=s1,
        original_message="Mild Steel Sheet, 100 kg, Rs 62/kg, GST extra 18%, transport 900, delivery in 3 days, 30 days credit",
    )
    # s2 has NO terms and NO performance records -> must show Not specified / No performance data recorded
    q2 = quotation_service.save_quotation(
        "Beta Steels", "Mild Steel Sheet", 100, 64, "Included", None, 0,
        supplier_id=s2,
        original_message="Mild Steel Sheet, 100 kg, Rs 64/kg, GST included, transport free",
    )

    u1 = _make_update(owner_id)
    asyncio.run(bot.propose_command(u1, _make_context(args=[str(q1)])))
    r1 = u1.message.reply_text.call_args[0][0]
    assert "Delivery Terms: delivery in 3 days" in r1
    assert "Payment Terms: 30 days credit" in r1
    assert "1/1 on time (100.0%), 0 quality issue(s)" in r1

    u2 = _make_update(owner_id)
    asyncio.run(bot.propose_command(u2, _make_context(args=[str(q2)])))
    r2 = u2.message.reply_text.call_args[0][0]
    assert "Delivery Terms: Not specified" in r2
    assert "Payment Terms: Not specified" in r2
    assert "No delivery performance data recorded" in r2


# ============================================================
# 6. FASTAPI AUTHENTICATION & READ-ONLY BEHAVIOR TESTS
# ============================================================


def test_fastapi_auth_and_readonly_cost_comparison(isolated_db, monkeypatch):
    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919888888881")
    quotation_service.save_quotation("Alpha Steels", "Mild Steel Sheet", 100, 62, "Extra", 18, 900, supplier_id=s1)

    client = TestClient(factorymate_api.app)

    # Missing configured API key -> 503
    monkeypatch.delenv("FACTORYMATE_API_KEY", raising=False)
    res_unconfigured = client.get("/api/v1/health", headers={"X-API-Key": "abc"})
    assert res_unconfigured.status_code == 503

    # Configured API key -> 401 on wrong/missing key, 200 on valid key
    monkeypatch.setenv("FACTORYMATE_API_KEY", "test-only-api-key")
    assert client.get("/api/v1/health").status_code == 401
    assert client.get("/api/v1/health", headers={"X-API-Key": "wrong"}).status_code == 401

    res_health = client.get("/api/v1/health", headers={"X-API-Key": "test-only-api-key"})
    assert res_health.status_code == 200
    assert res_health.json()["status"] == "healthy"

    res_cmp = client.get(
        "/api/v1/cost-comparison",
        params={"material": "Mild Steel Sheet"},
        headers={"X-API-Key": "test-only-api-key"},
    )
    assert res_cmp.status_code == 200
    payload = res_cmp.json()
    assert payload["count"] == 1
    assert payload["results"][0]["effective_cost_per_kg"] == 82.16

    # Read-only verification: POST not allowed
    res_post = client.post("/api/v1/quotations", headers={"X-API-Key": "test-only-api-key"})
    assert res_post.status_code == 405


# ============================================================
# 7. SUPPLIER SEPARATION, PRIVACY & TELEGRAM ONBOARDING TESTS
# ============================================================


def test_owner_telegram_id_cannot_be_registered_or_linked_as_supplier(isolated_db, monkeypatch):
    owner_id = 300001
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    # Direct registration with owner Telegram ID fails
    with pytest.raises(ValueError, match="owner Telegram account"):
        supplier_service.register_supplier(
            "Owner As Supplier",
            "Owner Metals",
            "+919899999901",
            telegram_chat_id=owner_id,
        )

    # Registering without TG succeeds, then linking owner TG fails
    sup_id = supplier_service.register_supplier("Meera", "Meera Alloys", "+919899999902")
    with pytest.raises(ValueError, match="owner Telegram account"):
        supplier_service.link_telegram_account(sup_id, owner_id)

    assert supplier_service.get_supplier_by_id(sup_id)["telegram_chat_id"] is None


def test_supplier_telegram_validation_and_duplicate_link_prevention(isolated_db, monkeypatch):
    owner_id = 300010
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    s1 = supplier_service.register_supplier("Sup1", "Alpha Steels", "+919899999903")
    s2 = supplier_service.register_supplier("Sup2", "Beta Steels", "+919899999904")

    for invalid_id in (None, "", 0, -45, "abc", True):
        with pytest.raises(ValueError):
            supplier_service.link_telegram_account(s1, invalid_id)

    # First link succeeds
    assert supplier_service.link_telegram_account(s1, 300011) is True

    # Cannot link same Telegram ID to s1 again or to s2
    with pytest.raises(ValueError):
        supplier_service.link_telegram_account(s1, 300011)
    with pytest.raises(ValueError):
        supplier_service.link_telegram_account(s2, 300011)

    # Cannot overwrite s1's existing Telegram link with a different ID
    with pytest.raises(ValueError):
        supplier_service.link_telegram_account(s1, 300012)


def test_supplier_directory_masks_telegram_ids(isolated_db, monkeypatch, capsys):
    import supplier_directory

    s1 = supplier_service.register_supplier(
        "Meera",
        "Meera Alloys",
        "+919899999905",
        telegram_chat_id=987654321,
    )
    assert s1 > 0
    assert supplier_service.mask_telegram_id(987654321) == "****4321"
    assert supplier_service.mask_telegram_id(None) == "Not linked"

    monkeypatch.setattr("builtins.input", lambda _prompt: "+919899999905")
    supplier_directory.search_supplier()
    captured = capsys.readouterr().out
    assert "****4321" in captured
    assert "987654321" not in captured

    supplier_directory.view_all_suppliers()
    captured_all = capsys.readouterr().out
    assert "****4321" in captured_all
    assert "987654321" not in captured_all


def test_bot_registersupplier_and_linksupplier_confirmation_and_auth(isolated_db, monkeypatch):
    owner_id = 300020
    non_owner_id = 300021
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(owner_id))

    # Unauthorized user rejected for all onboarding commands
    for handler in (
        bot.register_supplier_command,
        bot.link_supplier_command,
        bot.confirm_supplier_command,
        bot.cancel_supplier_command,
    ):
        u_unauth = _make_update(non_owner_id)
        asyncio.run(handler(u_unauth, _make_context(args=["1", "300099"])))
        assert "Unauthorized" in u_unauth.message.reply_text.call_args[0][0]

    ctx = _make_context()

    # 1. Owner tries to register with owner Telegram ID -> rejected
    u_owner_reject = _make_update(owner_id)
    asyncio.run(
        bot.register_supplier_command(
            u_owner_reject,
            _make_context(args=["Bad", "|", "Co", "|", "+919899999906", "|", str(owner_id)]),
        )
    )
    assert "cannot be registered as a supplier" in u_owner_reject.message.reply_text.call_args[0][0]
    assert supplier_service.get_all_suppliers() == []

    # 2. Inline registration shows preview WITHOUT writing to DB until CONFIRM
    u_reg_preview = _make_update(owner_id)
    ctx_reg = _make_context(args=["Meera", "|", "Meera", "Alloys", "|", "+919899999907"])
    ctx_reg.user_data = ctx.user_data
    asyncio.run(bot.register_supplier_command(u_reg_preview, ctx_reg))
    preview_reply = u_reg_preview.message.reply_text.call_args[0][0]
    assert "SUPPLIER REGISTRATION PREVIEW" in preview_reply
    assert supplier_service.get_all_suppliers() == []

    # Cancel before confirming leaves DB empty
    u_cancel = _make_update(owner_id, "CANCEL")
    asyncio.run(bot.on_text(u_cancel, ctx))
    assert "cancelled" in u_cancel.message.reply_text.call_args[0][0].lower()
    assert supplier_service.get_all_suppliers() == []

    # Re-create preview and CONFIRM -> writes to DB
    ctx_reg2 = _make_context(args=["Meera", "|", "Meera", "Alloys", "|", "+919899999907"])
    ctx_reg2.user_data = ctx.user_data
    asyncio.run(bot.register_supplier_command(_make_update(owner_id), ctx_reg2))
    u_confirm = _make_update(owner_id, "CONFIRM")
    asyncio.run(bot.on_text(u_confirm, ctx))
    assert "SUPPLIER REGISTERED SUCCESSFULLY" in u_confirm.message.reply_text.call_args[0][0]

    suppliers = supplier_service.get_all_suppliers()
    assert len(suppliers) == 1
    meera_id = suppliers[0]["id"]
    assert suppliers[0]["telegram_chat_id"] is None

    # 3. Link owner Telegram ID via /linksupplier -> rejected
    u_link_owner = _make_update(owner_id)
    ctx_bad_link = _make_context(args=[str(meera_id), str(owner_id)])
    ctx_bad_link.user_data = ctx.user_data
    asyncio.run(bot.link_supplier_command(u_link_owner, ctx_bad_link))
    assert "cannot be linked as a supplier" in u_link_owner.message.reply_text.call_args[0][0]

    # 4. Valid /linksupplier shows masked preview WITHOUT writing until CONFIRM
    supplier_tg = 30009876
    u_link_preview = _make_update(owner_id)
    ctx_good_link = _make_context(args=[str(meera_id), str(supplier_tg)])
    ctx_good_link.user_data = ctx.user_data
    asyncio.run(bot.link_supplier_command(u_link_preview, ctx_good_link))
    link_preview_text = u_link_preview.message.reply_text.call_args[0][0]
    assert "SUPPLIER TELEGRAM LINK PREVIEW" in link_preview_text
    assert "****9876" in link_preview_text
    assert str(supplier_tg) not in link_preview_text
    assert supplier_service.get_supplier_by_id(meera_id)["telegram_chat_id"] is None

    # Confirm via /confirmsupplier -> links in DB and masks ID in reply
    u_link_confirm = _make_update(owner_id)
    asyncio.run(bot.confirm_supplier_command(u_link_confirm, ctx))
    link_done_text = u_link_confirm.message.reply_text.call_args[0][0]
    assert "SUPPLIER TELEGRAM LINKED SUCCESSFULLY" in link_done_text
    assert "****9876" in link_done_text
    assert str(supplier_tg) not in link_done_text
    assert supplier_service.get_supplier_by_id(meera_id)["telegram_chat_id"] == supplier_tg


# ============================================================
# 8. MOCKED VOICE & PHOTO QUOTE READER TESTS
# ============================================================


def _make_voice_update(chat_id, message_id=501, payload_bytes=b"fake-ogg-audio"):
    reply_mock = AsyncMock()

    async def fake_download(target_path):
        from pathlib import Path
        Path(target_path).parent.mkdir(parents=True, exist_ok=True)
        Path(target_path).write_bytes(payload_bytes)

    tg_file = SimpleNamespace(download_to_drive=fake_download)
    voice = SimpleNamespace(get_file=AsyncMock(return_value=tg_file))
    message = SimpleNamespace(
        chat_id=chat_id,
        message_id=message_id,
        voice=voice,
        reply_text=reply_mock,
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type="private"),
        effective_user=SimpleNamespace(id=chat_id, is_bot=False),
        message=message,
    )


def _make_photo_update(chat_id, message_id=601, payload_bytes=b"fake-jpeg-bytes"):
    reply_mock = AsyncMock()

    async def fake_download(target_path):
        from pathlib import Path
        Path(target_path).parent.mkdir(parents=True, exist_ok=True)
        Path(target_path).write_bytes(payload_bytes)

    tg_file = SimpleNamespace(download_to_drive=fake_download)
    photo_size = SimpleNamespace(get_file=AsyncMock(return_value=tg_file))
    message = SimpleNamespace(
        chat_id=chat_id,
        message_id=message_id,
        photo=[photo_size],
        reply_text=reply_mock,
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type="private"),
        effective_user=SimpleNamespace(id=chat_id, is_bot=False),
        message=message,
    )


def test_voice_quote_reader_gemini_success_and_whisper_fallback(isolated_db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    chat_id = 610001

    # 1. Successful Gemini voice transcription
    fake_client = SimpleNamespace(
        files=SimpleNamespace(upload=lambda file: "uploaded-audio"),
        models=SimpleNamespace(
            generate_content=lambda model, contents: SimpleNamespace(
                text="Mild steel sheet 100 kg at 65 rupees per kg"
            )
        ),
    )
    monkeypatch.setattr(bot, "get_gemini_client", lambda: fake_client)

    u1 = _make_voice_update(chat_id, message_id=501, payload_bytes=b"valid-ogg")
    asyncio.run(bot.on_voice(u1, _make_context()))
    reply1 = u1.message.reply_text.call_args[0][0]
    assert "Transcription method: Gemini AI" in reply1
    assert "Mild steel sheet 100 kg at 65 rupees per kg" in reply1
    assert "PLEASE VERIFY THIS TEXT" in reply1

    # 2. Gemini failure -> Local Whisper fallback succeeds
    def failing_gemini():
        raise RuntimeError("Gemini quota exhausted")

    monkeypatch.setattr(bot, "get_gemini_client", failing_gemini)
    monkeypatch.setattr(bot.os.path, "isfile", lambda p: True if str(p) in (bot.FFMPEG_PATH, bot.WHISPER_MODEL) or str(p).endswith(".ogg") or str(p).endswith("_transcription.txt") else False)

    def fake_ffmpeg_run(cmd, capture_output, text, timeout):
        # Write expected transcription file
        for part in cmd:
            if "destination='" in str(part):
                dest = str(part).split("destination='", 1)[1].split("'", 1)[0]
                (tmp_path / dest).write_text("Copper 10 kg Rs 850 per kg", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(bot.subprocess, "run", fake_ffmpeg_run)

    u2 = _make_voice_update(chat_id, message_id=502, payload_bytes=b"valid-ogg")
    asyncio.run(bot.on_voice(u2, _make_context()))
    reply2 = u2.message.reply_text.call_args[0][0]
    assert "Transcription method: Local Whisper fallback" in reply2
    assert "Copper 10 kg Rs 850 per kg" in reply2


def test_voice_quote_reader_invalid_audio_and_empty_transcription(isolated_db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    chat_id = 610002

    # 1. Invalid / 0-byte audio file -> both Gemini and Whisper reject without crashing
    u_empty_audio = _make_voice_update(chat_id, message_id=503, payload_bytes=b"")
    asyncio.run(bot.on_voice(u_empty_audio, _make_context()))
    reply_empty_audio = u_empty_audio.message.reply_text.call_args[0][0]
    assert "Voice note was saved, but transcription failed" in reply_empty_audio

    # 2. Corrupt audio (FFmpeg fails) after Gemini fails
    monkeypatch.setattr(bot, "get_gemini_client", lambda: (_ for _ in ()).throw(RuntimeError("API down")))
    real_isfile = bot.os.path.isfile
    monkeypatch.setattr(
        bot.os.path,
        "isfile",
        lambda p: True if str(p) in (bot.FFMPEG_PATH, bot.WHISPER_MODEL) else real_isfile(p),
    )
    monkeypatch.setattr(
        bot.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stderr="Invalid data found when processing input"),
    )

    u_bad = _make_voice_update(chat_id, message_id=504, payload_bytes=b"corrupt-bytes")
    asyncio.run(bot.on_voice(u_bad, _make_context()))
    assert "Voice note was saved, but transcription failed" in u_bad.message.reply_text.call_args[0][0]

    # 3. Empty transcription from Gemini AND empty output from Whisper
    empty_gemini = SimpleNamespace(
        files=SimpleNamespace(upload=lambda file: "uploaded-audio"),
        models=SimpleNamespace(generate_content=lambda model, contents: SimpleNamespace(text="   ")),
    )
    monkeypatch.setattr(bot, "get_gemini_client", lambda: empty_gemini)

    def empty_ffmpeg_run(cmd, capture_output, text, timeout):
        for part in cmd:
            if "destination='" in str(part):
                dest = str(part).split("destination='", 1)[1].split("'", 1)[0]
                (tmp_path / dest).write_text("   \n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(bot.subprocess, "run", empty_ffmpeg_run)

    u_silent = _make_voice_update(chat_id, message_id=505, payload_bytes=b"silent-audio")
    asyncio.run(bot.on_voice(u_silent, _make_context()))
    assert "Voice note was saved, but transcription failed" in u_silent.message.reply_text.call_args[0][0]


def test_photo_quote_reader_mocked_success_missing_invalid_api_and_empty(isolated_db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    chat_id = 610003

    # 1. Successful Gemini extraction with fenced JSON + missing fields (never invented)
    fenced_json = """```json
    {
      "supplier_name": "ABC Steels",
      "material": "Mild Steel Sheet",
      "quantity": 100,
      "unit": "kg",
      "price_per_unit": 65,
      "gst_status": null,
      "gst_rate": null,
      "transport": null,
      "quotation_date": "2026-12-07",
      "other_details": null,
      "uncertain_fields": ["gst_status", "transport"]
    }
    ```"""
    monkeypatch.setattr(
        bot,
        "get_gemini_client",
        lambda: SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda model, contents: SimpleNamespace(text=fenced_json)
            )
        ),
    )

    u_ok = _make_photo_update(chat_id, message_id=601)
    asyncio.run(bot.on_photo(u_ok, _make_context()))
    ok_reply = u_ok.message.reply_text.call_args[0][0]
    assert "PHOTO QUOTATION READING COMPLETED" in ok_reply
    assert "Supplier: ABC Steels" in ok_reply
    assert "Quantity: 100 kg" in ok_reply
    assert "GST: Not detected" in ok_reply
    assert "Transport: Not detected" in ok_reply
    assert "Uncertain fields: gst_status, transport" in ok_reply

    # 2. Invalid JSON from Gemini -> safe failure reply
    monkeypatch.setattr(
        bot,
        "get_gemini_client",
        lambda: SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda model, contents: SimpleNamespace(text="not-json {{{")
            )
        ),
    )
    u_bad_json = _make_photo_update(chat_id, message_id=602)
    asyncio.run(bot.on_photo(u_bad_json, _make_context()))
    assert "Photo was saved, but quotation reading failed" in u_bad_json.message.reply_text.call_args[0][0]

    # 3. API failure -> safe failure reply
    monkeypatch.setattr(
        bot,
        "get_gemini_client",
        lambda: (_ for _ in ()).throw(RuntimeError("Gemini API error")),
    )
    u_api_err = _make_photo_update(chat_id, message_id=603)
    asyncio.run(bot.on_photo(u_api_err, _make_context()))
    assert "Photo was saved, but quotation reading failed" in u_api_err.message.reply_text.call_args[0][0]

    # 4. Empty extraction from Gemini -> safe failure reply
    monkeypatch.setattr(
        bot,
        "get_gemini_client",
        lambda: SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda model, contents: SimpleNamespace(text="   ")
            )
        ),
    )
    u_empty = _make_photo_update(chat_id, message_id=604)
    asyncio.run(bot.on_photo(u_empty, _make_context()))
    assert "Photo was saved, but quotation reading failed" in u_empty.message.reply_text.call_args[0][0]


# ============================================================
# 9. WHATSAPP PARSER PARITY & RETRY TESTS (MOCKED)
# ============================================================


def test_whatsapp_completion_parser_parity_and_preserves_existing_fields(isolated_db, monkeypatch):
    import whatsapp_app

    monkeypatch.setattr(whatsapp_app, "WA_SEND_MODE", "mock")

    # Parser parity checks
    p1 = whatsapp_app.parse_completion_message("GST is extra")
    assert p1["gst"] == "Extra"
    assert p1["gst_rate"] is None

    p2 = whatsapp_app.parse_completion_message("GST: Extra 18%, Transport: ₹1200")
    assert p2["gst"] == "Extra"
    assert p2["gst_rate"] == 18.0
    assert p2["transport"] == 1200.0

    # Never invent GST status from percentage alone
    p3 = whatsapp_app.parse_completion_message("18%")
    assert p3["gst"] is None
    assert p3["gst_rate"] == 18.0

    sender = "+919855551234"
    sup_id = supplier_service.register_supplier("Meera", "Meera Alloys", sender)

    # Multi-turn incomplete quote preserving transport_status="EXTRA_AMOUNT_PENDING"
    r1 = asyncio.run(
        whatsapp_app.process_incoming_text(
            sender,
            "Mild Steel Sheet, Transport: Extra (as applicable)",
            source_message_id="wamid.WA_TURN1",
        )
    )
    assert "STILL REQUIRED" in r1

    r2 = asyncio.run(
        whatsapp_app.process_incoming_text(
            sender,
            "100 kg, Rs 65/kg, GST: 18%",
            source_message_id="wamid.WA_TURN2",
        )
    )
    assert "QUOTATION SAVED AS INCOMPLETE" in r2
    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    qid = quotes[0]["id"]
    assert quotes[0]["supplier_id"] == sup_id
    assert quotes[0]["transport_status"] == "EXTRA_AMOUNT_PENDING"
    assert quotes[0]["gst_rate"] == 18.0

    # Follow-up 1: "GST is extra" -> updates same row, preserves gst_rate=18.0, still needs Transport
    r3 = asyncio.run(
        whatsapp_app.process_incoming_text(
            sender,
            "GST is extra",
            source_message_id="wamid.WA_COMP1",
        )
    )
    assert "QUOTATION COMPLETION IN PROGRESS" in r3
    assert "Transport" in r3
    mid = quotation_service.get_quotation_by_id(qid)
    assert mid["status"] == "INCOMPLETE"
    assert mid["gst"] == "Extra"
    assert mid["gst_rate"] == 18.0

    # Follow-up 2: "Transport: 1200" -> completes same row without duplicates
    r4 = asyncio.run(
        whatsapp_app.process_incoming_text(
            sender,
            "Transport: 1200",
            source_message_id="wamid.WA_COMP2",
        )
    )
    assert "QUOTATION COMPLETED SUCCESSFULLY" in r4
    assert "No duplicate was created" in r4

    all_quotes = quotation_service.get_all_quotations()
    assert len(all_quotes) == 1
    assert all_quotes[0]["id"] == qid
    assert all_quotes[0]["status"] == "COMPLETE"
    assert all_quotes[0]["gst"] == "Extra"
    assert all_quotes[0]["gst_rate"] == 18.0
    assert all_quotes[0]["transport"] == 1200.0


def test_whatsapp_completion_webhook_retry_does_not_duplicate(isolated_db, monkeypatch):
    import whatsapp_app

    monkeypatch.setattr(whatsapp_app, "WA_SEND_MODE", "mock")
    sender = "test_wa_comp_retry"

    def make_payload(msg_id, body):
        return {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "field": "messages",
                    "value": {
                        "messages": [{
                            "from": sender,
                            "id": msg_id,
                            "type": "text",
                            "text": {"body": body},
                        }]
                    },
                }]
            }],
        }

    # Initial incomplete quote (missing GST status, has 18% and Transport 1200)
    asyncio.run(
        whatsapp_app.process_webhook_payload(
            make_payload("wamid.INIT_01", "Mild Steel Sheet, 100 kg, Rs 65/kg, GST: 18%, Transport: 1200")
        )
    )
    assert len(quotation_service.get_all_quotations()) == 1
    assert quotation_service.get_all_quotations()[0]["status"] == "INCOMPLETE"

    # Simulate reply failure on first completion webhook delivery, then retry same webhook
    attempts = {"count": 0}
    orig_reply = whatsapp_app.reply_to_sender

    async def flaky_reply(recipient, message):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("Simulated WhatsApp reply failure")
        return await orig_reply(recipient, message)

    monkeypatch.setattr(whatsapp_app, "reply_to_sender", flaky_reply)

    comp_payload = make_payload("wamid.COMP_01", "GST is extra")
    with pytest.raises(RuntimeError, match="reply delivery failed"):
        asyncio.run(whatsapp_app.process_webhook_payload(comp_payload))

    # Retry same webhook payload -> recovers event without re-running or duplicating
    asyncio.run(whatsapp_app.process_webhook_payload(comp_payload))

    quotes = quotation_service.get_all_quotations()
    assert len(quotes) == 1
    assert quotes[0]["status"] == "COMPLETE"
    assert quotes[0]["gst"] == "Extra"
    assert quotes[0]["gst_rate"] == 18.0
    assert quotes[0]["transport"] == 1200.0
    assert attempts["count"] == 2
