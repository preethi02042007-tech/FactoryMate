from pathlib import Path

bot_path = Path("bot.py")
backup_path = Path("bot_before_gemini_integration_backup.py")

if not bot_path.exists() or not backup_path.exists():
    raise SystemExit("ERROR: bot.py or its backup is missing.")

original = bot_path.read_text(encoding="utf-8")

if len(original) < 10000:
    raise SystemExit("ERROR: bot.py is unexpectedly small. No changes made.")

if "async def on_voice(update, context):" not in original:
    raise SystemExit("ERROR: Voice handler not found.")

if "async def on_photo(update, context):" not in original:
    raise SystemExit("ERROR: Photo handler not found.")

updated = original

if "import json" not in updated:
    updated = updated.replace(
        "import logging\n",
        "import json\nimport logging\n",
        1
    )

if "from google import genai" not in updated:
    updated = updated.replace(
        "import subprocess\n",
        "import subprocess\n\nfrom google import genai\nfrom google.genai import types\n",
        1
    )

start = updated.index("# HANDLE VOICE MESSAGES")
end = updated.index("# START COMMAND", start)

new_handlers = r'''
# GEMINI CONFIGURATION

GEMINI_MODEL = "gemini-3.5-flash-lite"


def get_gemini_client():

    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        raise ValueError("GEMINI_API_KEY is not loaded.")

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=120000)
    )


# TRANSCRIBE VOICE USING GEMINI

def transcribe_voice_gemini(audio_path):

    client = get_gemini_client()

    audio_file = client.files.upload(file=str(audio_path))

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
        raise RuntimeError("Gemini returned an empty transcript.")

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
        raise RuntimeError("Gemini returned an empty photo result.")

    if raw_text.startswith("```"):
        lines = raw_text.splitlines()

        if lines and lines[0].startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        raw_text = "\n".join(lines).strip()

    result = json.loads(raw_text)

    if not isinstance(result, dict):
        raise ValueError("Gemini did not return a JSON object.")

    return result


def display_photo_value(value):

    if value is None or str(value).strip() == "":
        return "Not detected"

    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "None"

    return str(value)


# HANDLE VOICE MESSAGES

async def on_voice(update, context):

    m = update.message

    audio_path = f"media/{m.message_id}.ogg"
    transcription_path = f"media/{m.message_id}_transcription.txt"

    telegram_file = await m.voice.get_file()
    await telegram_file.download_to_drive(audio_path)

    save(m.chat_id, "in", "voice", None, audio_path)

    try:

        try:
            transcription = transcribe_voice_gemini(audio_path)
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

    except Exception as error:

        logging.exception("Voice transcription error")

        reply = (
            "Voice note was saved, but transcription failed.\n\n"
            "Please try again with a clearer or shorter recording."
        )

    await m.reply_text(reply)

    save(m.chat_id, "out", "text", reply)


# HANDLE PHOTO MESSAGES

async def on_photo(update, context):

    m = update.message

    telegram_file = await m.photo[-1].get_file()

    path = f"media/{m.message_id}.jpg"

    await telegram_file.download_to_drive(path)

    save(m.chat_id, "in", "photo", None, path)

    try:

        quote = extract_photo_with_gemini(path)

        supplier = display_photo_value(quote.get("supplier_name"))
        material = display_photo_value(quote.get("material"))

        quantity = display_photo_value(quote.get("quantity"))
        unit = display_photo_value(quote.get("unit"))

        if quantity != "Not detected" and unit != "Not detected":
            quantity = f"{quantity} {unit}"

        price = display_photo_value(quote.get("price_per_unit"))

        gst_status = display_photo_value(quote.get("gst_status"))
        gst_rate = display_photo_value(quote.get("gst_rate"))

        if gst_rate != "Not detected":
            gst_status = f"{gst_status} ({gst_rate})"

        transport = display_photo_value(quote.get("transport"))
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

        logging.exception("Photo quotation extraction failed")

        reply = (
            "Photo was saved, but quotation reading failed.\n\n"
            "Please try a clearer image or send the quotation "
            "details as a text message."
        )

    await m.reply_text(reply)

    save(m.chat_id, "out", "text", reply)


'''

updated = updated[:start] + new_handlers + updated[end:]

if len(updated) < 10000:
    raise SystemExit("ERROR: Updated file is unexpectedly small. No changes made.")

# Check syntax before writing anything.
compile(updated, str(bot_path), "exec")

bot_path.write_text(updated, encoding="utf-8")

print("GEMINI INTEGRATION SCRIPT COMPLETED")
print("Python syntax check: PASSED")
print("Updated bot.py size:", bot_path.stat().st_size, "bytes")
print("Original backup remains unchanged.")
