"""Strictly read-only SQLite data access helpers for FactoryMate savings reporting.

Opens the target SQLite database exclusively via URI ``mode=ro`` and executes
``PRAGMA query_only = ON``. Never creates, initializes, migrates, or mutates
database files. Omits sensitive supplier contact details (phone numbers and
Telegram chat IDs) from fetched rows.
"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

import database


@contextmanager
def open_readonly_connection(db_path=None):
    """Yield a strictly read-only SQLite connection without creating or mutating files."""

    target = Path(db_path if db_path is not None else database.DB_PATH).resolve()
    if not target.exists():
        raise FileNotFoundError(f"Database file not found: {target}")

    uri = f"file:{target.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        yield connection
    finally:
        connection.close()


def fetch_purchase_decision_records(db_path=None):
    """Fetch all purchase_decisions joined with quotations, suppliers, and RFQs (read-only).

    Maps actual existing schema columns:
    - purchase_decisions: id, quotation_id, rfq_id, decision_status, owner_telegram_id,
      decision_notes, created_at, decided_at
    - quotations: id, supplier_id, supplier, material, quantity_kg, price_per_kg,
      gst, gst_rate, transport, transport_status, status, original_message, rfq_id, created
    - suppliers: id, supplier_name, company_name (contact fields intentionally excluded)
    - rfqs: specifications (from quotation.rfq_id or decision.rfq_id)
    """

    with open_readonly_connection(db_path=db_path) as connection:
        existing_tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        required_tables = {"purchase_decisions", "quotations", "suppliers"}
        missing = sorted(required_tables - existing_tables)
        if missing:
            raise ValueError(
                "Database is missing required tables for savings inspection: "
                + ", ".join(missing)
            )

        has_rfqs = "rfqs" in existing_tables
        if has_rfqs:
            query = """
                SELECT
                    pd.id AS decision_id,
                    pd.quotation_id AS decision_quotation_id,
                    pd.rfq_id AS decision_rfq_id,
                    pd.decision_status,
                    pd.owner_telegram_id,
                    pd.decision_notes,
                    pd.created_at AS decision_created_at,
                    pd.decided_at AS decision_decided_at,
                    q.id AS quotation_pk,
                    q.supplier_id AS quotation_supplier_id,
                    q.supplier AS quotation_supplier_label,
                    q.material AS quotation_material,
                    q.quantity_kg AS quotation_quantity_kg,
                    q.price_per_kg AS quotation_price_per_kg,
                    q.gst AS quotation_gst,
                    q.gst_rate AS quotation_gst_rate,
                    q.transport AS quotation_transport,
                    q.transport_status AS quotation_transport_status,
                    q.status AS quotation_status,
                    q.original_message AS quotation_original_message,
                    q.rfq_id AS quotation_rfq_id,
                    q.created AS quotation_created_at,
                    s.id AS registered_supplier_pk,
                    s.supplier_name AS supplier_name,
                    s.company_name AS supplier_company_name,
                    rq.specifications AS quote_rfq_specifications,
                    rpd.specifications AS decision_rfq_specifications
                FROM purchase_decisions pd
                LEFT JOIN quotations q
                    ON pd.quotation_id = q.id
                LEFT JOIN suppliers s
                    ON q.supplier_id = s.id
                LEFT JOIN rfqs rq
                    ON q.rfq_id = rq.id
                LEFT JOIN rfqs rpd
                    ON pd.rfq_id = rpd.id
                ORDER BY pd.id ASC
            """
        else:
            query = """
                SELECT
                    pd.id AS decision_id,
                    pd.quotation_id AS decision_quotation_id,
                    pd.rfq_id AS decision_rfq_id,
                    pd.decision_status,
                    pd.owner_telegram_id,
                    pd.decision_notes,
                    pd.created_at AS decision_created_at,
                    pd.decided_at AS decision_decided_at,
                    q.id AS quotation_pk,
                    q.supplier_id AS quotation_supplier_id,
                    q.supplier AS quotation_supplier_label,
                    q.material AS quotation_material,
                    q.quantity_kg AS quotation_quantity_kg,
                    q.price_per_kg AS quotation_price_per_kg,
                    q.gst AS quotation_gst,
                    q.gst_rate AS quotation_gst_rate,
                    q.transport AS quotation_transport,
                    q.transport_status AS quotation_transport_status,
                    q.status AS quotation_status,
                    q.original_message AS quotation_original_message,
                    q.rfq_id AS quotation_rfq_id,
                    q.created AS quotation_created_at,
                    s.id AS registered_supplier_pk,
                    s.supplier_name AS supplier_name,
                    s.company_name AS supplier_company_name,
                    NULL AS quote_rfq_specifications,
                    NULL AS decision_rfq_specifications
                FROM purchase_decisions pd
                LEFT JOIN quotations q
                    ON pd.quotation_id = q.id
                LEFT JOIN suppliers s
                    ON q.supplier_id = s.id
                ORDER BY pd.id ASC
            """

        rows = connection.execute(query).fetchall()
        return [dict(row) for row in rows]
