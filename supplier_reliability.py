
from supplier_service import get_all_suppliers
from performance_service import (
    record_performance,
    get_supplier_performance,
    get_reliability_report
)


# FACTORYMATE SUPPLIER RELIABILITY TRACKER


def view_suppliers():

    print("\nREGISTERED SUPPLIERS")

    suppliers = get_all_suppliers()

    if not suppliers:

        print("No registered suppliers found.")
        return

    for supplier in suppliers:

        print("\nSupplier ID:", supplier["id"])
        print("Contact:", supplier["supplier_name"])
        print("Company:", supplier["company_name"])


def record_supplier_performance():

    print("\nRECORD SUPPLIER PERFORMANCE")

    suppliers = get_all_suppliers()

    if not suppliers:

        print("No registered suppliers available.")
        return

    print("\nAVAILABLE SUPPLIERS")

    for supplier in suppliers:

        print(
            "ID:", supplier["id"],
            "| Company:", supplier["company_name"],
            "| Contact:", supplier["supplier_name"]
        )

    try:

        supplier_id = int(
            input("\nEnter supplier ID: ").strip()
        )

        print("\nDELIVERY STATUS")
        print("1. On Time")
        print("2. Delayed")

        delivery_choice = input(
            "Choose delivery status: "
        ).strip()

        if delivery_choice == "1":

            delivery_status = "On Time"

        elif delivery_choice == "2":

            delivery_status = "Delayed"

        else:

            print("Invalid delivery status.")
            return

        print("\nQUALITY CHECK")
        print("1. No quality issue")
        print("2. Quality issue reported")

        quality_choice = input(
            "Choose quality status: "
        ).strip()

        if quality_choice == "1":

            quality_issue = False

        elif quality_choice == "2":

            quality_issue = True

        else:

            print("Invalid quality status.")
            return

        notes = input(
            "\nEnter notes (optional): "
        ).strip()

        record_id = record_performance(
            supplier_id=supplier_id,
            delivery_status=delivery_status,
            quality_issue=quality_issue,
            notes=notes or None
        )

        print("\nPERFORMANCE RECORDED SUCCESSFULLY")
        print("Record ID:", record_id)

    except ValueError as error:

        print("\nUnable to record performance:", error)


def view_supplier_history():

    print("\nSUPPLIER PERFORMANCE HISTORY")

    suppliers = get_all_suppliers()

    if not suppliers:

        print("No registered suppliers found.")
        return

    for supplier in suppliers:

        print(
            "ID:", supplier["id"],
            "| Company:", supplier["company_name"]
        )

    try:

        supplier_id = int(
            input("\nEnter supplier ID: ").strip()
        )

        records = get_supplier_performance(supplier_id)

        if not records:

            print("\nNo performance records found.")
            return

        for record in records:

            print("\n-----------------------------")
            print("Record ID:", record["id"])
            print("Delivery:", record["delivery_status"])
            print(
                "Quality issue:",
                "Yes" if record["quality_issue"] else "No"
            )
            print("Notes:", record["notes"])
            print("Recorded at:", record["recorded_at"])

    except ValueError as error:

        print("\nUnable to retrieve history:", error)


def view_reliability_report():

    print("\nSUPPLIER RELIABILITY REPORT")

    reports = get_reliability_report()

    if not reports:

        print("No supplier records found.")
        return

    for item in reports:

        print("\n" + "-" * 40)

        print("Supplier:", item["supplier_name"])
        print("Company:", item["company_name"])
        print("Total deliveries:", item["total_deliveries"])

        if item["on_time_percentage"] is None:

            print("Reliability: No performance data available.")

        else:

            print(
                "On-time delivery:",
                str(item["on_time_percentage"]) + "%"
            )

        print("On-time deliveries:", item["on_time"])
        print("Delayed deliveries:", item["delayed"])
        print("Quality issues:", item["quality_issues"])


def main():

    while True:

        print("\n" + "=" * 45)
        print("     FACTORYMATE SUPPLIER RELIABILITY")
        print("=" * 45)

        print("1. View registered suppliers")
        print("2. Record supplier performance")
        print("3. View reliability report")
        print("4. View supplier performance history")
        print("5. Exit")

        choice = input("\nChoose an option: ").strip()

        if choice == "1":

            view_suppliers()

        elif choice == "2":

            record_supplier_performance()

        elif choice == "3":

            view_reliability_report()

        elif choice == "4":

            view_supplier_history()

        elif choice == "5":

            print("\nReliability Tracker closed.")
            break

        else:

            print("\nInvalid option. Please try again.")


if __name__ == "__main__":

    main()
