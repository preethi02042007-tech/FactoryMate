
from quotation_service import get_all_quotations


# FACTORYMATE SUPPLIER QUOTATIONS


def view_quotations():

    print("\n" + "=" * 50)
    print("       FACTORYMATE SUPPLIER QUOTATIONS")
    print("=" * 50)

    quotations = get_all_quotations()

    if not quotations:

        print("\nNo supplier quotations found.")
        return

    print("\nSAVED SUPPLIER QUOTATIONS")
    print("NOTE: TEST DATA MAY NOT BE REAL SUPPLIER RESPONSES")

    for quotation in quotations:

        print("\n" + "-" * 40)

        print("Quotation ID:", quotation["id"])
        print("Supplier:", quotation["supplier"])
        print("Material:", quotation["material"])
        print("Quantity:", quotation["quantity_kg"], "kg")
        print("Price: ₹" + str(quotation["price_per_kg"]) + "/kg")
        print("GST:", quotation["gst"])
        print("GST Rate:", quotation["gst_rate"])
        print("Transport:", quotation["transport"])

        print("Date:", quotation["created"])

        if quotation["supplier_id"] is None:

            print("Supplier Status: UNREGISTERED / UNVERIFIED")

        else:

            print("Supplier Status: REGISTERED")

    print("\n" + "=" * 50)
    print("TOTAL QUOTATIONS:", len(quotations))
    print("=" * 50)


if __name__ == "__main__":

    view_quotations()
