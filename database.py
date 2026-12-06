
import sqlite3
import json
from pathlib import Path


# FACTORYMATE SHARED DATABASE

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "assistant.db"


def get_connection():
    """Create a connection to the FactoryMate database."""
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    """Create tables and safely migrate existing data."""

    with get_connection() as connection:

        # SUPPLIERS TABLE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS suppliers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_name TEXT NOT NULL,
                company_name TEXT,
                phone_number TEXT,
                telegram_chat_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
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
                sender_id TEXT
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

        # MESSAGE TABLE MIGRATIONS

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

        # UNIQUE PROVIDER MESSAGE IDENTIFICATION

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_messages_channel_provider_id
            ON messages(channel, provider_message_id)
            WHERE provider_message_id IS NOT NULL
        """)

        # WHATSAPP CONVERSATION STATE

        connection.execute("""
            CREATE TABLE IF NOT EXISTS whatsapp_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'IDLE',
                data TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # QUOTATION TABLE MIGRATIONS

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

        # WHATSAPP QUOTATION OWNERSHIP MIGRATIONS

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

        # INDEX FOR CHANNEL AND SENDER LOOKUPS

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_quotations_channel_sender
            ON quotations(source_channel, sender_id)
        """)

        # CLASSIFY ONLY LEGACY QUOTATIONS
        # Existing quotation statuses are preserved.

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

        connection.commit()


# ==========================================
# WHATSAPP CONVERSATION HELPERS
# ==========================================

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


# ==========================================
# DATABASE INITIALIZATION
# ==========================================

if __name__ == "__main__":

    initialize_database()

    print("FACTORYMATE DATABASE INITIALIZED")
    print("Database file:", DB_PATH)
