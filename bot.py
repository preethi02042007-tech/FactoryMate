
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from google import genai
from google.genai import types

from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CommandHandler,
    filters
)

from database import initialize_database
from supplier_service import get_supplier_by_telegram_id
from quotation_service import (
    save_quotation as save_quotation_service,
    complete_quotation as complete_quotation_service,
    get_quotation_by_id
)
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

initialize_database()


# LOCAL WHISPER CONFIGURATION

FFMPEG_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA", ""),
    "Microsoft",
    "WinGet",
    "Packages",
    "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe",
    "ffmpeg-9.1-full_build",
    "bin",
    "ffmpeg.exe"
)

WHISPER_MODEL = "models/ggml-small-q5_1.bin"


# SAVE MESSAGES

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


# SAVE QUOTATION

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
        telegram_chat_id=chat_id,
        transport_status=quote.get("transport_status")
    )


# CHECK ALL MISSING DETAILS

def get_missing_fields(quote):

    missing = []

    if quote.get("material") is None:
        missing.append("Material")

    if quote.get("quantity_kg") is None:
        missing.append("Quantity in kg")

    if quote.get("price_per_kg") is None:
        missing.append("Price per kg")

    if quote.get("gst") == "Unknown":
        missing.append("GST status (included or extra)")

    if (
        quote.get("gst") == "Extra"
        and quote.get("gst_rate") is None
    ):
        missing.append("GST percentage")

    if quote.get("transport") is None:
        missing.append("Transport charges")

    return missing


# CHECK ESSENTIAL DETAILS ONLY

def get_core_missing_fields(quote):

    missing = []

    if quote.get("material") is None:
        missing.append("Material")

    if quote.get("quantity_kg") is None:
        missing.append("Quantity in kg")

    if quote.get("price_per_kg") is None:
        missing.append("Price per kg")

    return missing


# TELEGRAM ACCOUNT ID

async def my_id(update, context):

    chat_id = update.effective_chat.id

    await update.message.reply_text(
        "YOUR TELEGRAM ACCOUNT ID\n\n"
        + str(chat_id)
        + "\n\nShare this ID with the factory owner "
        "for manual supplier account linking."
    )


# CANCEL PENDING QUOTATION

async def cancel_quote(update, context):

    context.user_data.pop("pending_quote", None)
    context.user_data.pop("completion_quote_id", None)
    context.user_data.pop("completion_details", None)

    reply = (
        "Your pending quotation has been cancelled.\n\n"
        "You can send a new quotation whenever you are ready."
    )

    await update.message.reply_text(reply)

    save(
        update.effective_chat.id,
        "out",
        "text",
        reply
    )


# PARSE GST AND TRANSPORT DETAILS FOR AN EXISTING QUOTATION

def parse_completion_message(message_text):

    result = {
        "gst": None,
        "gst_rate": None,
        "transport": None
    }

    gst_match = re.search(
        r"\bgst\s*[:=-]?\s*(included|incl|extra|additional|excluded)\b",
        message_text,
        re.IGNORECASE
    )

    if gst_match:
        value = gst_match.group(1).lower()
        result["gst"] = (
            "Included" if value in ("included", "incl") else "Extra"
        )

    rate_match = re.search(
        r"\bgst\b[^\n]{0,35}?(\d+(?:\.\d+)?)\s*%",
        message_text,
        re.IGNORECASE
    )

    if not rate_match:
        rate_match = re.search(
            r"(\d+(?:\.\d+)?)\s*%\s*gst\b",
            message_text,
            re.IGNORECASE
        )

    if rate_match:
        result["gst_rate"] = float(rate_match.group(1))

    free_match = re.search(
        r"\btransport\s*[:=-]?\s*(free|included|no\s*charge|nil)\b",
        message_text,
        re.IGNORECASE
    )

    if free_match:
        result["transport"] = 0.0
    else:
        transport_match = re.search(
            r"\btransport\s*[:=-]?\s*(\d+(?:\.\d+)?)",
            message_text,
            re.IGNORECASE
        )

        if transport_match:
            result["transport"] = float(transport_match.group(1))

    return result


# START COMPLETING AN EXISTING QUOTATION

async def complete_quote_command(update, context):

    if not context.args:
        await update.message.reply_text(
            "Please provide a quotation ID.\\n\\n"
            "Example: /completequote 10"
        )
        return

    try:
        quotation_id = int(context.args[0])
        if quotation_id <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "Invalid quotation ID. Please enter a positive number."
        )
        return

    quotation = get_quotation_by_id(quotation_id)

    if not quotation:
        await update.message.reply_text(
            "Quotation not found."
        )
        return

    chat_id = update.effective_chat.id

    if quotation["telegram_chat_id"] != chat_id:
        await update.message.reply_text(
            "You are not authorized to complete this quotation."
        )
        return

    if quotation["status"] != "INCOMPLETE":
        await update.message.reply_text(
            "This quotation is not marked INCOMPLETE.\\n"
            "Only incomplete quotations can be completed."
        )
        return

    context.user_data["completion_quote_id"] = quotation_id
    context.user_data["completion_details"] = {
        "gst": None,
        "gst_rate": None,
        "transport": None
    }

    await update.message.reply_text(
        "COMPLETING QUOTATION " + str(quotation_id) + "\\n\\n"
        + "Material: " + str(quotation["material"]) + "\\n"
        + "Quantity: " + str(quotation["quantity_kg"]) + " kg\\n"
        + "Price: " + str(quotation["price_per_kg"]) + "/kg\\n\\n"
        + "Please send GST status and transport amount in one message.\\n\\n"
        + "Example 1: GST: Extra 18%, Transport: 1200\\n"
        + "Example 2: GST: Included, Transport: 0\\n\\n"
        + "Enter 0 if transport is free.\\n"
        + "Use /cancelquote to stop."
    )


# HANDLE TEXT MESSAGES

async def on_text(update, context):

    m = update.message
    chat_id = m.chat_id
    message_text = m.text.strip()

    save(chat_id, "in", "text", message_text)

    # Handle an existing quotation completion before normal quote parsing.
    completion_id = context.user_data.get("completion_quote_id")

    if completion_id is not None:
        details = context.user_data["completion_details"]
        parsed = parse_completion_message(message_text)

        for field in ("gst", "gst_rate", "transport"):
            if parsed.get(field) is not None:
                details[field] = parsed[field]

        missing = []

        if details.get("gst") is None:
            missing.append("GST status: Included or Extra")

        elif details["gst"] == "Extra" and details.get("gst_rate") is None:
            missing.append("GST percentage, for example 18%")

        if details.get("transport") is None:
            missing.append("Transport amount (enter 0 if free)")

        if missing:
            reply = (
                "QUOTATION COMPLETION IN PROGRESS\\n\\n"
                "Please provide the remaining details:\\n- "
                + "\\n- ".join(missing)
                + "\\n\\nExample: GST: Extra 18%, Transport: 1200"
            )
            await m.reply_text(reply)
            save(chat_id, "out", "text", reply)
            return

        try:
            updated = complete_quotation_service(
                completion_id,
                chat_id,
                details["gst"],
                details.get("gst_rate"),
                details["transport"]
            )
        except (ValueError, PermissionError) as error:
            context.user_data.pop("completion_quote_id", None)
            context.user_data.pop("completion_details", None)
            reply = "COULD NOT COMPLETE QUOTATION\\n\\n" + str(error)
            await m.reply_text(reply)
            save(chat_id, "out", "text", reply)
            return

        context.user_data.pop("completion_quote_id", None)
        context.user_data.pop("completion_details", None)

        reply = (
            "QUOTATION COMPLETED SUCCESSFULLY\\n\\n"
            + "Quotation ID: " + str(updated["id"]) + "\\n"
            + "Material: " + str(updated["material"]) + "\\n"
            + "GST: " + str(updated["gst"]) + "\\n"
            + "GST rate: " + str(updated["gst_rate"]) + "\\n"
            + "Transport: " + str(updated["transport"]) + "\\n"
            + "Status: " + str(updated["status"]) + "\\n\\n"
            + "The existing quotation was updated. No duplicate was created."
        )

        await m.reply_text(reply)
        save(chat_id, "out", "text", reply)
        return

    supplier = find_supplier_by_telegram_id(chat_id)

    if supplier:

        supplier_name = (
            supplier["company_name"]
            or supplier["supplier_name"]
        )

    else:

        supplier_name = "Unregistered Telegram account"

    # Extract information from the latest message.

    new_quote = extract_quote(
        supplier_name,
        message_text
    )

    # Check whether this supplier already has a pending quote.

    pending = context.user_data.get("pending_quote")

    # Do not treat an ordinary message as a quotation.

    has_basic_details = any([
        new_quote.get("material") is not None,
        new_quote.get("quantity_kg") is not None,
        new_quote.get("price_per_kg") is not None
    ])

    if pending is None and not has_basic_details:

        reply = (
            "Message received and saved.\n\n"
            "Please send a quotation containing:\n"
            "1. Material name\n"
            "2. Quantity in kg\n"
            "3. Price per kg\n\n"
            "You can send GST and transport details too."
        )

        await m.reply_text(reply)

        save(chat_id, "out", "text", reply)

        return

    # Start a new pending quotation if needed.

    if pending is None:

        pending = {
            "quote": {
                "supplier": supplier_name,
                "material": None,
                "quantity_kg": None,
                "price_per_kg": None,
                "gst": "Unknown",
                "gst_rate": None,
                "transport": None,
                "transport_status": "UNKNOWN"
            },
            "messages": []
        }

    # Combine new information with previously received details.

    combined_quote = pending["quote"]

    for field in [
        "material",
        "quantity_kg",
        "price_per_kg",
        "gst_rate",
        "transport",
        "transport_status"
    ]:

        if new_quote.get(field) is not None:
            combined_quote[field] = new_quote[field]

    if new_quote.get("gst") != "Unknown":
        combined_quote["gst"] = new_quote["gst"]

    pending["messages"].append(message_text)

    # Essential details must be available before saving.

    core_missing = get_core_missing_fields(combined_quote)

    if core_missing:

        context.user_data["pending_quote"] = pending

        missing_text = "\n".join(
            "- " + field
            for field in core_missing
        )

        reply = (
            "QUOTATION DETAILS RECEIVED\n\n"
            "I have collected the following information:\n"
            + "Material: " + str(combined_quote["material"]) + "\n"
            + "Quantity: " + str(combined_quote["quantity_kg"]) + "\n"
            + "Price per kg: " + str(combined_quote["price_per_kg"]) + "\n\n"
            + "STILL REQUIRED:\n"
            + missing_text
            + "\n\nPlease send the missing essential details.\n"
            + "Use /cancelquote to cancel this quotation."
        )

        await m.reply_text(reply)

        save(chat_id, "out", "text", reply)

        return

    # Essential details are available.
    # GST and transport may still be incomplete.
    # Save the quotation with the correct status.

    missing_fields = get_missing_fields(combined_quote)

    original_message = "\n".join(pending["messages"])

    quotation_id = save_quotation(
        chat_id,
        supplier,
        combined_quote,
        original_message
    )

    # Clear pending quotation after successful save.

    context.user_data.pop("pending_quote", None)

    if supplier:

        identity_message = (
            "Registered supplier: " + supplier_name
        )

    else:

        identity_message = (
            "Supplier account is not registered yet.\n"
            "Your quotation is saved as unverified."
        )

    if missing_fields:

        status_message = "INCOMPLETE"

        missing_text = "\n".join(
            "- " + field
            for field in missing_fields
        )

        reply = (
            "QUOTATION SAVED AS INCOMPLETE\n\n"
            + identity_message + "\n"
            + "Quotation ID: " + str(quotation_id) + "\n"
            + "Material: " + str(combined_quote["material"]) + "\n"
            + "Quantity: " + str(combined_quote["quantity_kg"]) + " kg\n"
            + "Price: ₹" + str(combined_quote["price_per_kg"]) + "/kg\n"
            + "GST: " + str(combined_quote["gst"]) + "\n"
            + "GST rate: " + str(combined_quote["gst_rate"]) + "\n"
            + "Transport: " + str(combined_quote["transport"]) + "\n\n"
            + "STILL REQUIRED:\n"
            + missing_text
            + "\n\n"
            + "This quotation will not appear in final supplier "
            "cost rankings until all required details are completed."
        )

    else:

        status_message = "COMPLETE"

        reply = (
            "QUOTATION COMPLETED AND SAVED\n\n"
            + identity_message + "\n"
            + "Quotation ID: " + str(quotation_id) + "\n"
            + "Material: " + str(combined_quote["material"]) + "\n"
            + "Quantity: " + str(combined_quote["quantity_kg"]) + " kg\n"
            + "Price: ₹" + str(combined_quote["price_per_kg"]) + "/kg\n"
            + "GST: " + str(combined_quote["gst"]) + "\n"
            + "GST rate: " + str(combined_quote["gst_rate"]) + "\n"
            + "Transport: ₹" + str(combined_quote["transport"]) + "\n\n"
            + "Please verify these details."
        )

    logging.info(
        "Quotation %s saved with status %s",
        quotation_id,
        status_message
    )

    await m.reply_text(reply)

    save(chat_id, "out", "text", reply)


# TRANSCRIBE VOICE USING LOCAL WHISPER

def transcribe_voice(audio_path, transcription_path):

    if not os.path.isfile(FFMPEG_PATH):
        raise FileNotFoundError(
            "FFmpeg executable was not found."
        )

    if not os.path.isfile(WHISPER_MODEL):
        raise FileNotFoundError(
            "Whisper model was not found."
        )

    audio_relative = os.path.relpath(audio_path).replace("\\", "/")
    model_relative = WHISPER_MODEL.replace("\\", "/")
    output_relative = os.path.relpath(
        transcription_path
    ).replace("\\", "/")

    whisper_filter = (
        f"whisper=model='{model_relative}':"
        f"language=auto:"
        f"use_gpu=false:"
        f"destination='{output_relative}':"
        f"format=text"
    )

    result = subprocess.run(
        [
            FFMPEG_PATH,
            "-y",
            "-i", audio_relative,
            "-af", whisper_filter,
            "-f", "null",
            "-"
        ],
        capture_output=True,
        text=True,
        timeout=300
    )

    if result.returncode != 0:

        logging.error(
            "Whisper transcription failed: %s",
            result.stderr[-3000:]
        )

        raise RuntimeError(
            "FFmpeg could not transcribe the voice note."
        )

    if not os.path.isfile(transcription_path):

        raise RuntimeError(
            "Transcription output file was not created."
        )

    with open(
        transcription_path,
        "r",
        encoding="utf-8",
        errors="replace"
    ) as file:

        transcription = file.read().strip()

    if not transcription:

        raise RuntimeError(
            "No speech could be recognized in the recording."
        )

    return transcription


# GEMINI CONFIGURATION

GEMINI_MODEL = "gemini-3.5-flash-lite"


def get_gemini_client():

    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:

        raise ValueError(
            "GEMINI_API_KEY is not loaded."
        )

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=120000)
    )


# TRANSCRIBE VOICE USING GEMINI

def transcribe_voice_gemini(audio_path):

    client = get_gemini_client()

    audio_file = client.files.upload(
        file=str(audio_path)
    )

    prompt = """
    Transcribe this recording exactly as spoken.

    This is an Indian manufacturing supplier quotation.
    Pay careful attention to material names, supplier names,
    quantities, units, and prices.

    Possible terms include Mild Steel Sheet, MS Sheet,
    kilograms, rupees per kilogram, GST and transport.

    Do not invent missing words or details.
    If a word is unclear, mark it as [unclear].
    Return only the transcript.
    """

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[audio_file, prompt]
    )

    transcription = (response.text or "").strip()

    if not transcription:

        raise RuntimeError(
            "Gemini returned an empty transcript."
        )

    return transcription


# READ QUOTATION PHOTO USING GEMINI

def extract_photo_with_gemini(image_path):

    client = get_gemini_client()

    image_bytes = Path(image_path).read_bytes()

    prompt = """
    Read this supplier quotation image.

    Extract these fields:
    - supplier_name
    - material
    - quantity
    - unit
    - price_per_unit
    - gst_status
    - gst_rate
    - transport
    - quotation_date
    - other_details

    Return valid JSON only.

    Use null for information that is missing or unreadable.
    Do not guess or invent values.
    Include an uncertain_fields array for unclear text.
    Preserve the original meaning and units.
    """

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            prompt,
            types.Part.from_bytes(
                data=image_bytes,
                mime_type="image/jpeg"
            )
        ]
    )

    raw_text = (response.text or "").strip()

    if not raw_text:

        raise RuntimeError(
            "Gemini returned an empty photo result."
        )

    if raw_text.startswith("```"):

        lines = raw_text.splitlines()

        if lines and lines[0].startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        raw_text = "\n".join(lines).strip()

    result = json.loads(raw_text)

    if not isinstance(result, dict):

        raise ValueError(
            "Gemini did not return a JSON object."
        )

    return result


def display_photo_value(value):

    if value is None or str(value).strip() == "":
        return "Not detected"

    if isinstance(value, list):

        return ", ".join(
            str(item) for item in value
        ) or "None"

    return str(value)


# HANDLE VOICE MESSAGES

async def on_voice(update, context):

    m = update.message

    audio_path = f"media/{m.message_id}.ogg"

    transcription_path = (
        f"media/{m.message_id}_transcription.txt"
    )

    telegram_file = await m.voice.get_file()

    await telegram_file.download_to_drive(audio_path)

    save(
        m.chat_id,
        "in",
        "voice",
        None,
        audio_path
    )

    try:

        try:

            transcription = transcribe_voice_gemini(
                audio_path
            )

            method = "Gemini AI"

        except Exception:

            logging.exception(
                "Gemini voice transcription failed. Trying Whisper."
            )

            transcription = transcribe_voice(
                audio_path,
                transcription_path
            )

            method = "Local Whisper fallback"

        reply = (
            "VOICE TRANSCRIPTION COMPLETED\n"
            f"Transcription method: {method}\n\n"
            "Recognized text:\n\n"
            + transcription
            + "\n\nPLEASE VERIFY THIS TEXT.\n"
            "If it is correct, copy and send it as a text message.\n"
            "If anything is incorrect, edit the text before sending.\n\n"
            "FactoryMate will process it only after you send "
            "the confirmed text."
        )

    except subprocess.TimeoutExpired:

        reply = (
            "Voice transcription took too long.\n\n"
            "Please try a shorter voice note."
        )

    except Exception:

        logging.exception(
            "Voice transcription error"
        )

        reply = (
            "Voice note was saved, but transcription failed.\n\n"
            "Please try again with a clearer or shorter recording."
        )

    await m.reply_text(reply)

    save(
        m.chat_id,
        "out",
        "text",
        reply
    )


# HANDLE PHOTO MESSAGES

async def on_photo(update, context):

    m = update.message

    telegram_file = await m.photo[-1].get_file()

    path = f"media/{m.message_id}.jpg"

    await telegram_file.download_to_drive(path)

    save(
        m.chat_id,
        "in",
        "photo",
        None,
        path
    )

    try:

        quote = extract_photo_with_gemini(path)

        supplier = display_photo_value(
            quote.get("supplier_name")
        )

        material = display_photo_value(
            quote.get("material")
        )

        quantity = display_photo_value(
            quote.get("quantity")
        )

        unit = display_photo_value(
            quote.get("unit")
        )

        if (
            quantity != "Not detected"
            and unit != "Not detected"
        ):

            quantity = f"{quantity} {unit}"

        price = display_photo_value(
            quote.get("price_per_unit")
        )

        gst_status = display_photo_value(
            quote.get("gst_status")
        )

        gst_rate = display_photo_value(
            quote.get("gst_rate")
        )

        if gst_rate != "Not detected":

            gst_status = f"{gst_status} ({gst_rate})"

        transport = display_photo_value(
            quote.get("transport")
        )

        quotation_date = display_photo_value(
            quote.get("quotation_date")
        )

        other_details = display_photo_value(
            quote.get("other_details")
        )

        uncertain = display_photo_value(
            quote.get("uncertain_fields", [])
        )

        reply = (
            "PHOTO QUOTATION READING COMPLETED\n\n"
            "Extracted details:\n\n"
            f"Supplier: {supplier}\n"
            f"Material: {material}\n"
            f"Quantity: {quantity}\n"
            f"Price: {price}\n"
            f"GST: {gst_status}\n"
            f"Transport: {transport}\n"
            f"Quotation date: {quotation_date}\n"
            f"Other details: {other_details}\n"
            f"Uncertain fields: {uncertain}\n\n"
            "PLEASE VERIFY THESE DETAILS.\n"
            "Copy the details, correct anything that is wrong, "
            "and send them as a text message.\n\n"
            "FactoryMate will process the quotation only after "
            "you send the confirmed text."
        )

    except Exception:

        logging.exception(
            "Photo quotation extraction failed"
        )

        reply = (
            "Photo was saved, but quotation reading failed.\n\n"
            "Please try a clearer image or send the quotation "
            "details as a text message."
        )

    await m.reply_text(reply)

    save(
        m.chat_id,
        "out",
        "text",
        reply
    )


# START COMMAND

async def start(update, context):

    await update.message.reply_text(
        "Welcome to FactoryMate!\n\n"
        "Your Smart Manufacturing Partner.\n\n"
        "Send a supplier quotation as text or a voice note.\n"
        "Voice notes will be transcribed for your verification.\n\n"
        "Use /myid to view your Telegram account ID.\n"
        "Use /cancelquote to cancel a pending quotation.\\n"
        "Use /completequote ID to complete an incomplete quotation."
    )


# START TELEGRAM BOT

app = ApplicationBuilder().token(TOKEN).build()

app.add_handler(
    CommandHandler("start", start)
)

app.add_handler(
    CommandHandler("myid", my_id)
)

app.add_handler(
    CommandHandler("cancelquote", cancel_quote)
)

app.add_handler(
    CommandHandler("completequote", complete_quote_command)
)

app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        on_text
    )
)

app.add_handler(
    MessageHandler(
        filters.VOICE,
        on_voice
    )
)

app.add_handler(
    MessageHandler(
        filters.PHOTO,
        on_photo
    )
)


if __name__ == "__main__":

    print("FACTORYMATE TELEGRAM BOT STARTING...")

    app.run_polling()
