
"""Manual live-database smoke check for FactoryMate backend services.

WARNING: This standalone script does NOT redirect ``database.DB_PATH`` to a
temporary database. Running it opens and calls ``initialize_database()``
directly on the real production ``assistant.db``. Do NOT run this file as an
ordinary isolated test or concurrently with the live Telegram bot.
"""

from database import initialize_database
from supplier_service import get_all_suppliers
from quotation_service import get_all_quotations
from cost_service import get_supplier_cost_comparison
from message_service import get_recent_messages
from performance_service import get_reliability_report


# FACTORYMATE BACKEND INTEGRATION TEST


def main():

    print("=" * 50)
    print("FACTORYMATE BACKEND INTEGRATION TEST")
    print("=" * 50)

    initialize_database()
    print("\n1. Database: WORKING")

    suppliers = get_all_suppliers()
    print("2. Supplier Service: WORKING")
    print("   Registered suppliers:", len(suppliers))

    quotations = get_all_quotations()
    print("3. Quotation Service: WORKING")
    print("   Saved quotations:", len(quotations))

    costs = get_supplier_cost_comparison(
        "Mild Steel Sheet"
    )
    print("4. Cost Service: WORKING")
    print("   Matching quotations:", len(costs))

    messages = get_recent_messages()
    print("5. Message Service: WORKING")
    print("   Recent messages:", len(messages))

    performance = get_reliability_report()
    print("6. Performance Service: WORKING")
    print("   Suppliers in report:", len(performance))

    print("\n" + "=" * 50)
    print("BACKEND INTEGRATION TEST COMPLETED")
    print("=" * 50)


if __name__ == "__main__":
    main()
