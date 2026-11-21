
import logging
import os

from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CommandHandler,
    filters
)

from database import initialize_database
from supplier_service import get_supplier_by_telegram_id
from quotation_service import save_quotation as save_quotation_service
from message_service import save_message
from quote_parser import extract_quote


# CONFIGURATION

logging.basicConfig(level=logging.INFO)

TOKEN = os.environ.get("TELEGRAM_TOKEN")

if not TOKEN:
    raise ValueError(
        "TELEGRAM_TOKEN is not set. Please configure it first."
    )

os.makedirs("media", exist_ok=True)


# INITIALIZE SHARED DATABASE

initialize_database()


# SAVE MESSAGES USING SHARED SERVICE

def save(chat_id, direction, kind, text=None, file_path=None):

    return save_message(
        chat_id=chat_id,
        direction=direction,
        kind=kind,
        text=text,
        file_path=file_path
    )


# FIND REGISTERED SUPPLIER

def find_supplier_by_telegram_id(chat_id):

    return get_supplier_by_telegram_id(chat_id)


# SAVE QUOTATION USING SHARED SERVICE

def save_quotation(chat_id, supplier, quote, original_message):

    if supplier:

        supplier_id = supplier["id"]

        supplier_name = (
            supplier["company_name"]
            or supplier["supplier_name"]
        )

    else:

        supplier_id = None

        supplier_name = "Unregistered Telegram account"

    return save_quotation_service(
        supplier=supplier_name,
        material=quote["material"],
        quantity_kg=quote["quantity_kg"],
        price_per_kg=quote["price_per_kg"],
        gst=quote.get("gst"),
        gst_rate=quote.get("gst_rate"),
        transport=quote.get("transport"),
        original_message=original_message,
        supplier_id=supplier_id,
        chat_id=chat_id,
        telegram_chat_id=chat_id
    )


# TELEGRAM ACCOUNT ID COMMAND

async def my_id(update, context):

    chat_id = update.effective_chat.id

    await update.message.reply_text(
        "YOUR TELEGRAM ACCOUNT ID\n\n"
        + str(chat_id)
        + "\n\nShare this ID with the factory owner "
        "for manual supplier account linking."
    )


# HANDLE TEXT MESSAGES

async def on_text(update, context):

    m = update.message

    save(m.chat_id, "in", "text", m.text)

    if m.text.startswith("/"):
        return

    supplier = find_supplier_by_telegram_id(m.chat_id)

    if supplier:

        supplier_name = (
            supplier["company_name"]
            or supplier["supplier_name"]
        )

    else:

        supplier_name = "Unregistered Telegram account"

    quote = extract_quote(supplier_name, m.text)

    if (
        quote["material"] is not None
        and quote["quantity_kg"] is not None
        and quote["price_per_kg"] is not None
    ):

        save_quotation(
            m.chat_id,
            supplier,
            quote,
            m.text
        )

        if supplier:

            identity_message = (
                "Registered supplier: " + supplier_name
            )

        else:

            identity_message = (
                "Supplier account is not registered yet.\n"
                "Your quotation is saved as unverified."
            )

        reply = (
            "QUOTATION EXTRACTED AND SAVED\n\n"
            + identity_message + "\n"
            + "Material: " + str(quote["material"]) + "\n"
            + "Quantity: " + str(quote["quantity_kg"]) + " kg\n"
            + "Price: ₹" + str(quote["price_per_kg"]) + "/kg\n"
            + "GST: " + str(quote["gst"]) + "\n"
            + "GST rate: " + str(quote["gst_rate"]) + "\n"
            + "Transport: " + str(quote["transport"]) + "\n\n"
            + "Please verify these details."
        )

    else:

        reply = (
            "Message received and saved.\n\n"
            "I could not identify a complete quotation yet. "
            "Please provide material, quantity and price per kg."
        )

    await m.reply_text(reply)

    save(m.chat_id, "out", "text", reply)


# HANDLE VOICE MESSAGES

async def on_voice(update, context):

    m = update.message

    f = await m.voice.get_file()

    path = f"media/{m.message_id}.ogg"

    await f.download_to_drive(path)

    save(m.chat_id, "in", "voice", None, path)

    await m.reply_text(
        "Voice note saved. Voice quotation reading is not available yet."
    )


# HANDLE PHOTO MESSAGES

async def on_photo(update, context):

    m = update.message

    f = await m.photo[-1].get_file()

    path = f"media/{m.message_id}.jpg"

    await f.download_to_drive(path)

    save(m.chat_id, "in", "photo", None, path)

    await m.reply_text(
        "Photo saved. Photo quotation reading is not available yet."
    )


# START COMMAND

async def start(update, context):

    await update.message.reply_text(
        "Welcome to FactoryMate!\n\n"
        "Your Smart Manufacturing Partner.\n\n"
        "Send a supplier quotation in text format.\n"
        "Use /myid to view your Telegram account ID."
    )


# START TELEGRAM BOT

app = ApplicationBuilder().token(TOKEN).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("myid", my_id))

app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        on_text
    )
)

app.add_handler(
    MessageHandler(filters.VOICE, on_voice)
)

app.add_handler(
    MessageHandler(filters.PHOTO, on_photo)
)


if __name__ == "__main__":

    print("FACTORYMATE TELEGRAM BOT STARTING...")
    app.run_polling()
