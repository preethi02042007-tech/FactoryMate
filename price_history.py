
from quotation_service import get_all_quotations
from collections import defaultdict


# FACTORYMATE SUPPLIER PRICE HISTORY


def show_price_history():

    print("\n" + "=" * 50)
    print("       FACTORYMATE SUPPLIER PRICE HISTORY")
    print("=" * 50)

    quotations = get_all_quotations()

    if not quotations:

        print("\nNo quotation history available.")
        return

    history = defaultdict(list)

    for quotation in quotations:

        if quotation["supplier_id"] is None:
            continue

        key = (
            quotation["supplier_id"],
            quotation["material"]
        )

        history[key].append(quotation)

    if not history:

        print("\nNo registered supplier price history found.")
        return

    print("\nSOURCE: SHARED QUOTATION SERVICE")
    print("NOTE: SAMPLE / TEST DATA IS NOT REAL SUPPLIER DATA")

    for key, records in history.items():

        records.sort(
            key=lambda item: item["created"]
        )

        first = records[0]
        latest = records[-1]

        print("\n" + "-" * 45)

        print("Supplier:", first["supplier"])
        print("Material:", first["material"])

        print("\nPRICE RECORDS")

        displayed_records = []
        previous_record = None

        for record in records:

            current_record = (
                record["created"][:10],
                record["price_per_kg"]
            )

            if current_record != previous_record:

                displayed_records.append(record)
                previous_record = current_record

        for record in displayed_records:

            print(
                "Date:", record["created"][:10],
                "| Price: ₹" + str(record["price_per_kg"]) + "/kg"
            )

        print("\nFirst recorded price: ₹" + str(first["price_per_kg"]) + "/kg")
        print("Latest recorded price: ₹" + str(latest["price_per_kg"]) + "/kg")

        if latest["price_per_kg"] > first["price_per_kg"]:

            print("Overall price increased.")

        elif latest["price_per_kg"] < first["price_per_kg"]:

            print("Overall price decreased.")

        else:

            print("Overall price unchanged.")

    print("\n" + "=" * 50)
    print("PRICE HISTORY COMPLETED")
    print("=" * 50)


if __name__ == "__main__":

    show_price_history()
