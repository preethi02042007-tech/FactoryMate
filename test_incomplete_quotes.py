
from pathlib import Path
import tempfile

import database
import quotation_service
import cost_service


def main():
    # Keep test database in a separate temporary folder.
    temp_dir = Path(tempfile.mkdtemp(prefix="factorymate_test_"))
    database.DB_PATH = temp_dir / "factorymate_test.db"

    database.initialize_database()

    connection = database.get_connection()

    try:
        connection.execute(
            """
            INSERT INTO suppliers (supplier_name, company_name)
            VALUES (?, ?)
            """,
            ("TEST Supplier", "TEST Company 1")
        )

        connection.execute(
            """
            INSERT INTO suppliers (supplier_name, company_name)
            VALUES (?, ?)
            """,
            ("TEST Supplier 2", "TEST Company 2")
        )

        connection.commit()

        supplier_rows = connection.execute(
            "SELECT id FROM suppliers ORDER BY id"
        ).fetchall()

        supplier1_id = supplier_rows[0]["id"]
        supplier2_id = supplier_rows[1]["id"]

    finally:
        connection.close()

    print("\n========== TEST 1: INCOMPLETE QUOTATION ==========")

    quotation_id = quotation_service.save_quotation(
        supplier="TEST Supplier",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=65,
        gst="Unknown",
        gst_rate=18,
        transport=None,
        transport_status="EXTRA_AMOUNT_PENDING",
        supplier_id=supplier1_id,
        original_message="TEST DATA ONLY"
    )

    quotation = quotation_service.get_quotation_by_id(quotation_id)

    print("Status:", quotation["status"])
    print("Missing fields:", quotation["missing_fields"])
    print("Transport status:", quotation["transport_status"])

    print("\n========== TEST 2: COMPLETE QUOTATION ==========")

    complete_id = quotation_service.save_quotation(
        supplier="TEST Supplier 2",
        material="Mild Steel Sheet",
        quantity_kg=100,
        price_per_kg=62,
        gst="Extra",
        gst_rate=18,
        transport=900,
        supplier_id=supplier2_id,
        original_message="TEST DATA ONLY"
    )

    complete = quotation_service.get_quotation_by_id(complete_id)

    print("Status:", complete["status"])

    print("\n========== TEST 3: COST COMPARISON ==========")

    results = cost_service.get_supplier_cost_comparison(
        "Mild Steel Sheet"
    )

    for item in results:
        print(item)

    print("\n========== TEST 4: ASSERTIONS ==========")

    assert quotation["status"] == "INCOMPLETE"
    print("PASS: Incomplete quotation was saved.")

    assert complete["status"] == "COMPLETE"
    print("PASS: Complete quotation was saved.")

    assert len(results) == 1
    print("PASS: Incomplete quotation was excluded from ranking.")

    assert results[0]["supplier"] == "TEST Supplier 2"
    print("PASS: Complete quotation was included in ranking.")

    assert results[0]["estimated_total"] == 8216.0
    print("PASS: Estimated total is correct (Rs. 8216).")

    print("\nALL TESTS PASSED.")
    print("Real assistant.db was not changed.")
    print("Test database:", database.DB_PATH)


if __name__ == "__main__":
    main()

