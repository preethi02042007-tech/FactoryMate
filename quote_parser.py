
import re


# FACTORYMATE QUOTATION PARSER V5


MATERIAL_ALIASES = {
    "mild steel sheet": [
        "mild steel sheet",
        "mild steel sheets",
        "ms sheet",
        "ms sheets",
        "mild steel"
    ],
    "stainless steel": [
        "stainless steel",
        "ss sheet",
        "ss sheets",
        "stainless steel sheet"
    ],
    "aluminium": [
        "aluminium",
        "aluminum",
        "aluminium sheet",
        "aluminum sheet"
    ],
    "copper": [
        "copper",
        "copper sheet"
    ]
}


def extract_quote(supplier_name, message):

    text = str(message).lower()

    # MATERIAL

    material = None

    for standard_name, aliases in MATERIAL_ALIASES.items():

        for alias in aliases:

            if re.search(
                r"(?<!\w)" + re.escape(alias) + r"(?!\w)",
                text
            ):
                material = standard_name.title()
                break

        if material:
            break

    # QUANTITY

    quantity = None

    quantity_patterns = [
        r"(?:quantity|qty)\s*[:=-]?\s*(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilograms?)",
        r"(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilograms?)"
    ]

    for pattern in quantity_patterns:

        match = re.search(pattern, text)

        if match:
            quantity = float(match.group(1))
            break

    # PRICE PER KG

    price = None

    price_patterns = [
        r"(?:price|rate|deal\s*price)\s*[:=-]?\s*(?:₹|rs\.?|rupees?)?\s*(\d+(?:\.\d+)?)\s*(?:rupees?\s*)?(?:per|/)\s*(?:kg|kgs|kilogram)",
        r"(?:₹|rs\.?|rupees?)\s*(\d+(?:\.\d+)?)\s*(?:per|/)\s*(?:kg|kgs|kilogram)",
        r"(?:price|rate|deal\s*price)\s*[:=-]?\s*(?:₹|rs\.?|rupees?)?\s*(\d+(?:\.\d+)?)"
    ]

    for pattern in price_patterns:

        match = re.search(pattern, text)

        if match:
            price = float(match.group(1))
            break

    # GST RATE
    # Supports GST: Applicable 18%, GST 18%, and 18% GST.

    gst_rate_match = re.search(
        r"gst\s*[:=-]?\s*(?:is\s*)?(?:(?:applicable|extra|included|incl)\s*)?"
        r"(\d+(?:\.\d+)?)\s*%"
        r"|(\d+(?:\.\d+)?)\s*%\s*gst",
        text
    )

    gst_rate = None

    if gst_rate_match:
        gst_rate = float(
            gst_rate_match.group(1)
            or gst_rate_match.group(2)
        )

    # GST STATUS

    if re.search(
        r"gst\s*[:=-]?\s*(?:is\s*)?(?:included|incl)\b",
        text
    ):
        gst = "Included"

    elif re.search(
        r"gst\s*[:=-]?\s*(?:is\s*)?(?:extra|additional|excluded)\b",
        text
    ):
        gst = "Extra"

    else:
        gst = "Unknown"

    # TRANSPORT

    transport = None
    transport_status = "UNKNOWN"

    if re.search(
        r"transport\s*[:=-]?\s*(?:free|included|no\s*charge|nil)\b",
        text
    ):
        transport = 0.0
        transport_status = "FREE"

    else:

        transport_match = re.search(
            r"transport\s*[:=-]?\s*"
            r"(?:₹|rs\.?|rupees?)?\s*"
            r"(\d+(?:\.\d+)?)",
            text
        )

        if transport_match:

            transport = float(transport_match.group(1))
            transport_status = "KNOWN_AMOUNT"

        elif re.search(
            r"transport.{0,60}\b(extra|additional|separate|as applicable)\b",
            text
        ) or re.search(
            r"\b(extra|additional|separate)\b.{0,40}transport",
            text
        ):

            transport_status = "EXTRA_AMOUNT_PENDING"

    # MISSING FIELDS

    missing_fields = []

    if material is None:
        missing_fields.append("material")

    if quantity is None:
        missing_fields.append("quantity")

    if price is None:
        missing_fields.append("price per kg")

    if gst == "Unknown":
        missing_fields.append("GST status")

    if gst == "Extra" and gst_rate is None:
        missing_fields.append("GST percentage")

    if transport is None:
        missing_fields.append("transport charges")

    is_complete = len(missing_fields) == 0

    return {
        "supplier": supplier_name,
        "material": material,
        "quantity_kg": quantity,
        "price_per_kg": price,
        "gst": gst,
        "gst_rate": gst_rate,
        "transport": transport,
        "transport_status": transport_status,
        "missing_fields": missing_fields,
        "is_complete": is_complete
    }


if __name__ == "__main__":

    test_messages = [
        (
            "ABC Steels",
            "Material: Mild Steel Sheet, Quantity: 100 kg, Price: 65 rupees per kg, GST: Extra 18%, Transport: 1200"
        ),
        (
            "Sri Lakshmi Metals",
            "Material: Mild Steel Sheet, Quantity: 100 kg, Price: 62 rupees per kg, GST: Extra 18%, Transport: 900"
        ),
        (
            "Bharat Steel Traders",
            "Material: Stainless Steel, Quantity: 50 kg, Price: 120 rupees per kg, GST: Included, Transport: 500"
        ),
        (
            "Krishna Metals",
            "Material: Aluminium, Quantity: 25 kg, Price: 210 rupees per kg, GST: Extra, Transport: Free"
        ),
        (
            "Ravi Industrial Suppliers",
            "Material: Copper, Quantity: 10 kg, Price: 850 rupees per kg"
        ),
        (
            "ABC Steels",
            "Supplier: ABC Steels, Material: Mild Steel Sheet, Quantity: 100 kg, Price: 65 rupees per kg, GST: Applicable 18%, Transport: Extra (as applicable)"
        )
    ]

    print("=" * 55)
    print("FACTORYMATE QUOTATION PARSER V5")
    print("=" * 55)

    for supplier, message in test_messages:

        quote = extract_quote(supplier, message)

        print("\nSUPPLIER:", supplier)

        for key, value in quote.items():
            print(f"{key}: {value}")

        print("-" * 55)
