
import re

from quotation_service import get_all_quotations


# FACTORYMATE DELIVERY & PAYMENT TERMS


def extract_delivery_terms(message):

    if not message:
        return None

    text = message.lower()

    patterns = [
        r"\bdelivery\s+in\s+\d+\s+days?\b",
        r"\bdeliver(?:ed|y)?\s+within\s+\d+\s+days?\b",
        r"\bdispatch(?:ed)?\s+within\s+\d+\s+days?\b",
        r"\bready\s+in\s+\d+\s+days?\b",
        r"\bwithin\s+\d+\s+days?\b",
        r"\b\d+\s+days?\s+(?:delivery|dispatch)\b"
    ]

    for pattern in patterns:

        match = re.search(pattern, text)

        if match:
            return match.group(0)

    return None


def extract_payment_terms(message):

    if not message:
        return None

    text = message.lower()

    patterns = [
        r"\b\d+\s*%\s*advance\b",
        r"\b\d+\s*%\s*advance\s+payment\b",
        r"\bfull\s+advance(?:\s+payment)?\b",
        r"\badvance\s+payment\b",
        r"\bcash\s+on\s+delivery\b",
        r"\bpayment\s+on\s+delivery\b",
        r"\bpayment\s+after\s+delivery\b",
        r"\b\d+\s+days?\s+credit\b",
        r"\bcredit\s+of\s+\d+\s+days?\b"
    ]

    for pattern in patterns:

        match = re.search(pattern, text)

        if match:
            return match.group(0)

    return None


def review_supplier_terms():

    print("\n" + "=" * 50)
    print("FACTORYMATE - DELIVERY & PAYMENT TERMS")
    print("=" * 50)

    print("SOURCE: SHARED QUOTATION SERVICE")
    print("SAMPLE / TEST DATA - NOT VERIFIED SUPPLIER TERMS")

    quotations = get_all_quotations()

    if not quotations:

        print("\nNo quotations found.")
        return

    for quotation in quotations:

        message = quotation["original_message"] or ""

        delivery = extract_delivery_terms(message)
        payment = extract_payment_terms(message)

        print("\n" + "=" * 40)

        print("Quotation ID:", quotation["id"])
        print("Supplier:", quotation["supplier"] or "Unknown")
        print("Material:", quotation["material"] or "Unknown")

        if quotation["supplier_id"] is None:

            print("Supplier status: UNREGISTERED / UNVERIFIED")

        else:

            print("Supplier status: REGISTERED")

        print("\nDELIVERY INFORMATION:")

        if delivery:

            print("Detected:", delivery)

        else:

            print("Not provided or not recognised.")

        print("\nPAYMENT INFORMATION:")

        if payment:

            print("Detected:", payment)

        else:

            print("Not provided or not recognised.")

        if not delivery or not payment:

            print("\nFOLLOW-UP REQUIRED:")

            if not delivery:

                print("- Ask supplier to confirm delivery time.")

            if not payment:

                print("- Ask supplier to confirm payment terms.")

        else:

            print("\nBoth delivery and payment terms detected.")

    print("\n" + "=" * 50)
    print("NOTE:")
    print("Detected terms are extracted from original messages.")
    print("Verify them with the supplier before making decisions.")
    print("=" * 50)


if __name__ == "__main__":

    review_supplier_terms()
