"""Isolated tests for AMBIGUOUS RFQ delivery reporting and /resendrfq manual resolution.

All tests use temporary SQLite databases under ``tmp_path`` and mocked Telegram calls.
Production ``assistant.db`` is never accessed.
"""

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import database
import rfq_service
import supplier_service


OWNER_ID = 999111
NON_OWNER_ID = 888222


def _init_temp_db(tmp_path, monkeypatch, name="ambiguous_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_ID))
    database.initialize_database()
    return db_file


def _make_update(chat_id, *, text="", user_id=None, chat_type="private"):
    resolved_user_id = chat_id if user_id is None else user_id
    msg = SimpleNamespace(
        chat_id=chat_id,
        text=text,
        reply_text=AsyncMock(),
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(id=resolved_user_id, is_bot=False),
        message=msg,
    )


def _make_context(args=None, send_side_effect=None):
    return SimpleNamespace(
        args=list(args or []),
        user_data={},
        bot=SimpleNamespace(
            send_message=AsyncMock(side_effect=send_side_effect),
        ),
    )


def _register_opted_in_supplier(name, company, phone, chat_id, lang="en"):
    sup_id = supplier_service.register_supplier(name, company, phone, telegram_chat_id=chat_id)
    supplier_service.record_supplier_opt_in(chat_id)
    if lang != "en":
        supplier_service.set_supplier_language(sup_id, lang, OWNER_ID)
    return sup_id


def test_01_rfq_deliveries_additive_migration_idempotent_on_old_schema(tmp_path, monkeypatch):
    db_file = tmp_path / "old_rfq_deliveries.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE rfqs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_telegram_id INTEGER NOT NULL,
            material TEXT NOT NULL,
            quantity TEXT NOT NULL,
            specifications TEXT,
            required_by_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT
        );
        CREATE TABLE rfq_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rfq_id INTEGER NOT NULL,
            supplier_id INTEGER NOT NULL,
            supplier_name TEXT NOT NULL,
            telegram_chat_id INTEGER NOT NULL,
            delivery_status TEXT NOT NULL,
            error_message TEXT,
            sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO rfqs (owner_telegram_id, material, quantity, specifications, required_by_date, status)
        VALUES (999111, 'Steel Sheet', '100 kg', '2mm', '2026-12-28', 'AMBIGUOUS');
        INSERT INTO rfq_deliveries (rfq_id, supplier_id, supplier_name, telegram_chat_id, delivery_status, error_message)
        VALUES (1, 10, 'Legacy Metals', 610010, 'AMBIGUOUS', 'Timed out');
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.initialize_database()
    database.initialize_database()  # idempotent second run

    deliveries = rfq_service.get_rfq_deliveries(1)
    assert len(deliveries) == 1
    assert deliveries[0]["delivery_status"] == "AMBIGUOUS"
    assert deliveries[0]["attempt_type"] == "INITIAL"
    assert deliveries[0]["parent_delivery_id"] is None


def test_02_owner_receives_clear_ambiguous_warning_and_rfqs_never_marks_sent(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_amb = _register_opted_in_supplier("Amb", "Amb Metals", "+919822000001", 620001)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "Copper Rod", "50 kg", "10mm", "2026-12-28")

    async def timeout_send(chat_id, text):
        raise TimeoutError("Read timed out after Telegram send")

    ctx = _make_context(send_side_effect=timeout_send)
    upd = _make_update(OWNER_ID)
    asyncio.run(bot._finalize_rfq_send(upd, ctx, rfq["id"]))

    reply = upd.message.reply_text.call_args[0][0]
    assert f"Status: AMBIGUOUS" in reply
    assert f"Status: SENT" not in reply
    assert "Summary: Sent: 0, Failed: 0, Ambiguous: 1" in reply
    assert f"Supplier #{s_amb}" in reply
    assert "contact" in reply.lower()
    assert f"/resendrfq {rfq['id']}" in reply

    stored = rfq_service.get_rfq_by_id(rfq["id"])
    assert stored["status"] == "AMBIGUOUS"

    # /rfqs command accurately shows AMBIGUOUS and never marks SENT
    upd_list = _make_update(OWNER_ID)
    asyncio.run(bot.list_rfqs_command(upd_list, _make_context()))
    rfqs_msg = upd_list.message.reply_text.call_args[0][0]
    assert "Status: AMBIGUOUS" in rfqs_msg
    assert "Sent: 0, Failed: 0, Ambiguous: 1" in rfqs_msg
    assert "Status: SENT" not in rfqs_msg


def test_03_resendrfq_non_owner_and_group_chat_refused(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_amb = _register_opted_in_supplier("Amb", "Amb Metals", "+919822000002", 620002)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "MS Sheet", "100 kg", "2mm", "2026-12-28")

    async def timeout_send(chat_id, text):
        raise TimeoutError("Read timed out")

    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, timeout_send))

    # Non-owner refused at bot command
    ctx = _make_context(args=[str(rfq["id"]), str(s_amb)])
    upd_non_owner = _make_update(NON_OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_non_owner, ctx))
    assert "authorized" in upd_non_owner.message.reply_text.call_args[0][0].lower()
    assert ctx.bot.send_message.await_count == 0

    # Owner in a group chat refused (e17cfe2 private chat protection)
    upd_group = _make_update(chat_id=-100555, user_id=OWNER_ID, chat_type="group")
    asyncio.run(bot.resend_rfq_command(upd_group, ctx))
    assert "unauthorized" in upd_group.message.reply_text.call_args[0][0].lower()
    assert ctx.bot.send_message.await_count == 0

    # Non-owner refused at service layer
    with pytest.raises(PermissionError):
        asyncio.run(
            rfq_service.manual_resend_rfq_delivery(
                rfq["id"],
                s_amb,
                NON_OWNER_ID,
                AsyncMock(),
                confirmed=True,
            )
        )


def test_04_resendrfq_requires_explicit_confirmation_and_supports_cancel(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_amb = _register_opted_in_supplier("Amb", "Amb Metals", "+919822000003", 620003)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "MS Angle", "80 kg", "4mm", "2026-12-28")

    async def timeout_send(chat_id, text):
        raise TimeoutError("Timed out")

    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, timeout_send))

    # Service-layer unconfirmed call rejected
    spy = AsyncMock()
    with pytest.raises(ValueError, match="confirmation"):
        asyncio.run(
            rfq_service.manual_resend_rfq_delivery(
                rfq["id"],
                s_amb,
                OWNER_ID,
                spy,
                confirmed=False,
            )
        )
    assert spy.await_count == 0

    # Bot step 1: /resendrfq <rfq_id> <supplier_id> asks confirmation and warns to contact supplier first
    ctx = _make_context(args=[str(rfq["id"]), str(s_amb)])
    upd_prompt = _make_update(OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_prompt, ctx))
    prompt_text = upd_prompt.message.reply_text.call_args[0][0]
    assert "MANUAL RESEND CONFIRMATION" in prompt_text
    assert "Contact the supplier first to check whether the original RFQ arrived" in prompt_text
    assert ctx.bot.send_message.await_count == 0
    assert ctx.user_data["pending_resend_rfq"] == {"rfq_id": rfq["id"], "supplier_id": s_amb}

    # Even "/resendrfq <id> <sup_id> confirm" without prior prompt does not bypass warning
    fresh_ctx = _make_context(args=[str(rfq["id"]), str(s_amb), "confirm"])
    upd_direct = _make_update(OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_direct, fresh_ctx))
    assert "MANUAL RESEND CONFIRMATION" in upd_direct.message.reply_text.call_args[0][0]
    assert fresh_ctx.bot.send_message.await_count == 0

    # CANCEL aborts cleanly without sending
    upd_cancel = _make_update(OWNER_ID, text="CANCEL")
    asyncio.run(bot.on_text(upd_cancel, ctx))
    assert "cancelled" in upd_cancel.message.reply_text.call_args[0][0].lower()
    assert ctx.bot.send_message.await_count == 0
    assert "pending_resend_rfq" not in ctx.user_data


def test_05_only_ambiguous_allowed_and_sent_or_failed_refused(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_sent = _register_opted_in_supplier("Sent", "Sent Steels", "+919822000011", 620011)
    s_fail = _register_opted_in_supplier("Fail", "Failed Steels", "+919822000012", 620012)
    s_amb = _register_opted_in_supplier("Amb", "Ambiguous Steels", "+919822000013", 620013, lang="hi")

    rfq = rfq_service.create_rfq_draft(OWNER_ID, "SS Coil", "300 kg", "304", "2026-12-29")

    async def mixed_send(chat_id, text):
        if chat_id == 620012:
            raise ValueError("Forbidden: bot blocked by user")
        if chat_id == 620013:
            raise TimeoutError("Timed out reading Telegram response")

    res = asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, mixed_send))
    assert res["status"] == "PARTIAL_FAILURE"

    # SENT supplier refused
    upd_sent = _make_update(OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_sent, _make_context(args=[str(rfq["id"]), str(s_sent)])))
    assert "SENT deliveries are never resent" in upd_sent.message.reply_text.call_args[0][0]

    # FAILED supplier refused and pointed to /retryrfq
    upd_fail = _make_update(OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_fail, _make_context(args=[str(rfq["id"]), str(s_fail)])))
    fail_msg = upd_fail.message.reply_text.call_args[0][0]
    assert "FAILED, not AMBIGUOUS" in fail_msg
    assert f"/retryrfq {rfq['id']}" in fail_msg


def test_06_single_manual_resend_success_recorded_and_preserves_history(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_sent = _register_opted_in_supplier("Sent", "Sent Metals", "+919822000021", 620021)
    s_amb = _register_opted_in_supplier("Amb", "Amb Metals", "+919822000022", 620022, lang="hi")
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "MS Plate", "250 kg", "6mm", "2026-12-29")

    async def initial_send(chat_id, text):
        if chat_id == 620022:
            raise TimeoutError("Read timed out")

    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, initial_send))

    # Step 1: owner initiates /resendrfq via fallback text command
    ctx = _make_context()
    upd_cmd = _make_update(OWNER_ID, text=f"/resendrfq {rfq['id']} {s_amb}")
    asyncio.run(bot.on_text(upd_cmd, ctx))
    assert ctx.bot.send_message.await_count == 0
    assert "MANUAL RESEND CONFIRMATION" in upd_cmd.message.reply_text.call_args[0][0]

    # Step 2: owner replies CONFIRM -> sends once in Hindi to s_amb ONLY
    upd_conf = _make_update(OWNER_ID, text="CONFIRM")
    asyncio.run(bot.on_text(upd_conf, ctx))
    assert ctx.bot.send_message.await_count == 1
    call = ctx.bot.send_message.await_args
    assert call.kwargs["chat_id"] == 620022
    assert "कोटेशन का अनुरोध" in call.kwargs["text"]

    conf_reply = upd_conf.message.reply_text.call_args[0][0]
    assert f"RFQ #{rfq['id']} MANUAL RESEND RESULT (RFQ Status: SENT)" in conf_reply
    assert "Manual Resend Outcome: SENT" in conf_reply
    assert "Counts: Sent: 2, Failed: 0, Ambiguous: 0" in conf_reply

    # History preserves BOTH initial AMBIGUOUS row and new MANUAL_RESEND SENT row, plus untouched SENT supplier
    deliveries = rfq_service.get_rfq_deliveries(rfq["id"])
    assert len(deliveries) == 3
    sent_sup_rows = [d for d in deliveries if d["supplier_id"] == s_sent]
    amb_sup_rows = [d for d in deliveries if d["supplier_id"] == s_amb]
    assert len(sent_sup_rows) == 1 and sent_sup_rows[0]["delivery_status"] == "SENT"
    assert len(amb_sup_rows) == 2
    assert amb_sup_rows[0]["delivery_status"] == "AMBIGUOUS"
    assert amb_sup_rows[0]["attempt_type"] == "INITIAL"
    assert amb_sup_rows[1]["delivery_status"] == "SENT"
    assert amb_sup_rows[1]["attempt_type"] == "MANUAL_RESEND"
    assert amb_sup_rows[1]["parent_delivery_id"] == amb_sup_rows[0]["id"]

    # Second manual resend attempt for same supplier is strictly blocked
    upd_second = _make_update(OWNER_ID)
    asyncio.run(bot.resend_rfq_command(upd_second, _make_context(args=[str(rfq["id"]), str(s_amb)])))
    assert "SENT deliveries are never resent" in upd_second.message.reply_text.call_args[0][0]


def test_07_only_one_manual_resend_allowed_even_after_failed_or_ambiguous_outcome(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_amb1 = _register_opted_in_supplier("Amb1", "Amb1 Co", "+919822000031", 620031)
    s_amb2 = _register_opted_in_supplier("Amb2", "Amb2 Co", "+919822000032", 620032)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "Aluminium Bar", "40 kg", "6061", "2026-12-29")

    async def timeout_both(chat_id, text):
        raise TimeoutError("Initial timeout")

    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, timeout_both))

    # Resend s_amb1 -> fails permanently; does NOT auto-retry; blocks 2nd manual resend AND blocks /retryrfq
    resend1_calls = 0

    async def permanent_fail(chat_id, text):
        nonlocal resend1_calls
        resend1_calls += 1
        raise ValueError("Forbidden: bot blocked")

    res1 = asyncio.run(
        rfq_service.manual_resend_rfq_delivery(rfq["id"], s_amb1, OWNER_ID, permanent_fail, confirmed=True)
    )
    assert resend1_calls == 1
    assert res1["outcome"] == "FAILED"
    assert res1["status"] == "PARTIAL_FAILURE"  # s_amb2 is still AMBIGUOUS
    assert res1["counts"] == {"sent": 0, "failed": 1, "ambiguous": 1}

    # Resend s_amb2 -> times out again (stays AMBIGUOUS); blocks 2nd manual resend
    async def timeout_again(chat_id, text):
        raise TimeoutError("Second timeout")

    res2 = asyncio.run(
        rfq_service.manual_resend_rfq_delivery(rfq["id"], s_amb2, OWNER_ID, timeout_again, confirmed=True)
    )
    assert res2["outcome"] == "AMBIGUOUS"
    assert res2["status"] == "PARTIAL_FAILURE"  # 1 failed, 1 ambiguous, 0 sent -> NOT SENT
    assert res2["counts"] == {"sent": 0, "failed": 1, "ambiguous": 1}

    # Second manual resend for EITHER supplier is rejected
    with pytest.raises(ValueError, match="Only one authorized manual resend"):
        rfq_service.prepare_manual_resend(rfq["id"], s_amb1, OWNER_ID)
    with pytest.raises(ValueError, match="Only one authorized manual resend"):
        rfq_service.prepare_manual_resend(rfq["id"], s_amb2, OWNER_ID)

    # Critical safety: /retryrfq STILL cannot auto-retry s_amb1 even though its manual resend FAILED,
    # because the preserved INITIAL AMBIGUOUS record remains in history.
    spy_retry = AsyncMock()
    retry_res = asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], OWNER_ID, spy_retry))
    assert spy_retry.await_count == 0
    assert retry_res["sent"] == []
    assert rfq_service.get_rfq_by_id(rfq["id"])["status"] != "SENT"


def test_08_mixed_statuses_and_rfqs_display_accurate_through_resolution_and_retry(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_sent = _register_opted_in_supplier("S1", "Alpha Metals", "+919822000041", 620041)
    s_fail = _register_opted_in_supplier("S2", "Beta Steels", "+919822000042", 620042)
    s_amb = _register_opted_in_supplier("S3", "Gamma Alloys", "+919822000043", 620043)

    rfq = rfq_service.create_rfq_draft(OWNER_ID, "Brass Pipe", "120 kg", "25mm", "2026-12-30")

    async def mixed_initial(chat_id, text):
        if chat_id == 620042:
            raise ValueError("Temporary reject")
        if chat_id == 620043:
            raise TimeoutError("Timed out")

    init_res = asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, mixed_initial))
    assert init_res["status"] == "PARTIAL_FAILURE"

    upd_list = _make_update(OWNER_ID)
    asyncio.run(bot.list_rfqs_command(upd_list, _make_context()))
    assert "Status: PARTIAL_FAILURE (Sent: 1, Failed: 1, Ambiguous: 1)" in upd_list.message.reply_text.call_args[0][0]

    # /retryrfq recovers s_fail only; s_amb stays AMBIGUOUS so status stays PARTIAL_FAILURE
    async def retry_ok(chat_id, text):
        return None

    retry_res = asyncio.run(rfq_service.retry_failed_rfq_deliveries(rfq["id"], OWNER_ID, retry_ok))
    assert [x["supplier_id"] for x in retry_res["sent"]] == [s_fail]
    assert retry_res["status"] == "PARTIAL_FAILURE"

    asyncio.run(bot.list_rfqs_command(upd_list, _make_context()))
    assert "Status: PARTIAL_FAILURE (Sent: 2, Failed: 0, Ambiguous: 1)" in upd_list.message.reply_text.call_args[0][0]

    # Confirmed manual resend for s_amb succeeds -> transitions to SENT (3/3)
    res_manual = asyncio.run(
        rfq_service.manual_resend_rfq_delivery(rfq["id"], s_amb, OWNER_ID, retry_ok, confirmed=True)
    )
    assert res_manual["status"] == "SENT"
    assert res_manual["counts"] == {"sent": 3, "failed": 0, "ambiguous": 0}

    asyncio.run(bot.list_rfqs_command(upd_list, _make_context()))
    assert "Status: SENT (Sent: 3, Failed: 0, Ambiguous: 0)" in upd_list.message.reply_text.call_args[0][0]
