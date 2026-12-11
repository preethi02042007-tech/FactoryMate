"""Isolated B4 Commit 1 tests for backup-first media migrations and quotation service.

All tests operate exclusively on temporary SQLite databases under ``tmp_path``.
Production ``assistant.db`` is never opened, read, hashed, or modified.
"""

import asyncio
import json
import sqlite3

import pytest

import database
import quotation_service
import rfq_service
import supplier_service


OWNER_ID = 999301


def _init_temp_db(tmp_path, monkeypatch, name="b4_commit1_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_ID))
    database.initialize_database()
    return db_file


def _build_pre_b4_schema_db(db_file):
    """Create an isolated DB with all pre-B4 tables/columns except rfq_deliveries & quotations B4 columns."""

    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supplier_name TEXT NOT NULL,
            company_name TEXT,
            phone_number TEXT,
            telegram_chat_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            opted_in INTEGER NOT NULL DEFAULT 0,
            opt_in_confirmed_at TEXT,
            preferred_language TEXT NOT NULL DEFAULT 'en'
                CHECK (preferred_language IN ('en', 'hi'))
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
        CREATE TABLE supplier_performance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supplier_id INTEGER NOT NULL,
            delivery_status TEXT NOT NULL,
            quality_issue INTEGER NOT NULL,
            notes TEXT,
            recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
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
        CREATE TABLE purchase_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quotation_id INTEGER,
            rfq_id INTEGER,
            proposed_by_chat_id INTEGER,
            decision_status TEXT NOT NULL DEFAULT 'PENDING',
            owner_telegram_id INTEGER,
            decision_notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            decided_at TEXT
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
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (quote_id) REFERENCES customer_quotes(id)
        );
        CREATE TABLE buyer_enquiries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_telegram_id INTEGER NOT NULL,
            raw_text TEXT NOT NULL,
            extracted_json TEXT NOT NULL,
            missing_fields_json TEXT NOT NULL,
            questions_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT'
                CHECK (status IN ('DRAFT', 'APPROVED', 'CANCELLED')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            decided_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def test_01_backup_first_migration_preserves_quotations_and_rfq_deliveries_and_is_idempotent(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy_pre_b4.db"
    _build_pre_b4_schema_db(db_file)

    conn = sqlite3.connect(db_file)
    conn.execute(
        "INSERT INTO suppliers (id, supplier_name, company_name, phone_number, telegram_chat_id, opted_in) "
        "VALUES (1, 'Ravi', 'Ravi Metals', '+919800000001', 610001, 1)"
    )
    conn.execute(
        "INSERT INTO rfqs (id, owner_telegram_id, material, quantity, specifications, required_by_date, status) "
        "VALUES (1, 999301, 'Mild Steel Sheet', '100 kg', '2mm', '2026-12-30', 'AMBIGUOUS')"
    )
    conn.execute(
        "INSERT INTO rfq_deliveries (id, rfq_id, supplier_id, supplier_name, telegram_chat_id, delivery_status, error_message) "
        "VALUES (10, 1, 1, 'Ravi Metals', 610001, 'AMBIGUOUS', 'Timed out')"
    )
    conn.execute(
        "INSERT INTO rfq_deliveries (id, rfq_id, supplier_id, supplier_name, telegram_chat_id, delivery_status, error_message) "
        "VALUES (11, 1, 1, 'Ravi Metals', 610001, 'FAILED', 'Network error')"
    )
    conn.execute(
        "INSERT INTO quotations (id, chat_id, supplier, material, quantity_kg, price_per_kg, gst, gst_rate, transport, original_message, supplier_id, telegram_chat_id, status, missing_fields, transport_status, source_channel, rfq_id) "
        "VALUES (20, 610001, 'Ravi Metals', 'Mild Steel Sheet', 100.0, 65.0, 'Extra', 18.0, 500.0, 'MS Sheet 100kg Rs 65', 1, 610001, 'COMPLETE', '[]', 'KNOWN', 'telegram', 1)"
    )
    conn.execute(
        "INSERT INTO quotations (id, chat_id, supplier, material, quantity_kg, price_per_kg, gst, gst_rate, transport, original_message, supplier_id, telegram_chat_id, status, missing_fields, transport_status, source_channel, rfq_id) "
        "VALUES (21, 610001, 'Ravi Metals', 'Copper Rod', 50.0, 820.0, 'Unknown', NULL, NULL, 'Copper 50kg Rs 820', 1, 610001, 'INCOMPLETE', '[\"GST status\", \"Transport charges\"]', 'UNKNOWN', 'telegram', NULL)"
    )
    conn.commit()

    pre_quote_count = conn.execute("SELECT COUNT(*) FROM quotations").fetchone()[0]
    pre_delivery_count = conn.execute("SELECT COUNT(*) FROM rfq_deliveries").fetchone()[0]
    conn.close()
    assert pre_quote_count == 2
    assert pre_delivery_count == 2

    events = []
    real_backup = database.backup_database_file

    def spy_backup(db_path=None, label="before_migration"):
        # Backup must run BEFORE new columns exist in the DB
        probe = sqlite3.connect(db_path)
        q_cols_before = {r[1] for r in probe.execute("PRAGMA table_info(quotations)").fetchall()}
        d_cols_before = {r[1] for r in probe.execute("PRAGMA table_info(rfq_deliveries)").fetchall()}
        probe.close()
        assert "media_file_unique_id" not in q_cols_before
        assert "attempt_type" not in d_cols_before
        backup_path = real_backup(db_path=db_path, label=label)
        events.append((label, backup_path))
        return backup_path

    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(database, "backup_database_file", spy_backup)

    database.initialize_database()
    assert len(events) == 1
    assert events[0][1] is not None and events[0][1].exists()

    # Second run must be idempotent and should not require another migration backup
    database.initialize_database()
    assert len(events) == 1

    verify = sqlite3.connect(db_file)
    verify.row_factory = sqlite3.Row
    assert verify.execute("SELECT COUNT(*) FROM quotations").fetchone()[0] == 2
    assert verify.execute("SELECT COUNT(*) FROM rfq_deliveries").fetchone()[0] == 2

    q_cols = {r[1] for r in verify.execute("PRAGMA table_info(quotations)").fetchall()}
    d_cols = {r[1] for r in verify.execute("PRAGMA table_info(rfq_deliveries)").fetchall()}
    assert {"media_file_unique_id", "extraction_metadata", "confirmed_at"}.issubset(q_cols)
    assert {"attempt_type", "parent_delivery_id"}.issubset(d_cols)

    q20 = dict(verify.execute("SELECT * FROM quotations WHERE id = 20").fetchone())
    q21 = dict(verify.execute("SELECT * FROM quotations WHERE id = 21").fetchone())
    d10 = dict(verify.execute("SELECT * FROM rfq_deliveries WHERE id = 10").fetchone())
    verify.close()

    assert q20["material"] == "Mild Steel Sheet" and q20["price_per_kg"] == 65.0
    assert q20["source_channel"] == "telegram" and q20["media_file_unique_id"] is None
    assert q21["material"] == "Copper Rod" and q21["status"] == "INCOMPLETE"
    assert d10["delivery_status"] == "AMBIGUOUS" and d10["attempt_type"] == "INITIAL"
    assert d10["parent_delivery_id"] is None


def test_02_failed_backup_aborts_migration_without_altering_schema(tmp_path, monkeypatch):
    db_file = tmp_path / "abort_on_backup_fail.db"
    _build_pre_b4_schema_db(db_file)

    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(
        database,
        "backup_database_file",
        lambda db_path=None, label="before_migration": (_ for _ in ()).throw(
            RuntimeError("Simulated backup write failure")
        ),
    )

    with pytest.raises(RuntimeError, match="Simulated backup write failure"):
        database.initialize_database()

    conn = sqlite3.connect(db_file)
    q_cols = {r[1] for r in conn.execute("PRAGMA table_info(quotations)").fetchall()}
    d_cols = {r[1] for r in conn.execute("PRAGMA table_info(rfq_deliveries)").fetchall()}
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(quotations)").fetchall()}
    conn.close()

    assert "media_file_unique_id" not in q_cols
    assert "extraction_metadata" not in q_cols
    assert "confirmed_at" not in q_cols
    assert "attempt_type" not in d_cols
    assert "parent_delivery_id" not in d_cols
    assert "idx_quotations_supplier_media_unique" not in indexes


def test_03_partial_unique_index_permits_multiple_null_media_ids_and_rejects_same_supplier_duplicate(tmp_path, monkeypatch):
    db_file = _init_temp_db(tmp_path, monkeypatch)

    s1 = supplier_service.register_supplier("Ravi", "Ravi Metals", "+919811110101", telegram_chat_id=610101)
    s2 = supplier_service.register_supplier("Kiran", "Kiran Steels", "+919811110102", telegram_chat_id=610102)

    # Same supplier can have multiple saved text quotations with NULL media_file_unique_id
    q1 = quotation_service.save_quotation(
        supplier="Ravi Metals",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        supplier_id=s1,
        telegram_chat_id=610101,
        media_file_unique_id=None,
    )
    q2 = quotation_service.save_quotation(
        supplier="Ravi Metals",
        material="Mild Steel Sheet",
        quantity_kg=150,
        price_per_kg=64,
        supplier_id=s1,
        telegram_chat_id=610101,
        media_file_unique_id=None,
    )
    assert q1 != q2

    # Non-null media_file_unique_id saved once for s1
    q_media = quotation_service.save_quotation(
        supplier="Ravi Metals",
        material="Mild Steel Sheet",
        quantity_kg=200,
        price_per_kg=63,
        supplier_id=s1,
        telegram_chat_id=610101,
        source_channel="photo",
        media_file_unique_id="FILE_UNIQ_XYZ",
    )
    assert q_media > 0

    # Duplicate non-null media_file_unique_id for the same supplier is rejected by service & DB index
    with pytest.raises(ValueError, match="already been saved for this media file"):
        quotation_service.save_quotation(
            supplier="Ravi Metals",
            material="Mild Steel Sheet",
            quantity_kg=200,
            price_per_kg=62,
            supplier_id=s1,
            telegram_chat_id=610101,
            source_channel="photo",
            media_file_unique_id="FILE_UNIQ_XYZ",
        )

    raw_conn = sqlite3.connect(db_file)
    with pytest.raises(sqlite3.IntegrityError):
        raw_conn.execute(
            "INSERT INTO quotations (supplier, material, quantity_kg, price_per_kg, supplier_id, source_channel, media_file_unique_id) "
            "VALUES ('Ravi Metals', 'MS Sheet', 100, 60, ?, 'photo', 'FILE_UNIQ_XYZ')",
            (s1,),
        )
    raw_conn.close()

    # Different supplier has distinct (supplier_id, media_file_unique_id) pair and is allowed
    q_s2 = quotation_service.save_quotation(
        supplier="Kiran Steels",
        material="Mild Steel Sheet",
        quantity_kg=200,
        price_per_kg=66,
        supplier_id=s2,
        telegram_chat_id=610102,
        source_channel="photo",
        media_file_unique_id="FILE_UNIQ_XYZ",
    )
    assert q_s2 != q_media


def test_04_quotation_service_supports_voice_and_photo_channels_metadata_and_clarification(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    assert quotation_service.TELEGRAM_QUOTATION_CHANNELS == ("telegram", "voice", "photo")

    s_id = supplier_service.register_supplier("Meera", "Meera Alloys", "+919811110201", telegram_chat_id=610201)
    supplier_service.record_supplier_opt_in(610201)
    rfq = rfq_service.create_rfq_draft(OWNER_ID, "Mild Steel Sheet", "100 kg", "2mm", "2026-12-30")
    asyncio.run(rfq_service.send_rfq(rfq["id"], OWNER_ID, lambda _cid, _txt: None))
    resolved_rfq_id = quotation_service.resolve_rfq_for_quotation(s_id, material="Mild Steel Sheet")
    assert resolved_rfq_id == rfq["id"]

    voice_meta = {"method": "gemini", "uncertain_fields": ["gst_status", "transport"]}
    q_voice_id = quotation_service.save_quotation(
        supplier="Meera Alloys",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Unknown",
        transport=None,
        original_message="MS sheet 100 kg at 65 per kg",
        supplier_id=s_id,
        chat_id=610201,
        telegram_chat_id=610201,
        source_channel="voice",
        rfq_id=resolved_rfq_id,
        media_file_unique_id="VOICE_UNIQ_001",
        extraction_metadata=voice_meta,
        confirmed_at="2026-12-11T06:20:00+00:00",
    )
    q_voice = quotation_service.get_quotation_by_id(q_voice_id)
    assert q_voice["source_channel"] == "voice"
    assert q_voice["rfq_id"] == rfq["id"]
    assert q_voice["status"] == "INCOMPLETE"
    assert json.loads(q_voice["extraction_metadata"]) == voice_meta
    assert q_voice["confirmed_at"] == "2026-12-11T06:20:00+00:00"

    # Incremental auto-clarification updates voice quotation while preserving source_channel='voice'
    updated_voice = quotation_service.update_incomplete_quotation_details(
        q_voice_id,
        610201,
        gst="Extra",
        gst_rate=18,
    )
    assert updated_voice["source_channel"] == "voice"
    assert updated_voice["status"] == "INCOMPLETE"  # still missing transport

    completed_voice = quotation_service.complete_quotation(
        q_voice_id,
        610201,
        gst="Extra",
        gst_rate=18,
        transport=450,
    )
    assert completed_voice["source_channel"] == "voice"
    assert completed_voice["status"] == "COMPLETE"

    # Photo channel saved incomplete and completed via /completequote path
    photo_meta = {"method": "photo_gemini", "uncertain_fields": ["transport"]}
    q_photo_id = quotation_service.save_quotation(
        supplier="Meera Alloys",
        material="Brass Rod",
        quantity_kg=50,
        price_per_kg=520,
        gst="Included",
        transport=None,
        original_message="Brass Rod 50kg Rs 520 GST included",
        supplier_id=s_id,
        chat_id=610201,
        telegram_chat_id=610201,
        source_channel="photo",
        media_file_unique_id="PHOTO_UNIQ_001",
        extraction_metadata=photo_meta,
        confirmed_at="2026-12-11T06:21:00+00:00",
    )
    completed_photo = quotation_service.complete_quotation(
        q_photo_id,
        610201,
        gst="Included",
        transport=0,
    )
    assert completed_photo["source_channel"] == "photo"
    assert completed_photo["status"] == "COMPLETE"

    # WhatsApp channel isolation remains preserved
    wa_id = quotation_service.save_quotation(
        supplier="WA Supplier",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=64,
        source_channel="whatsapp",
        sender_id="919876543210",
        source_message_id="wamid.123",
    )
    with pytest.raises(PermissionError):
        quotation_service.complete_quotation(wa_id, 610201, gst="Included", transport=0)
    with pytest.raises(PermissionError):
        quotation_service.update_incomplete_whatsapp_quotation_details(q_voice_id, "919876543210", transport=100)
    with pytest.raises(ValueError, match="Unsupported quotation source channel"):
        quotation_service.save_quotation(
            supplier="Bad",
            material="MS",
            quantity_kg=10,
            price_per_kg=50,
            source_channel="sms",
        )


def test_05_get_quotation_by_media_file_unique_id_lookup_and_unconfirmed_not_reserved(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)

    s_id = supplier_service.register_supplier("Suresh", "Suresh Steels", "+919811110301", telegram_chat_id=610301)

    # Before confirmation/save (simulating rejected/discarded pending submission), ID is NOT reserved
    assert quotation_service.get_quotation_by_media_file_unique_id(s_id, "PHOTO_RETRY_007") is None
    assert quotation_service.get_quotation_by_media_file_unique_id(None, "PHOTO_RETRY_007") is None
    assert quotation_service.get_quotation_by_media_file_unique_id(s_id, None) is None
    assert quotation_service.get_quotation_by_media_file_unique_id(s_id, "   ") is None

    # After supplier confirms and quotation is saved, lookup finds it persistently
    saved_id = quotation_service.save_quotation(
        supplier="Suresh Steels",
        material="Mild Steel Sheet",
        quantity_kg=120,
        price_per_kg=67,
        gst="Included",
        transport=0,
        supplier_id=s_id,
        telegram_chat_id=610301,
        source_channel="photo",
        media_file_unique_id="PHOTO_RETRY_007",
    )
    found = quotation_service.get_quotation_by_media_file_unique_id(s_id, "PHOTO_RETRY_007")
    assert found is not None
    assert found["id"] == saved_id
    assert found["source_channel"] == "photo"


# ============================================================
# B4 COMMIT 2: CROSS-SERVICE COMPATIBILITY TESTS
# ============================================================


def test_06_cost_comparison_parity_and_badges_for_typed_voice_and_photo(tmp_path, monkeypatch):
    import cost_service

    _init_temp_db(tmp_path, monkeypatch)

    s_typed = supplier_service.register_supplier("Typed", "Typed Metals", "+919811110401", telegram_chat_id=610401)
    s_voice = supplier_service.register_supplier("Voice", "Voice Steels", "+919811110402", telegram_chat_id=610402)
    s_photo = supplier_service.register_supplier("Photo", "Photo Alloys", "+919811110403", telegram_chat_id=610403)

    common_msg = "Mild Steel Sheet 2mm, 100 kg, Rs 65/kg, GST Extra 18%, Transport 500, delivery in 4 days"
    quotation_service.save_quotation(
        supplier="Typed Metals",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message=common_msg,
        supplier_id=s_typed,
        telegram_chat_id=610401,
        source_channel="telegram",
    )
    quotation_service.save_quotation(
        supplier="Voice Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message=common_msg,
        supplier_id=s_voice,
        telegram_chat_id=610402,
        source_channel="voice",
        media_file_unique_id="V_COST_001",
        extraction_metadata={"method": "gemini"},
        confirmed_at="2026-12-11T06:30:00+00:00",
    )
    quotation_service.save_quotation(
        supplier="Photo Alloys",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message=common_msg,
        supplier_id=s_photo,
        telegram_chat_id=610403,
        source_channel="photo",
        media_file_unique_id="P_COST_001",
        extraction_metadata={"method": "photo_gemini"},
        confirmed_at="2026-12-11T06:31:00+00:00",
    )

    ranked = cost_service.get_supplier_cost_comparison("Mild Steel Sheet", specifications="2mm")
    assert len(ranked) == 3

    by_channel = {item["source_channel"]: item for item in ranked}
    assert set(by_channel.keys()) == {"telegram", "voice", "photo"}

    for field in ("material_cost", "transport", "gst_amount", "estimated_total", "effective_cost_per_kg"):
        assert by_channel["voice"][field] == by_channel["telegram"][field]
        assert by_channel["photo"][field] == by_channel["telegram"][field]

    assert by_channel["telegram"]["machine_extracted"] is False
    assert by_channel["telegram"]["source_badge"] is None

    assert by_channel["voice"]["machine_extracted"] is True
    assert by_channel["voice"]["source_badge"] == "Voice quotation (AI-extracted, supplier-confirmed)"

    assert by_channel["photo"]["machine_extracted"] is True
    assert by_channel["photo"]["source_badge"] == "Photo quotation (AI-extracted, supplier-confirmed)"


def test_07_approval_summaries_preserve_typed_output_and_show_media_badge(tmp_path, monkeypatch):
    import approval_service

    _init_temp_db(tmp_path, monkeypatch)

    s1 = supplier_service.register_supplier("Typed", "Typed Co", "+919811110411", telegram_chat_id=610411)
    s2 = supplier_service.register_supplier("Voice", "Voice Co", "+919811110412", telegram_chat_id=610412)
    s3 = supplier_service.register_supplier("Photo", "Photo Co", "+919811110413", telegram_chat_id=610413)

    q_typed = quotation_service.save_quotation(
        supplier="Typed Co",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="Mild Steel Sheet 100kg Rs 62 GST Extra 18% Transport 900 delivery in 3 days, 30 days credit",
        supplier_id=s1,
        telegram_chat_id=610411,
        source_channel="telegram",
    )
    q_voice = quotation_service.save_quotation(
        supplier="Voice Co",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="Mild Steel Sheet 100kg Rs 62 GST Extra 18% Transport 900 delivery in 3 days, 30 days credit",
        supplier_id=s2,
        telegram_chat_id=610412,
        source_channel="voice",
        media_file_unique_id="V_APP_001",
    )
    q_photo = quotation_service.save_quotation(
        supplier="Photo Co",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        original_message="Mild Steel Sheet 100kg Rs 62 GST Extra 18% Transport 900 delivery in 3 days, 30 days credit",
        supplier_id=s3,
        telegram_chat_id=610413,
        source_channel="photo",
        media_file_unique_id="P_APP_001",
    )

    d_typed = approval_service.create_purchase_proposal(quotation_id=q_typed, proposed_by_chat_id=OWNER_ID)
    d_voice = approval_service.create_purchase_proposal(quotation_id=q_voice, proposed_by_chat_id=OWNER_ID)
    d_photo = approval_service.create_purchase_proposal(quotation_id=q_photo, proposed_by_chat_id=OWNER_ID)

    assert d_typed["source_channel"] == "telegram"
    assert d_typed["machine_extracted"] is False
    assert d_typed["source_badge"] is None
    assert "Source:" not in approval_service.format_approval_summary(d_typed)

    assert d_voice["source_channel"] == "voice"
    assert d_voice["machine_extracted"] is True
    assert d_voice["source_badge"] == "Voice quotation (AI-extracted, supplier-confirmed)"
    assert "Source: Voice quotation (AI-extracted, supplier-confirmed)" in approval_service.format_approval_summary(d_voice)

    assert d_photo["source_channel"] == "photo"
    assert d_photo["machine_extracted"] is True
    assert d_photo["source_badge"] == "Photo quotation (AI-extracted, supplier-confirmed)"
    assert "Source: Photo quotation (AI-extracted, supplier-confirmed)" in approval_service.format_approval_summary(d_photo)

    assert d_voice["estimated_total"] == d_typed["estimated_total"] == d_photo["estimated_total"]

    # Approval workflow rules remain unchanged
    approved_voice = approval_service.record_owner_decision(d_voice["id"], OWNER_ID, "APPROVED")
    assert approved_voice["decision_status"] == "APPROVED"


def test_08_price_history_and_savings_eligibility_match_equivalent_typed_quotations(tmp_path, monkeypatch):
    from decimal import Decimal
    import price_history
    import savings

    db_file = _init_temp_db(tmp_path, monkeypatch)

    s_voice = supplier_service.register_supplier("Voice", "Voice Steels", "+919811110421", telegram_chat_id=610421)
    s_photo = supplier_service.register_supplier("Photo", "Photo Steels", "+919811110422", telegram_chat_id=610422)

    quotation_service.save_quotation(
        supplier="Voice Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Mild Steel Sheet 2mm 100kg Rs 62 GST Extra 18% Transport 500",
        supplier_id=s_voice,
        telegram_chat_id=610421,
        source_channel="voice",
        media_file_unique_id="V_HIST_001",
    )
    quotation_service.save_quotation(
        supplier="Photo Steels",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=68,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Mild Steel Sheet 2mm 100kg Rs 68 GST Extra 18% Transport 500",
        supplier_id=s_photo,
        telegram_chat_id=610422,
        source_channel="photo",
        media_file_unique_id="P_HIST_001",
    )

    hist = price_history.get_real_supplier_quotations("Mild Steel Sheet 2mm")
    assert len(hist) == 2

    # Confirmed voice & photo quotations qualify identically for quote-spread savings
    report = savings.get_savings_report_data(db_path=db_file, reporting_period_days=30)
    spread = report["quote_spread"]
    assert spread["status"] == "OK"
    assert spread["qualifying_groups_count"] == 1
    grp = spread["groups"][0]
    assert grp["distinct_supplier_count"] == 2
    assert grp["min_landed_rate_per_kg_display"] == Decimal("78.16")
    assert grp["max_landed_rate_per_kg_display"] == Decimal("85.24")
    assert grp["spread_per_kg_display"] == Decimal("7.08")

    # Compare against an isolated typed-only DB with identical figures
    typed_db = _init_temp_db(tmp_path, monkeypatch, name="typed_parity.db")
    st1 = supplier_service.register_supplier("T1", "Typed Steels 1", "+919811110423", telegram_chat_id=610423)
    st2 = supplier_service.register_supplier("T2", "Typed Steels 2", "+919811110424", telegram_chat_id=610424)
    quotation_service.save_quotation(
        supplier="Typed Steels 1",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Mild Steel Sheet 2mm 100kg Rs 62 GST Extra 18% Transport 500",
        supplier_id=st1,
        telegram_chat_id=610423,
        source_channel="telegram",
    )
    quotation_service.save_quotation(
        supplier="Typed Steels 2",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=68,
        gst="Extra",
        gst_rate=18,
        transport=500,
        original_message="Mild Steel Sheet 2mm 100kg Rs 68 GST Extra 18% Transport 500",
        supplier_id=st2,
        telegram_chat_id=610424,
        source_channel="telegram",
    )
    typed_report = savings.get_savings_report_data(db_path=typed_db, reporting_period_days=30)
    typed_grp = typed_report["quote_spread"]["groups"][0]
    assert grp["min_landed_rate_per_kg_display"] == typed_grp["min_landed_rate_per_kg_display"]
    assert grp["max_landed_rate_per_kg_display"] == typed_grp["max_landed_rate_per_kg_display"]
    assert grp["spread_per_kg_display"] == typed_grp["spread_per_kg_display"]


def test_09_readonly_api_exposes_safe_source_badge_and_omits_sensitive_media_fields(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import factorymate_api

    _init_temp_db(tmp_path, monkeypatch)
    monkeypatch.setenv("FACTORYMATE_API_KEY", "test-api-key-b4")

    s_voice = supplier_service.register_supplier("Voice", "Voice Co", "+919811110431", telegram_chat_id=610431)
    q_voice_id = quotation_service.save_quotation(
        supplier="Voice Co",
        material="Mild Steel Sheet 2mm",
        quantity_kg=100,
        price_per_kg=65,
        gst="Included",
        transport=0,
        original_message="Mild Steel Sheet 2mm 100kg Rs 65 GST Included transport 0",
        supplier_id=s_voice,
        telegram_chat_id=610431,
        source_channel="voice",
        media_file_unique_id="SECRET_FILE_UNIQ_999",
        extraction_metadata={"raw_prompt": "secret", "method": "gemini"},
        confirmed_at="2026-12-11T06:35:00+00:00",
    )

    client = TestClient(factorymate_api.app)
    headers = {"X-API-Key": "test-api-key-b4"}

    q_res = client.get(f"/api/v1/quotations/{q_voice_id}", headers=headers)
    assert q_res.status_code == 200
    q_body = q_res.json()
    assert q_body["source_channel"] == "voice"
    assert q_body["machine_extracted"] is True
    assert q_body["source_badge"] == "Voice quotation (AI-extracted, supplier-confirmed)"
    for forbidden in ("extraction_metadata", "media_file_unique_id", "confirmed_at", "telegram_chat_id", "chat_id", "sender_id"):
        assert forbidden not in q_body
    assert "SECRET_FILE_UNIQ_999" not in q_res.text
    assert "610431" not in q_res.text

    cmp_res = client.get("/api/v1/cost-comparison?material=Mild+Steel+Sheet&specifications=2mm", headers=headers)
    assert cmp_res.status_code == 200
    cmp_item = cmp_res.json()["results"][0]
    assert cmp_item["source_channel"] == "voice"
    assert cmp_item["machine_extracted"] is True
    assert cmp_item["source_badge"] == "Voice quotation (AI-extracted, supplier-confirmed)"
    assert "extraction_metadata" not in cmp_item
    assert "media_file_unique_id" not in cmp_item
    assert "confirmed_at" not in cmp_item
    assert "610431" not in cmp_res.text


def test_10_followup_module_processes_voice_and_photo_quotations_unmodified(tmp_path, monkeypatch):
    import followup

    _init_temp_db(tmp_path, monkeypatch)

    s_id = supplier_service.register_supplier("Photo", "Photo Steels", "+919811110441", telegram_chat_id=610441)
    q_photo_id = quotation_service.save_quotation(
        supplier="Photo Steels",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=66,
        gst="Extra",
        gst_rate=None,
        transport=None,
        original_message="MS Sheet 100kg Rs 66/kg, GST extra",
        supplier_id=s_id,
        telegram_chat_id=610441,
        source_channel="photo",
        media_file_unique_id="P_FOLLOW_001",
    )
    q_photo = quotation_service.get_quotation_by_id(q_photo_id)
    missing = followup.identify_missing_details(q_photo)
    assert "GST rate" in missing
    assert "Transport charges" in missing
    assert "Expected delivery date" in missing

    draft = followup.create_followup_message(q_photo, missing)
    assert "Photo Steels" in draft
    assert "Mild Steel Sheet" in draft
