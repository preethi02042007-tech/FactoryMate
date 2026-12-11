
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


# ============================================================
# FACTORYMATE SHARED DATABASE
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "assistant.db"


def get_connection():
    """Create a connection to the FactoryMate database."""
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


QUOTING_TABLES = (
    "owner_quote_settings",
    "customer_quotes",
    "quote_margin_overrides",
)

ENQUIRY_TABLES = (
    "buyer_enquiries",
)

ADDITIVE_SCHEMA_TABLES = QUOTING_TABLES + ENQUIRY_TABLES

SUPPLIER_OPTIN_COLUMNS = (
    "opted_in",
    "opt_in_confirmed_at",
    "preferred_language",
)

RFQ_DELIVERY_COLUMNS = (
    "attempt_type",
    "parent_delivery_id",
)

QUOTATION_MEDIA_COLUMNS = (
    "media_file_unique_id",
    "extraction_metadata",
    "confirmed_at",
)


def backup_database_file(db_path=None, label="before_migration"):
    """Create and verify a SQLite backup copy before applying schema migrations."""

    target = Path(db_path or DB_PATH)
    if not target.exists() or target.stat().st_size == 0:
        return None

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_path = target.with_name(f"{target.stem}_{label}_{timestamp}{target.suffix}")

    src_conn = sqlite3.connect(target, timeout=30)
    dst_conn = sqlite3.connect(backup_path, timeout=30)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    if not backup_path.exists() or backup_path.stat().st_size == 0:
        raise RuntimeError(
            f"Database backup verification failed for {backup_path}."
        )

    verify_conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True, timeout=30)
    try:
        check_row = verify_conn.execute("PRAGMA quick_check").fetchone()
        if not check_row or check_row[0] != "ok":
            raise RuntimeError(
                f"Database backup integrity check failed for {backup_path}."
            )
    finally:
        verify_conn.close()

    return backup_path


def _backup_if_migration_needed(db_path=None):
    """Back up an existing DB if any expected additive table is missing."""

    target = Path(db_path or DB_PATH)
    if not target.exists() or target.stat().st_size == 0:
        return None

    probe_conn = sqlite3.connect(target, timeout=30)
    try:
        existing_tables = {
            row[0]
            for row in probe_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    finally:
        probe_conn.close()

    if not existing_tables:
        return None

    probe_conn = sqlite3.connect(target, timeout=30)
    try:
        supplier_columns = (
            {
                row[1]
                for row in probe_conn.execute("PRAGMA table_info(suppliers)").fetchall()
            }
            if "suppliers" in existing_tables
            else set()
        )
        rfq_delivery_columns = (
            {
                row[1]
                for row in probe_conn.execute("PRAGMA table_info(rfq_deliveries)").fetchall()
            }
            if "rfq_deliveries" in existing_tables
            else set()
        )
        quotation_columns = (
            {
                row[1]
                for row in probe_conn.execute("PRAGMA table_info(quotations)").fetchall()
            }
            if "quotations" in existing_tables
            else set()
        )
    finally:
        probe_conn.close()

    missing_tables = [table for table in ADDITIVE_SCHEMA_TABLES if table not in existing_tables]
    missing_supplier_cols = (
        [col for col in SUPPLIER_OPTIN_COLUMNS if col not in supplier_columns]
        if "suppliers" in existing_tables
        else []
    )
    missing_rfq_delivery_cols = (
        [col for col in RFQ_DELIVERY_COLUMNS if col not in rfq_delivery_columns]
        if "rfq_deliveries" in existing_tables
        else []
    )
    missing_quotation_cols = (
        [col for col in QUOTATION_MEDIA_COLUMNS if col not in quotation_columns]
        if "quotations" in existing_tables
        else []
    )

    if (
        not missing_tables
        and not missing_supplier_cols
        and not missing_rfq_delivery_cols
        and not missing_quotation_cols
    ):
        return None

    if any(table not in existing_tables for table in QUOTING_TABLES):
        label = "before_quoting_migration"
    elif any(table not in existing_tables for table in ENQUIRY_TABLES):
        label = "before_enquiry_migration"
    elif missing_supplier_cols:
        label = "before_supplier_optin_migration"
    elif missing_rfq_delivery_cols:
        label = "before_rfq_deliveries_migration"
    else:
        label = "before_quotation_media_migration"
    backup_path = backup_database_file(target, label=label)
    if backup_path is None or not Path(backup_path).exists():
        raise RuntimeError(
            "Required pre-migration database backup could not be verified."
        )
    return backup_path


_backup_if_quoting_migration_needed = _backup_if_migration_needed


# ============================================================
# DATABASE INITIALIZATION AND MIGRATIONS
# ============================================================

def initialize_database():
    """Create tables and safely migrate existing data."""

    _backup_if_migration_needed(DB_PATH)

    with get_connection() as connection:

        # SUPPLIERS TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS suppliers (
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
            )
        """)

        # ----------------------------------------------------
        # SUPPLIER CONSENT & LANGUAGE MIGRATIONS (ADDITIVE)
        # ----------------------------------------------------

        supplier_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(suppliers)"
            ).fetchall()
        }

        if "opted_in" not in supplier_columns:
            connection.execute("""
                ALTER TABLE suppliers
                ADD COLUMN opted_in INTEGER NOT NULL DEFAULT 0
            """)

        if "opt_in_confirmed_at" not in supplier_columns:
            connection.execute("""
                ALTER TABLE suppliers
                ADD COLUMN opt_in_confirmed_at TEXT
            """)

        if "preferred_language" not in supplier_columns:
            connection.execute("""
                ALTER TABLE suppliers
                ADD COLUMN preferred_language TEXT NOT NULL DEFAULT 'en'
                    CHECK (preferred_language IN ('en', 'hi'))
            """)

        # QUOTATIONS TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS quotations (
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
                rfq_id INTEGER,
                media_file_unique_id TEXT,
                extraction_metadata TEXT,
                confirmed_at TEXT
            )
        """)

        # MESSAGES TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                direction TEXT,
                kind TEXT,
                text TEXT,
                file_path TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # SUPPLIER PERFORMANCE TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS supplier_performance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_id INTEGER NOT NULL,
                delivery_status TEXT NOT NULL,
                quality_issue INTEGER NOT NULL,
                notes TEXT,
                recorded_at TEXT NOT NULL
                    DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # RFQS TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS rfqs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_telegram_id INTEGER NOT NULL,
                material TEXT NOT NULL,
                quantity TEXT NOT NULL,
                specifications TEXT,
                required_by_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'DRAFT',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TEXT
            )
        """)

        # RFQ DELIVERIES TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS rfq_deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rfq_id INTEGER NOT NULL,
                supplier_id INTEGER NOT NULL,
                supplier_name TEXT NOT NULL,
                telegram_chat_id INTEGER NOT NULL,
                delivery_status TEXT NOT NULL,
                error_message TEXT,
                attempt_type TEXT NOT NULL DEFAULT 'INITIAL',
                parent_delivery_id INTEGER,
                sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        rfq_delivery_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(rfq_deliveries)"
            ).fetchall()
        }

        if "attempt_type" not in rfq_delivery_columns:
            connection.execute("""
                ALTER TABLE rfq_deliveries
                ADD COLUMN attempt_type TEXT NOT NULL DEFAULT 'INITIAL'
            """)

        if "parent_delivery_id" not in rfq_delivery_columns:
            connection.execute("""
                ALTER TABLE rfq_deliveries
                ADD COLUMN parent_delivery_id INTEGER
            """)

        # PURCHASE APPROVAL DECISIONS TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS purchase_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quotation_id INTEGER,
                rfq_id INTEGER,
                proposed_by_chat_id INTEGER,
                decision_status TEXT NOT NULL DEFAULT 'PENDING',
                owner_telegram_id INTEGER,
                decision_notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                decided_at TEXT
            )
        """)

        # ----------------------------------------------------
        # MESSAGE TABLE MIGRATIONS
        # ----------------------------------------------------

        message_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(messages)"
            ).fetchall()
        }

        if "channel" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN channel TEXT NOT NULL DEFAULT 'telegram'
            """)

        if "sender_id" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN sender_id TEXT
            """)

        if "provider_message_id" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN provider_message_id TEXT
            """)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_messages_channel_provider_id
            ON messages(channel, provider_message_id)
            WHERE provider_message_id IS NOT NULL
        """)

        # ----------------------------------------------------
        # WHATSAPP MESSAGE PROCESSING / RETRY MIGRATIONS
        # ----------------------------------------------------

        message_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(messages)"
            ).fetchall()
        }

        if "processing_status" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN processing_status TEXT NOT NULL
                DEFAULT 'PROCESSED'
            """)

        if "processing_attempts" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN processing_attempts INTEGER NOT NULL
                DEFAULT 0
            """)

        if "processing_started_at" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN processing_started_at TEXT
            """)

        if "processed_at" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN processed_at TEXT
            """)

        if "last_error" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN last_error TEXT
            """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_messages_processing_status
            ON messages(channel, processing_status)
        """)

        # ----------------------------------------------------
        # WHATSAPP CONVERSATION STATE
        # ----------------------------------------------------

        connection.execute("""
            CREATE TABLE IF NOT EXISTS whatsapp_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'IDLE',
                data TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ----------------------------------------------------
        # WHATSAPP PROCESSED EVENT LEDGER
        # ----------------------------------------------------
        #
        # Stores completed business operations for incoming
        # WhatsApp messages.
        #
        # A provider message ID can only be recorded once.
        # The saved response allows a retry to reuse the
        # original result instead of repeating the operation.
        #
        # ----------------------------------------------------

        connection.execute("""
            CREATE TABLE IF NOT EXISTS whatsapp_processed_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_message_id TEXT NOT NULL UNIQUE,
                sender_id TEXT NOT NULL,
                action TEXT NOT NULL,
                quotation_id INTEGER,
                response_text TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_whatsapp_events_sender
            ON whatsapp_processed_events(sender_id)
        """)

        # ----------------------------------------------------
        # QUOTATION TABLE MIGRATIONS
        # ----------------------------------------------------

        quotation_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(quotations)"
            ).fetchall()
        }

        if "status" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN status TEXT NOT NULL DEFAULT 'INCOMPLETE'
            """)

        if "missing_fields" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN missing_fields TEXT
            """)

        if "transport_status" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN transport_status TEXT
            """)

        # ----------------------------------------------------
        # WHATSAPP QUOTATION OWNERSHIP MIGRATIONS
        # ----------------------------------------------------

        if "source_channel" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN source_channel TEXT NOT NULL DEFAULT 'telegram'
            """)

        if "sender_id" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN sender_id TEXT
            """)

        # ----------------------------------------------------
        # QUOTATION SOURCE MESSAGE DEDUPLICATION
        # ----------------------------------------------------

        quotation_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(quotations)"
            ).fetchall()
        }

        if "source_message_id" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN source_message_id TEXT
            """)

        if "rfq_id" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN rfq_id INTEGER
            """)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_quotations_channel_source_message
            ON quotations(source_channel, source_message_id)
            WHERE source_message_id IS NOT NULL
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_quotations_channel_sender
            ON quotations(source_channel, sender_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_quotations_rfq_id
            ON quotations(rfq_id)
        """)

        # ----------------------------------------------------
        # QUOTATION MEDIA EXTRACTION & DEDUPLICATION MIGRATIONS
        # ----------------------------------------------------

        quotation_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(quotations)"
            ).fetchall()
        }

        if "media_file_unique_id" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN media_file_unique_id TEXT
            """)

        if "extraction_metadata" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN extraction_metadata TEXT
            """)

        if "confirmed_at" not in quotation_columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN confirmed_at TEXT
            """)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_quotations_supplier_media_unique
            ON quotations(supplier_id, media_file_unique_id)
            WHERE supplier_id IS NOT NULL AND media_file_unique_id IS NOT NULL
        """)

        # ----------------------------------------------------
        # CLASSIFY ONLY LEGACY QUOTATIONS
        # Existing quotation statuses are preserved.
        # ----------------------------------------------------

        rows = connection.execute("""
            SELECT
                id,
                material,
                quantity_kg,
                price_per_kg,
                gst,
                gst_rate,
                transport
            FROM quotations
            WHERE missing_fields IS NULL
        """).fetchall()

        for row in rows:

            missing = []

            if not row["material"]:
                missing.append("material")

            if (
                row["quantity_kg"] is None
                or row["quantity_kg"] <= 0
            ):
                missing.append("quantity")

            if (
                row["price_per_kg"] is None
                or row["price_per_kg"] < 0
            ):
                missing.append("price per kg")

            gst = (row["gst"] or "").strip().lower()

            if gst not in ("included", "extra"):
                missing.append("GST status")

            elif gst == "extra" and row["gst_rate"] is None:
                missing.append("GST percentage")

            if row["transport"] is None:
                missing.append("transport charges")

            status = (
                "INCOMPLETE" if missing else "COMPLETE"
            )

            connection.execute("""
                UPDATE quotations
                SET status = ?, missing_fields = ?
                WHERE id = ?
            """, (
                status,
                json.dumps(missing),
                row["id"]
            ))

        # ----------------------------------------------------
        # CUSTOMER QUOTING, SETTINGS & OVERRIDE AUDIT TABLES
        # ----------------------------------------------------

        connection.execute("""
            CREATE TABLE IF NOT EXISTS owner_quote_settings (
                owner_telegram_id INTEGER PRIMARY KEY,
                hourly_rate TEXT NOT NULL DEFAULT '250.00',
                power_cost_per_hour TEXT NOT NULL DEFAULT '60.00',
                default_waste_pct TEXT NOT NULL DEFAULT '5.00',
                default_rework_pct TEXT NOT NULL DEFAULT '2.00',
                target_margin_pct TEXT NOT NULL DEFAULT '25.00',
                min_margin_pct TEXT NOT NULL DEFAULT '15.00',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS customer_quotes (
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
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS quote_margin_overrides (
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
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_customer_quotes_owner
            ON customer_quotes(owner_telegram_id, status)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_quote_margin_overrides_quote
            ON quote_margin_overrides(quote_id)
        """)

        # ----------------------------------------------------
        # BUYER ENQUIRIES DRAFT / APPROVAL TABLE (ADDITIVE)
        # ----------------------------------------------------

        connection.execute("""
            CREATE TABLE IF NOT EXISTS buyer_enquiries (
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
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_buyer_enquiries_owner_status
            ON buyer_enquiries(owner_telegram_id, status)
        """)

        connection.commit()


# ============================================================
# WHATSAPP CONVERSATION HELPERS
# ============================================================

def get_whatsapp_conversation(sender_id):
    """Retrieve the saved conversation for a WhatsApp sender."""

    if not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    with get_connection() as connection:

        row = connection.execute("""
            SELECT sender_id, state, data, updated_at
            FROM whatsapp_conversations
            WHERE sender_id = ?
        """, (str(sender_id),)).fetchone()

    if row is None:
        return None

    conversation = dict(row)

    try:
        conversation["data"] = (
            json.loads(conversation["data"])
            if conversation["data"]
            else {}
        )
    except (TypeError, json.JSONDecodeError):
        raise ValueError(
            "Stored WhatsApp conversation data is invalid."
        )

    return conversation


def save_whatsapp_conversation(sender_id, state, data=None):
    """Create or update a WhatsApp sender's conversation."""

    if not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    if not state or not isinstance(state, str):
        raise ValueError("A valid conversation state is required.")

    if data is not None and not isinstance(data, dict):
        raise ValueError("Conversation data must be a dictionary.")

    serialized_data = (
        json.dumps(data, ensure_ascii=False)
        if data is not None
        else None
    )

    with get_connection() as connection:

        connection.execute("""
            INSERT INTO whatsapp_conversations (
                sender_id,
                state,
                data,
                updated_at
            )
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)

            ON CONFLICT(sender_id)
            DO UPDATE SET
                state = excluded.state,
                data = excluded.data,
                updated_at = CURRENT_TIMESTAMP
        """, (
            str(sender_id),
            state,
            serialized_data
        ))

    return get_whatsapp_conversation(sender_id)


def reset_whatsapp_conversation(sender_id):
    """Reset a WhatsApp sender's conversation to IDLE."""

    return save_whatsapp_conversation(
        sender_id=sender_id,
        state="IDLE",
        data={}
    )


# ============================================================
# WHATSAPP PROCESSED EVENT HELPERS
# ============================================================

def get_whatsapp_processed_event(provider_message_id):
    """Retrieve a previously completed WhatsApp business event."""

    if not provider_message_id:
        return None

    with get_connection() as connection:

        row = connection.execute("""
            SELECT *
            FROM whatsapp_processed_events
            WHERE provider_message_id = ?
            LIMIT 1
        """, (str(provider_message_id),)).fetchone()

    return dict(row) if row else None


def save_whatsapp_processed_event(
    provider_message_id,
    sender_id,
    action,
    response_text,
    quotation_id=None
):
    """Record a completed WhatsApp business operation exactly once.

    Returns the saved event.
    Raises PermissionError if the same provider message ID
    is associated with a different sender.
    """

    if not provider_message_id:
        raise ValueError("Provider message ID is required.")

    if not sender_id:
        raise ValueError("WhatsApp sender ID is required.")

    if not action or not isinstance(action, str):
        raise ValueError("A valid event action is required.")

    if not isinstance(response_text, str):
        raise ValueError("Event response must be text.")

    with get_connection() as connection:

        connection.execute("""
            INSERT OR IGNORE INTO whatsapp_processed_events (
                provider_message_id,
                sender_id,
                action,
                quotation_id,
                response_text
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            str(provider_message_id),
            str(sender_id),
            action,
            quotation_id,
            response_text
        ))

        row = connection.execute("""
            SELECT *
            FROM whatsapp_processed_events
            WHERE provider_message_id = ?
            LIMIT 1
        """, (str(provider_message_id),)).fetchone()

        if row is None:
            raise RuntimeError(
                "Could not retrieve the saved WhatsApp event."
            )

        event = dict(row)

        if event["sender_id"] != str(sender_id):
            raise PermissionError(
                "WhatsApp event belongs to a different sender."
            )

        return event


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

if __name__ == "__main__":

    initialize_database()

    print("FACTORYMATE DATABASE INITIALIZED")
    print("Database file:", DB_PATH)
