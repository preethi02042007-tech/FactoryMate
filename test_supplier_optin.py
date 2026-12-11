"""Isolated automated tests for B2: supplier opt-in, opt-out, language, and RFQ restriction.

All tests construct temporary SQLite fixture databases under pytest's ``tmp_path``
and never open, read, hash, or modify production data.
"""

import asyncio
import json
import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import database
import message_service
import quotation_service
import rfq_service
import supplier_service
from savings import generate_telegram_savings_report

OWNER_CHAT_ID = 999001


def _init_temp_db(tmp_path, monkeypatch, name="b2_optin_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_CHAT_ID))
    database.initialize_database()
    return db_file


def _make_update(
    chat_id,
    text="",
    message_id=101,
    *,
    chat_type="private",
    user_id=None,
    is_bot=False,
    username="some_user",
    first_name="Some Name",
):
    reply_mock = AsyncMock()
    resolved_user_id = chat_id if user_id is None else user_id
    message = SimpleNamespace(
        chat_id=chat_id,
        text=text,
        message_id=message_id,
        reply_text=reply_mock,
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(
            id=resolved_user_id,
            is_bot=is_bot,
            username=username,
            first_name=first_name,
        ),
        message=message,
    )


def _make_context(args=None, user_data=None):
    return SimpleNamespace(
        args=list(args or []),
        user_data={} if user_data is None else user_data,
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


def _build_old_schema_db(db_file):
    """Build an isolated legacy 6-column suppliers DB (plus pre-existing tables) in tmp_path."""

    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE suppliers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_name TEXT NOT NULL,
                company_name TEXT,
                phone_number TEXT,
                telegram_chat_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE quotations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                supplier TEXT,
                material TEXT,
                quantity_kg REAL,
                price_per_kg REAL,
                gst TEXT,
                gst_rate REAL,
                transport REAL,
                original_message TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP,
                supplier_id INTEGER,
                telegram_chat_id INTEGER,
                status TEXT NOT NULL DEFAULT 'INCOMPLETE',
                missing_fields TEXT,
                transport_status TEXT,
                source_channel TEXT NOT NULL DEFAULT 'telegram',
                sender_id TEXT,
                source_message_id TEXT,
                rfq_id INTEGER
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                direction TEXT,
                kind TEXT,
                text TEXT,
                file_path TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP,
                channel TEXT NOT NULL DEFAULT 'telegram',
                sender_id TEXT,
                provider_message_id TEXT,
                processing_status TEXT NOT NULL DEFAULT 'PROCESSED',
                processing_attempts INTEGER NOT NULL DEFAULT 0,
                processing_started_at TEXT,
                processed_at TEXT,
                last_error TEXT
            );
            CREATE TABLE owner_quote_settings (
                owner_telegram_id INTEGER PRIMARY KEY,
                hourly_rate TEXT NOT NULL DEFAULT '250.00',
                power_cost_per_hour TEXT NOT NULL DEFAULT '60.00',
                default_waste_pct TEXT NOT NULL DEFAULT '5.00',
                default_rework_pct TEXT NOT NULL DEFAULT '2.00',
                target_margin_pct TEXT NOT NULL DEFAULT '25.00',
                min_margin_pct TEXT NOT NULL DEFAULT '15.00',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE customer_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_telegram_id INTEGER NOT NULL,
                customer_label TEXT,
                material TEXT NOT NULL,
                specifications TEXT,
                quantity_kg TEXT NOT NULL,
                hours_estimate TEXT NOT NULL,
                deadline TEXT,
                material_rate_per_kg TEXT NOT NULL,
                rate_source TEXT,
                rate_supplier TEXT,
                rate_date TEXT,
                rate_is_stale INTEGER NOT NULL DEFAULT 0,
                hourly_rate TEXT NOT NULL,
                power_cost_per_hour TEXT NOT NULL,
                waste_pct TEXT NOT NULL,
                rework_pct TEXT NOT NULL,
                packing_cost TEXT NOT NULL DEFAULT '0.00',
                transport_cost TEXT NOT NULL DEFAULT '0.00',
                overhead_cost TEXT NOT NULL DEFAULT '0.00',
                target_margin_pct TEXT NOT NULL,
                min_margin_pct TEXT NOT NULL,
                material_cost TEXT NOT NULL,
                waste_cost TEXT NOT NULL,
                labour_cost TEXT NOT NULL,
                power_cost TEXT NOT NULL,
                rework_cost TEXT NOT NULL,
                total_cost TEXT NOT NULL,
                suggested_price TEXT NOT NULL,
                minimum_safe_price TEXT NOT NULL,
                proposed_price TEXT,
                actual_margin_pct TEXT,
                shortfall TEXT,
                loss_amount TEXT,
                guardrail_status TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'DRAFT',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                decided_at TEXT
            );
            CREATE TABLE quote_margin_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quote_id INTEGER NOT NULL,
                owner_telegram_id INTEGER NOT NULL,
                price TEXT NOT NULL,
                margin_pct TEXT,
                shortfall TEXT NOT NULL,
                loss_amount TEXT NOT NULL DEFAULT '0.00',
                override_type TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE buyer_enquiries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_telegram_id INTEGER NOT NULL,
                raw_text TEXT NOT NULL,
                extracted_json TEXT NOT NULL,
                missing_fields_json TEXT NOT NULL,
                questions_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'DRAFT',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                decided_at TEXT
            );
            INSERT INTO suppliers (id, supplier_name, company_name, phone_number, telegram_chat_id)
                VALUES
                    (1, 'Ravi', 'Ravi Metals', '+919811111111', 555001),
                    (2, 'Meera', 'Meera Alloys', '+919822222222', NULL),
                    (3, 'SAMPLE Supplier', 'SAMPLE Corp', '+919833333333', 555003);
            """
        )
        conn.commit()


# ============================================================
# DATABASE & MIGRATION TESTS
# ============================================================


def test_01_old_schema_migration_backup_defaults_and_idempotency(tmp_path, monkeypatch):
    """Covers reqs #1-6: old schema migration, backup, row/ID preservation, defaults, idempotency."""

    db_file = tmp_path / "legacy_suppliers.db"
    _build_old_schema_db(db_file)

    with sqlite3.connect(db_file) as conn:
        pre_count = conn.execute("SELECT COUNT(*) FROM suppliers").fetchone()[0]
        pre_rows = conn.execute(
            "SELECT id, supplier_name, company_name, phone_number, telegram_chat_id FROM suppliers ORDER BY id"
        ).fetchall()
    assert pre_count == 3

    backups = []
    orig_backup = database.backup_database_file

    def tracked_backup(db_path=None, label="before_migration"):
        bpath = orig_backup(db_path=db_path, label=label)
        backups.append((bpath, label))
        return bpath

    monkeypatch.setattr(database, "backup_database_file", tracked_backup)
    monkeypatch.setattr(database, "DB_PATH", db_file)

    database.initialize_database()

    assert len(backups) == 1
    assert backups[0][1] == "before_supplier_optin_migration"
    assert backups[0][0].exists()
    with sqlite3.connect(f"file:{backups[0][0]}?mode=ro", uri=True) as bconn:
        assert bconn.execute("PRAGMA quick_check").fetchone()[0] == "ok"

    with sqlite3.connect(db_file) as conn:
        conn.row_factory = sqlite3.Row
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(suppliers)").fetchall()]
        assert "opted_in" in cols
        assert "opt_in_confirmed_at" in cols
        assert "preferred_language" in cols

        post_rows = conn.execute("SELECT * FROM suppliers ORDER BY id").fetchall()
        assert len(post_rows) == pre_count
        for pre, post in zip(pre_rows, post_rows):
            assert tuple(pre) == (
                post["id"],
                post["supplier_name"],
                post["company_name"],
                post["phone_number"],
                post["telegram_chat_id"],
            )
            assert post["opted_in"] == 0
            assert post["opt_in_confirmed_at"] is None
            assert post["preferred_language"] == "en"

    # New supplier also defaults to opted_in = 0, opt_in_confirmed_at = None, preferred_language = 'en'
    new_id = supplier_service.register_supplier("Kiran", "Kiran Steels", "+919844444444")
    new_sup = supplier_service.get_supplier_by_id(new_id)
    assert new_sup["opted_in"] == 0
    assert new_sup["opt_in_confirmed_at"] is None
    assert new_sup["preferred_language"] == "en"

    # Second migration run is idempotent and needs no additional backup
    database.initialize_database()
    assert len(backups) == 1
    with sqlite3.connect(db_file) as conn:
        assert conn.execute("SELECT COUNT(*) FROM suppliers").fetchone()[0] == 4


def test_02_preferred_language_check_constraint_rejects_invalid(tmp_path, monkeypatch):
    """Covers req #7: SQLite CHECK constraint and service reject invalid preferred_language."""

    db_file = tmp_path / "lang_check_migration.db"
    _build_old_schema_db(db_file)
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_CHAT_ID))
    database.initialize_database()

    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE suppliers SET preferred_language = 'hi' WHERE id = 1")
        conn.execute("UPDATE suppliers SET preferred_language = 'en' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE suppliers SET preferred_language = 'fr' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO suppliers (supplier_name, preferred_language) VALUES ('BadLang', 'ta')"
            )

    for bad_lang in ("fr", "kn", "english", "", None):
        with pytest.raises(ValueError, match="en|hi"):
            supplier_service.set_supplier_language(1, bad_lang, OWNER_CHAT_ID)


# ============================================================
# OWNER COMMAND TESTS (/inviteoptin, /optout, /setlang)
# ============================================================


def test_03_invite_text_privacy_and_owner_inviteoptin(tmp_path, monkeypatch):
    """Covers reqs #8, #9 + exact invitation text & privacy."""

    _init_temp_db(tmp_path, monkeypatch)
    owner_phone = "+919900000001"
    monkeypatch.setenv("OWNER_PHONE", owner_phone)

    sup1 = supplier_service.register_supplier(
        "Alpha Contact", "Alpha Steels", "+919811111111", telegram_chat_id=555101
    )
    sup2 = supplier_service.register_supplier(
        "Secret Beta", "Beta Secret Alloys", "+919822222222", telegram_chat_id=555102
    )
    unlinked = supplier_service.register_supplier("Unlinked Contact", "No TG Traders", "+919833333333")

    # Add sensitive quotation rate for sup2 to verify invite never leaks competitor rates/names
    quotation_service.save_quotation(
        "Beta Secret Alloys", "Mild Steel Sheet", 100, 62, "Extra", 18, 900, supplier_id=sup2
    )

    invite_text = supplier_service.build_optin_invitation_message()
    lower = invite_text.lower()
    assert "voluntary" in lower
    assert "does not opt you in" in lower
    assert "OPTIN" in invite_text
    assert "STOP" in invite_text
    for forbidden in (
        "62", "900", "Beta Secret", "Secret Beta", owner_phone, "+919822222222", "+919811111111"
    ):
        assert forbidden not in invite_text

    # Owner sends /inviteoptin 1
    ctx = _make_context(args=[str(sup1)])
    upd = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.invite_optin_command(upd, ctx))

    assert ctx.bot.send_message.await_count == 1
    assert ctx.bot.send_message.await_args.kwargs["chat_id"] == 555101
    assert ctx.bot.send_message.await_args.kwargs["text"] == invite_text
    assert "opted out until they reply OPTIN" in upd.message.reply_text.call_args[0][0]
    assert "555101" not in upd.message.reply_text.call_args[0][0]
    assert "****5101" in upd.message.reply_text.call_args[0][0]

    # Invite must NOT auto-opt-in sup1 or invite sup2/unlinked
    assert supplier_service.get_supplier_by_id(sup1)["opted_in"] == 0
    assert supplier_service.get_supplier_by_id(sup1)["opt_in_confirmed_at"] is None
    assert supplier_service.get_supplier_by_id(sup2)["opted_in"] == 0

    # Unlinked supplier refused without sending
    ctx_unlinked = _make_context(args=[str(unlinked)])
    upd_unlinked = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.invite_optin_command(upd_unlinked, ctx_unlinked))
    assert ctx_unlinked.bot.send_message.await_count == 0
    assert "does not have a linked Telegram chat ID" in upd_unlinked.message.reply_text.call_args[0][0]

    # Non-existent or invalid ID refused
    upd_bad = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.invite_optin_command(upd_bad, _make_context(args=["99999"])))
    assert "not found" in upd_bad.message.reply_text.call_args[0][0]

    # Send failure handled safely and reported
    ctx_fail = _make_context(args=[str(sup1)])
    ctx_fail.bot.send_message = AsyncMock(side_effect=RuntimeError("Telegram unreachable"))
    upd_fail = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.invite_optin_command(upd_fail, ctx_fail))
    assert "Failed to deliver opt-in invitation" in upd_fail.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup1)["opted_in"] == 0


def test_04_owner_optout_preserves_timestamp_and_logs_audit(tmp_path, monkeypatch):
    """Covers req #10 + consent timestamp preservation."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111112", telegram_chat_id=555112
    )
    optin_res = supplier_service.record_supplier_opt_in(555112)
    confirmed_ts = optin_res["supplier"]["opt_in_confirmed_at"]
    assert confirmed_ts is not None

    ctx = _make_context(args=[str(sup_id)])
    upd = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.opt_out_command(upd, ctx))

    assert ctx.bot.send_message.await_count == 0
    assert "opted out of RFQs" in upd.message.reply_text.call_args[0][0]

    after = supplier_service.get_supplier_by_id(sup_id)
    assert after["opted_in"] == 0
    assert after["opt_in_confirmed_at"] == confirmed_ts


def test_05_owner_setlang_en_hi_and_invalid_rejected(tmp_path, monkeypatch):
    """Covers reqs #11, #12 + invalid language rejection without modifying other fields."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111113", telegram_chat_id=555113
    )

    upd_hi = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.set_lang_command(upd_hi, _make_context(args=[str(sup_id), "HI"])))
    assert "'hi'" in upd_hi.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["preferred_language"] == "hi"
    assert supplier_service.get_supplier_by_id(sup_id)["opted_in"] == 0

    upd_en = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.set_lang_command(upd_en, _make_context(args=[str(sup_id), "en"])))
    assert "'en'" in upd_en.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["preferred_language"] == "en"

    upd_bad = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.set_lang_command(upd_bad, _make_context(args=[str(sup_id), "fr"])))
    assert "Use: /setlang <supplier_id> en|hi" in upd_bad.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["preferred_language"] == "en"


def test_06_non_owner_refused_for_inviteoptin_optout_and_setlang(tmp_path, monkeypatch):
    """Covers reqs #13, #14, #15 + e17cfe2 private-chat owner enforcement and fallback dispatch."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111114", telegram_chat_id=555114
    )
    supplier_service.record_supplier_opt_in(555114)

    for fn, args in (
        (bot.invite_optin_command, [str(sup_id)]),
        (bot.opt_out_command, [str(sup_id)]),
        (bot.set_lang_command, [str(sup_id), "hi"]),
    ):
        # Non-owner private chat
        upd1 = _make_update(888777)
        ctx1 = _make_context(args=args)
        asyncio.run(fn(upd1, ctx1))
        assert "Unauthorized" in upd1.message.reply_text.call_args[0][0]
        assert ctx1.bot.send_message.await_count == 0

        # Owner ID in a group chat (e17cfe2 check)
        upd2 = _make_update(OWNER_CHAT_ID, chat_type="group")
        ctx2 = _make_context(args=args)
        asyncio.run(fn(upd2, ctx2))
        assert "Unauthorized" in upd2.message.reply_text.call_args[0][0]

    # Fallback slash command dispatch rejects non-owner and accepts owner
    upd_fb_bad = _make_update(888777, text=f" /setlang {sup_id} hi")
    asyncio.run(bot.on_text(upd_fb_bad, _make_context()))
    assert "Unauthorized" in upd_fb_bad.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["preferred_language"] == "en"

    upd_fb_ok = _make_update(OWNER_CHAT_ID, text=f" /setlang {sup_id} hi")
    asyncio.run(bot.on_text(upd_fb_ok, _make_context()))
    assert "'hi'" in upd_fb_ok.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["preferred_language"] == "hi"


# ============================================================
# SUPPLIER CONSENT (OPTIN / STOP) & ROUTING TESTS
# ============================================================


def test_07_supplier_optin_and_confirm_optin_idempotent_and_logged(tmp_path, monkeypatch):
    """Covers reqs #16, #17, #18: linked supplier OPTIN/CONFIRM OPTIN, UTC timestamp, idempotent, no auto-RFQ."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111115", telegram_chat_id=555115
    )

    ctx = _make_context()
    upd1 = _make_update(555115, text="  optin  ")
    asyncio.run(bot.on_text(upd1, ctx))
    assert upd1.message.reply_text.call_args[0][0] == supplier_service.CONSENT_OPTIN_REPLY
    assert ctx.bot.send_message.await_count == 0

    row1 = supplier_service.get_supplier_by_id(sup_id)
    assert row1["opted_in"] == 1
    ts1 = row1["opt_in_confirmed_at"]
    assert ts1 is not None

    # Repeated CONFIRM OPTIN is safe and idempotent
    upd2 = _make_update(555115, text="CONFIRM   OPTIN")
    asyncio.run(bot.on_text(upd2, ctx))
    assert upd2.message.reply_text.call_args[0][0] == supplier_service.CONSENT_OPTIN_REPLY
    row2 = supplier_service.get_supplier_by_id(sup_id)
    assert row2["opted_in"] == 1
    assert row2["opt_in_confirmed_at"] == ts1


def test_08_wrong_unlinked_or_ambiguous_account_cannot_optin(tmp_path, monkeypatch, caplog):
    """Covers reqs #19, #20 + spoofing & ambiguous-link logging without modifying DB."""

    db_file = _init_temp_db(tmp_path, monkeypatch)
    sup1 = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111116", telegram_chat_id=555116
    )

    caplog.set_level(logging.INFO)

    # Wrong/unlinked account using matching display name & username cannot opt in sup1
    upd_spoof = _make_update(
        666999,
        text="OPTIN",
        username="ravi_metals",
        first_name="Ravi",
    )
    asyncio.run(bot.on_text(upd_spoof, _make_context()))
    assert upd_spoof.message.reply_text.call_count == 0
    assert supplier_service.get_supplier_by_id(sup1)["opted_in"] == 0
    assert "666999" not in caplog.text
    assert "****6999" in caplog.text

    # Mismatched effective_user.id vs effective_chat.id cannot opt in
    upd_mismatch = _make_update(555116, text="OPTIN", user_id=666999)
    asyncio.run(bot.on_text(upd_mismatch, _make_context()))
    assert upd_mismatch.message.reply_text.call_count == 0
    assert supplier_service.get_supplier_by_id(sup1)["opted_in"] == 0

    # Ambiguous duplicate telegram_chat_id (legacy DB anomaly) is rejected safely
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "INSERT INTO suppliers (supplier_name, telegram_chat_id) VALUES ('Dup', 555116)"
        )
        conn.commit()
    upd_ambig = _make_update(555116, text="OPTIN")
    asyncio.run(bot.on_text(upd_ambig, _make_context()))
    assert upd_ambig.message.reply_text.call_count == 0
    assert supplier_service.get_supplier_by_id(sup1)["opted_in"] == 0
    assert "ambiguous_link" in caplog.text


def test_09_supplier_stop_opts_out_preserves_timestamp_and_idempotent(tmp_path, monkeypatch):
    """Covers reqs #21, #22, #23: STOP sets opted_in=0, preserves opt_in_confirmed_at, idempotent."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111117", telegram_chat_id=555117
    )
    optin = supplier_service.record_supplier_opt_in(555117)
    confirmed_ts = optin["supplier"]["opt_in_confirmed_at"]

    upd1 = _make_update(555117, text=" stop ")
    asyncio.run(bot.on_text(upd1, _make_context()))
    assert upd1.message.reply_text.call_args[0][0] == supplier_service.CONSENT_STOP_REPLY

    row1 = supplier_service.get_supplier_by_id(sup_id)
    assert row1["opted_in"] == 0
    assert row1["opt_in_confirmed_at"] == confirmed_ts

    # Repeated STOP is safe and idempotent
    upd2 = _make_update(555117, text="STOP")
    asyncio.run(bot.on_text(upd2, _make_context()))
    assert upd2.message.reply_text.call_args[0][0] == supplier_service.CONSENT_STOP_REPLY
    row2 = supplier_service.get_supplier_by_id(sup_id)
    assert row2["opted_in"] == 0
    assert row2["opt_in_confirmed_at"] == confirmed_ts


def test_10_stop_during_active_quote_clarification_preserves_quote_and_state(tmp_path, monkeypatch):
    """STOP during active quote clarification opts out, preserves quote & clarification state, exact reply."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111118", telegram_chat_id=555118
    )
    supplier_service.record_supplier_opt_in(555118)
    confirmed_ts = supplier_service.get_supplier_by_id(sup_id)["opt_in_confirmed_at"]

    ctx = _make_context()
    # Supplier submits an incomplete quote -> enters active clarification state
    u_quote = _make_update(555118, text="Mild Steel Sheet, 100 kg, Rs 65/kg")
    asyncio.run(bot.on_text(u_quote, ctx))

    active_qid = ctx.user_data.get("completion_quote_id")
    assert active_qid is not None
    pre_quote = quotation_service.get_quotation_by_id(active_qid)
    pre_details = dict(ctx.user_data["completion_details"])
    assert pre_quote["status"] == "INCOMPLETE"

    # Supplier sends STOP mid-clarification
    u_stop = _make_update(555118, text="STOP")
    asyncio.run(bot.on_text(u_stop, ctx))

    assert u_stop.message.reply_text.call_args[0][0] == "You are opted out of RFQs. Your open quote is unchanged."
    assert supplier_service.get_supplier_by_id(sup_id)["opted_in"] == 0
    assert supplier_service.get_supplier_by_id(sup_id)["opt_in_confirmed_at"] == confirmed_ts

    # Active quotation and clarification state remain intact & uncorrupted
    post_quote = quotation_service.get_quotation_by_id(active_qid)
    assert post_quote == pre_quote
    assert ctx.user_data.get("completion_quote_id") == active_qid
    assert ctx.user_data.get("completion_details") == pre_details

    # Excluded immediately from new RFQs
    recipients = rfq_service.get_eligible_rfq_recipients(OWNER_CHAT_ID)
    assert recipients["eligible"] == []
    assert any(
        item["supplier_id"] == sup_id and "not opted in" in item["reason"].lower()
        for item in recipients["excluded"]
    )


def test_11_owner_account_optin_and_stop_ignored_and_logged(tmp_path, monkeypatch, caplog):
    """Owner private chat sending OPTIN or STOP never modifies any supplier and is logged safely."""

    db_file = _init_temp_db(tmp_path, monkeypatch)
    sup_normal = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111119", telegram_chat_id=555119
    )
    # Even if a legacy colliding row existed with owner's Telegram ID, owner cannot opt in/out
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            "INSERT INTO suppliers (supplier_name, telegram_chat_id) VALUES ('LegacyOwnerClone', ?)",
            (OWNER_CHAT_ID,),
        )
        colliding_id = cur.lastrowid
        conn.commit()

    caplog.set_level(logging.INFO)
    for msg_text in ("OPTIN", "STOP"):
        upd = _make_update(OWNER_CHAT_ID, text=msg_text)
        asyncio.run(bot.on_text(upd, _make_context()))
        assert upd.message.reply_text.call_count == 0
        assert supplier_service.get_supplier_by_id(sup_normal)["opted_in"] == 0
        assert supplier_service.get_supplier_by_id(colliding_id)["opted_in"] == 0
        assert quotation_service.get_all_quotations() == []

    # Direct service calls with owner ID also refuse & modify nothing
    res_in = supplier_service.record_supplier_opt_in(OWNER_CHAT_ID)
    res_out = supplier_service.record_supplier_opt_out(OWNER_CHAT_ID)
    assert res_in["accepted"] is False and res_in["reason"] == "owner_account"
    assert res_out["accepted"] is False and res_out["reason"] == "owner_account"
    assert str(OWNER_CHAT_ID) not in caplog.text


def test_12_wrong_or_unlinked_account_cannot_stop_supplier(tmp_path, monkeypatch, caplog):
    """Covers req #24: wrong/unlinked chat cannot opt out an opted-in supplier."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111120", telegram_chat_id=555120
    )
    supplier_service.record_supplier_opt_in(555120)

    caplog.set_level(logging.INFO)
    upd = _make_update(777888, text="STOP", username="Ravi", first_name="Ravi")
    asyncio.run(bot.on_text(upd, _make_context()))

    assert upd.message.reply_text.call_count == 0
    assert supplier_service.get_supplier_by_id(sup_id)["opted_in"] == 1
    assert "777888" not in caplog.text
    assert "****7888" in caplog.text


def test_13_unrelated_supplier_messages_and_completion_flow_unaffected(tmp_path, monkeypatch):
    """Covers req #25: quotations, completion follow-up, and /cancelquote work normally."""

    _init_temp_db(tmp_path, monkeypatch)
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", "+919811111121", telegram_chat_id=555121
    )
    supplier_service.record_supplier_opt_in(555121)

    ctx = _make_context()
    u1 = _make_update(555121, text="Mild Steel Sheet, 100 kg, Rs 65/kg")
    asyncio.run(bot.on_text(u1, ctx))
    assert "QUOTATION SAVED AS INCOMPLETE" in u1.message.reply_text.call_args[0][0]

    u2 = _make_update(555121, text="GST is extra 18%, Transport 900")
    asyncio.run(bot.on_text(u2, ctx))
    assert "QUOTATION COMPLETED SUCCESSFULLY" in u2.message.reply_text.call_args[0][0]
    assert supplier_service.get_supplier_by_id(sup_id)["opted_in"] == 1


def test_14_consent_audit_events_cover_all_four_actions_without_pii(tmp_path, monkeypatch, caplog):
    """Verifies all 4 audit events in messages (chat_id=None) + logging, and normal queries unaffected."""

    db_file = _init_temp_db(tmp_path, monkeypatch)
    sup_tg = 555122
    sup_phone = "+919811111122"
    sup_id = supplier_service.register_supplier(
        "Ravi", "Ravi Metals", sup_phone, telegram_chat_id=sup_tg
    )

    caplog.set_level(logging.INFO)

    # 1. Owner invitation sent
    upd_inv = _make_update(OWNER_CHAT_ID)
    asyncio.run(bot.invite_optin_command(upd_inv, _make_context(args=[str(sup_id)])))

    # 2. Supplier OPTIN accepted
    asyncio.run(bot.on_text(_make_update(sup_tg, text="OPTIN"), _make_context()))

    # 3. Supplier STOP accepted
    asyncio.run(bot.on_text(_make_update(sup_tg, text="STOP"), _make_context()))

    # 4. Owner /optout action
    asyncio.run(bot.opt_out_command(_make_update(OWNER_CHAT_ID), _make_context(args=[str(sup_id)])))

    with sqlite3.connect(db_file) as conn:
        conn.row_factory = sqlite3.Row
        audit_rows = conn.execute(
            "SELECT * FROM messages WHERE kind = 'consent_audit' ORDER BY id ASC"
        ).fetchall()

    assert len(audit_rows) == 4
    events = []
    for row in audit_rows:
        assert row["chat_id"] is None
        assert row["sender_id"] == "****5122"
        payload = json.loads(row["text"])
        assert payload["timestamp_utc"]
        assert payload["masked_telegram_id"] == "****5122"
        assert payload["supplier_id"] == sup_id
        assert str(sup_tg) not in row["text"]
        assert sup_phone not in row["text"]
        events.append(payload["event_type"])

    assert events == [
        "CONSENT_INVITE_SENT",
        "SUPPLIER_OPTIN_ACCEPTED",
        "SUPPLIER_STOP_ACCEPTED",
        "OWNER_OPTOUT",
    ]
    assert str(sup_tg) not in caplog.text
    assert sup_phone not in caplog.text

    # Normal message listings and savings report continue working cleanly
    chat_msgs = message_service.get_messages_by_chat(sup_tg)
    assert all(m["kind"] != "consent_audit" for m in chat_msgs)
    recent = message_service.get_recent_messages(limit=20)
    assert len(recent) >= 4
    masked_audit_msgs = message_service.get_messages_by_sender("****5122", channel="telegram")
    assert len(masked_audit_msgs) == 4
    savings_txt = generate_telegram_savings_report()
    assert "FACTORYMATE SAVINGS & PROTECTION REPORT" in savings_txt


# ============================================================
# RFQ ELIGIBILITY TESTS
# ============================================================


def test_15_rfq_eligibility_requires_optin_and_keeps_legacy_exclusions(tmp_path, monkeypatch):
    """Covers reqs #26-32: opted-in eligible; non-opted-in, STOP, sample, unregistered, unlinked, owner excluded."""

    db_file = _init_temp_db(tmp_path, monkeypatch)

    opted_in_sup = supplier_service.register_supplier(
        "Meera", "Meera Alloys", "+919811111131", telegram_chat_id=555131
    )
    supplier_service.record_supplier_opt_in(555131)

    not_opted_sup = supplier_service.register_supplier(
        "Suresh", "Suresh Steels", "+919811111132", telegram_chat_id=555132
    )

    stopped_sup = supplier_service.register_supplier(
        "Karan", "Karan Metals", "+919811111133", telegram_chat_id=555133
    )
    supplier_service.record_supplier_opt_in(555133)
    supplier_service.record_supplier_opt_out(555133)

    sample_sup = supplier_service.register_supplier(
        "SAMPLE Supplier", "SAMPLE Demo", "+919811111134", telegram_chat_id=555134
    )
    supplier_service.record_supplier_opt_in(555134)

    unlinked_sup = supplier_service.register_supplier(
        "Unlinked", "Unlinked Co", "+919811111135"
    )

    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            "INSERT INTO suppliers (supplier_name, company_name, telegram_chat_id, opted_in) VALUES ('OwnerClone', 'Owner Co', ?, 1)",
            (OWNER_CHAT_ID,),
        )
        owner_colliding_sup = cur.lastrowid
        conn.commit()

    summary = rfq_service.get_eligible_rfq_recipients(OWNER_CHAT_ID)
    assert [item["supplier_id"] for item in summary["eligible"]] == [opted_in_sup]

    excluded_by_id = {item["supplier_id"]: item["reason"] for item in summary["excluded"]}
    assert "not opted in" in excluded_by_id[not_opted_sup].lower()
    assert "not opted in" in excluded_by_id[stopped_sup].lower()
    assert "sample" in excluded_by_id[sample_sup].lower()
    assert "no valid telegram" in excluded_by_id[unlinked_sup].lower()
    assert "owner" in excluded_by_id[owner_colliding_sup].lower()

    # Unregistered account quotation linkage still refused
    rfq = rfq_service.create_rfq_draft(
        OWNER_CHAT_ID, "Mild Steel Sheet", "100 kg", "2mm", "2026-12-30"
    )
    sent_calls = []

    async def fake_send(chat_id, text):
        sent_calls.append(chat_id)

    send_res = asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_CHAT_ID, fake_send))
    assert send_res["status"] == "SENT"
    assert sent_calls == [555131]
    assert quotation_service.resolve_rfq_for_quotation(supplier_id=None, material="Mild Steel Sheet") is None
