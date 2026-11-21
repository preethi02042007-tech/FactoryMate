
import re

from quotation_service import get_all_quotations


# FACTORYMATE SUPPLIER FOLLOW-UP ASSISTANT


def identify_missing_details(quotation):

    missing = []

    gst = (quotation["gst"] or "").strip().lower()

    if not gst or gst == "unknown":

        missing.append("GST status")

    elif gst == "extra" and quotation["gst_rate"] is None:

        missing.append("GST rate")

    if quotation["transport"] is None:

        missing.append("Transport charges")

    original_message = quotation["original_message"] or ""

    delivery_patterns = [
        r"delivery\s+in\s+\d+\s+days?",
        r"within\s+\d+\s+days?",
        r"dispatch\s+in\s+\d+\s+days?",
        r"delivery\s+by\s+\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    ]

    delivery_found = any(
        re.search(pattern, original_message, re.IGNORECASE)
        for pattern in delivery_patterns
    )

    if not delivery_found:

        missing.append("Expected delivery date")

    return missing


def create_followup_message(quotation, missing):

    supplier = quotation["supplier"]
    material = quotation["material"]

    message = (
        "Hello " + str(supplier) + ",\n\n"
        "Thank you for sharing your quotation for "
        + str(material) + ".\n\n"
        "Could you please confirm the following details?\n"
    )

    for detail in missing:

        message += "- " + detail + "\n"

    message += (
        "\nPlease share these details so we can review "
        "your quotation accurately.\n\n"
        "Thank you."
    )

    return message


def main():

    print("\n" + "=" * 50)
    print("       FACTORYMATE FOLLOW-UP ASSISTANT")
    print("=" * 50)

    quotations = get_all_quotations()

    if not quotations:

        print("\nNo quotations available.")
        return

    print("\nFOLLOW-UP REVIEW")
    print("SOURCE: SHARED QUOTATION SERVICE")
    print("NOTE: SAMPLE / TEST DATA MAY BE PRESENT")

    found_followups = False

    for quotation in quotations:

        missing = identify_missing_details(quotation)

        if not missing:
            continue

        found_followups = True

        print("\n" + "-" * 45)

        print("Quotation ID:", quotation["id"])
        print("Supplier:", quotation["supplier"])
        print("Material:", quotation["material"])

        if quotation["supplier_id"] is None:

            print("WARNING: Supplier is UNREGISTERED / UNVERIFIED")

        else:

            print("Supplier status: REGISTERED")

        print("\nMissing details:")

        for detail in missing:

            print("-", detail)

        draft = create_followup_message(
            quotation,
            missing
        )

        print("\nDRAFT FOLLOW-UP MESSAGE")
        print("-" * 30)
        print(draft)

        print("\nSTATUS: Draft only. Not sent.")

    if not found_followups:

        print("\nAll quotations have the required details.")

    print("\n" + "=" * 50)
    print("FOLLOW-UP REVIEW COMPLETED")
    print("No messages were sent.")
    print("=" * 50)


if __name__ == "__main__":

    main()
