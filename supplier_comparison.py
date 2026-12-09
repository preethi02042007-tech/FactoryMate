
from cost_service import get_supplier_cost_comparison


# FACTORYMATE SUPPLIER COST COMPARISON


def compare_suppliers():

    print("\n" + "=" * 50)
    print("       FACTORYMATE COST COMPARISON")
    print("=" * 50)

    material = input(
        "\nEnter material name: "
    ).strip()

    if not material:

        print("Material name cannot be empty.")
        return

    try:
        results = get_supplier_cost_comparison(material)
    except ValueError as error:
        print("\nComparison blocked:", error)
        return

    if not results:

        print("\nNo registered supplier quotations found.")
        return

    print("\nSUPPLIER COST RANKING (BY EFFECTIVE COST PER KG)")
    print("Material:", material)

    print("\nNOTE: ESTIMATED COSTS BASED ON SAVED QUOTATIONS")

    for rank, item in enumerate(results, start=1):

        print("\n" + "-" * 40)

        print("RANK:", rank)
        print("Supplier:", item["supplier"])
        print("Company:", item["company"])
        print("Quotation ID:", item["quotation_id"])
        print("Quantity:", item["quantity_kg"], "kg")
        print("Price: ₹" + str(item["price_per_kg"]) + "/kg")

        print("Material cost: ₹" + str(item["material_cost"]))
        print("Transport: ₹" + str(item["transport"]))
        print("GST: ₹" + str(item["gst_amount"]))
        print("GST status:", item["gst_status"])

        print(
            "Estimated total: ₹"
            + str(item["estimated_total"])
        )

        print(
            "Effective cost per kg: ₹"
            + str(item["effective_cost_per_kg"]) + "/kg"
        )

        if item["gst_status"] in (
            "Unknown",
            "GST rate missing"
        ):

            print("WARNING: GST details need verification.")

    print("\n" + "=" * 50)
    print("COMPARISON COMPLETED")
    print("=" * 50)


if __name__ == "__main__":

    compare_suppliers()
