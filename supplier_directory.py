
from supplier_service import (
    register_supplier,
    get_all_suppliers,
    search_supplier_by_phone,
    link_telegram_account,
    validate_telegram_link,
    mask_telegram_id,
)


# FACTORYMATE SUPPLIER DIRECTORY


def register_new_supplier():

    print("\nREGISTER NEW SUPPLIER")

    supplier_name = input("Enter supplier contact name: ").strip()
    company_name = input("Enter company name: ").strip()
    phone_number = input(
        "Enter phone number with country code: "
    ).strip()

    try:

        supplier_id = register_supplier(
            supplier_name=supplier_name,
            company_name=company_name or None,
            phone_number=phone_number or None
        )

        print("\nSUPPLIER REGISTERED SUCCESSFULLY")
        print("Supplier ID:", supplier_id)

    except ValueError as error:

        print("\nRegistration failed:", error)


def view_all_suppliers():

    print("\nREGISTERED SUPPLIERS")

    suppliers = get_all_suppliers()

    if not suppliers:

        print("No suppliers registered yet.")
        return

    for supplier in suppliers:

        print("\n-----------------------------")
        print("Supplier ID:", supplier["id"])
        print("Contact:", supplier["supplier_name"])
        print("Company:", supplier["company_name"])
        print("Phone:", supplier["phone_number"])

        telegram_status = (
            f"Yes ({mask_telegram_id(supplier['telegram_chat_id'])})"
            if supplier["telegram_chat_id"]
            else "No"
        )

        print("Telegram linked:", telegram_status)


def search_supplier():

    print("\nSEARCH SUPPLIER")

    phone_number = input(
        "Enter supplier phone number with country code: "
    ).strip()

    supplier = search_supplier_by_phone(phone_number)

    if supplier:

        print("\nSUPPLIER FOUND")
        print("Supplier ID:", supplier["id"])
        print("Contact:", supplier["supplier_name"])
        print("Company:", supplier["company_name"])
        print("Phone:", supplier["phone_number"])
        print("Telegram ID:", mask_telegram_id(supplier["telegram_chat_id"]))

    else:

        print("\nSupplier not found.")


def link_telegram():

    print("\nLINK TELEGRAM ACCOUNT")

    suppliers = get_all_suppliers()

    if not suppliers:

        print("No registered suppliers available.")
        return

    print("\nREGISTERED SUPPLIERS")

    for supplier in suppliers:

        print(
            "ID:", supplier["id"],
            "| Contact:", supplier["supplier_name"],
            "| Company:", supplier["company_name"]
        )

    try:

        supplier_id = int(
            input("\nEnter supplier ID: ").strip()
        )

        chat_id = int(
            input("Enter Telegram account ID: ").strip()
        )

        supplier, validated_chat_id = validate_telegram_link(
            supplier_id,
            chat_id
        )

        print(
            f"\nConfirm linking supplier #{supplier['id']} "
            f"({supplier['company_name'] or supplier['supplier_name']}) "
            f"to Telegram {mask_telegram_id(validated_chat_id)}? (yes/no)"
        )
        confirm = input("Confirm: ").strip().lower()
        if confirm not in ("y", "yes"):
            print("\nTelegram linking cancelled.")
            return

        link_telegram_account(
            supplier_id,
            validated_chat_id
        )

        print("\nTELEGRAM ACCOUNT LINKED SUCCESSFULLY")

    except ValueError as error:

        print("\nLinking failed:", error)


def main():

    while True:

        print("\n" + "=" * 45)
        print("       FACTORYMATE SUPPLIER DIRECTORY")
        print("=" * 45)

        print("1. Register supplier")
        print("2. View all suppliers")
        print("3. Search supplier by phone")
        print("4. Link Telegram account")
        print("5. Exit")

        choice = input("\nChoose an option: ").strip()

        if choice == "1":

            register_new_supplier()

        elif choice == "2":

            view_all_suppliers()

        elif choice == "3":

            search_supplier()

        elif choice == "4":

            link_telegram()

        elif choice == "5":

            print("\nSupplier Directory closed.")
            break

        else:

            print("\nInvalid option. Please try again.")


if __name__ == "__main__":

    main()
