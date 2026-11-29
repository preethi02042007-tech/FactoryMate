
import sqlite3
import json
from pathlib import Path


# FACTORYMATE SHARED DATABASE

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "assistant.db"


def get_connection():
    """Create a connection to the FactoryMate database."""

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    """Create tables and safely migrate existing quotations."""

    with get_connection() as connection:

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
                transport_status TEXT
            )
        """)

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

        # SAFE MIGRATION FOR EXISTING DATABASES

        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(quotations)"
            ).fetchall()
        }

        if "status" not in columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN status TEXT NOT NULL DEFAULT 'INCOMPLETE'
            """)

        if "missing_fields" not in columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN missing_fields TEXT
            """)

        if "transport_status" not in columns:
            connection.execute("""
                ALTER TABLE quotations
                ADD COLUMN transport_status TEXT
            """)

        # CLASSIFY EXISTING QUOTATIONS USING ACTUAL DATA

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
        """).fetchall()

        for row in rows:

            missing = []

            if not row["material"]:
                missing.append("material")

            if row["quantity_kg"] is None or row["quantity_kg"] <= 0:
                missing.append("quantity")

            if row["price_per_kg"] is None or row["price_per_kg"] < 0:
                missing.append("price per kg")

            gst = (row["gst"] or "").strip().lower()

            if gst not in ("included", "extra"):
                missing.append("GST status")

            elif gst == "extra" and row["gst_rate"] is None:
                missing.append("GST percentage")

            if row["transport"] is None:
                missing.append("transport charges")

            status = "INCOMPLETE" if missing else "COMPLETE"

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


if __name__ == "__main__":

    initialize_database()

    print("FACTORYMATE DATABASE INITIALIZED")
    print("Database file:", DB_PATH)
