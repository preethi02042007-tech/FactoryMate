
import sqlite3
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
    """Create the core FactoryMate database tables if missing."""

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
                telegram_chat_id INTEGER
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

        connection.commit()


if __name__ == "__main__":

    initialize_database()

    print("FACTORYMATE DATABASE INITIALIZED")
    print("Database file:", DB_PATH)
