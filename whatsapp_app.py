
import hashlib
import hmac
import json
import logging
import os
import re

import httpx

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from database import (
    get_whatsapp_conversation,
    save_whatsapp_conversation,
    reset_whatsapp_conversation,
)

from message_service import save_message

from supplier_service import (
    get_supplier_by_whatsapp_number,
    normalize_phone_number,
)

from quotation_service import (
    save_quotation,
    complete_whatsapp_quotation,
)

from quote_parser import extract_quote


# ============================================================
# CONFIGURATION
# ============================================================

load_dotenv()

logging.basicConfig(level=logging.INFO)

logger = logging.getLogger("factorymate.whatsapp")

WA_TOKEN = os.getenv("WA_TOKEN")
WA_PHONE_ID = os.getenv("WA_PHONE_ID")
WA_APP_SECRET = os.getenv("WA_APP_SECRET")
WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN")

GRAPH_VERSION = os.getenv("GRAPH_VERSION", "vXX.X")

# Mock is the default. Real sending requires explicit live mode.
WA_SEND_MODE = os.getenv("WA_SEND_MODE", "mock").lower()

if not WA_VERIFY_TOKEN:
    raise RuntimeError("WA_VERIFY_TOKEN is missing.")

if not WA_APP_SECRET:
    raise RuntimeError("WA_APP_SECRET is missing.")

if WA_SEND_MODE not in ("mock", "live"):
    raise RuntimeError("WA_SEND_MODE must be mock or live.")

if WA_SEND_MODE == "live":

    if not WA_TOKEN:
        raise RuntimeError("WA_TOKEN is missing.")

    if not WA_PHONE_ID:
        raise RuntimeError("WA_PHONE_ID is missing.")

    if not re.fullmatch(r"v\d+\.\d+", GRAPH_VERSION):
        raise RuntimeError(
            "GRAPH_VERSION is invalid. Configure a real Meta Graph API version."
        )


app = FastAPI(
    title="FactoryMate WhatsApp API",
    version="2.0.0"
)


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/")
async def health_check():

    return {
        "application": "FactoryMate WhatsApp API",
        "status": "running",
        "send_mode": WA_SEND_MODE
    }


# ============================================================
# META WEBHOOK VERIFICATION
# ============================================================

@app.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(

    hub_mode: str = Query(default=None, alias="hub.mode"),

    hub_verify_token: str = Query(
        default=None,
        alias="hub.verify_token"
    ),

    hub_challenge: str = Query(
        default=None,
        alias="hub.challenge"
    )

):

    if (
        hub_mode == "subscribe"
        and hub_verify_token
        and hmac.compare_digest(
            hub_verify_token,
            WA_VERIFY_TOKEN
        )
        and hub_challenge is not None
    ):

        logger.info("WhatsApp webhook verification successful.")

        return hub_challenge

    logger.warning("WhatsApp webhook verification failed.")

    raise HTTPException(
        status_code=403,
        detail="Webhook verification failed."
    )


# ============================================================
# META SIGNATURE VALIDATION
# ============================================================

def verify_signature(request: Request, body: bytes):

    signature = request.headers.get("X-Hub-Signature-256")

    if not signature:
        return False

    expected_signature = "sha256=" + hmac.new(
        WA_APP_SECRET.encode("utf-8"),
        body,
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(
        signature,
        expected_signature
    )


# ============================================================
# WHATSAPP OUTGOING MESSAGE
# ============================================================

async def send_whatsapp_text(recipient, message):

    if WA_SEND_MODE == "mock":

        logger.info(
            "MOCK WHATSAPP MESSAGE | Recipient=%s | Message=%s",
            recipient,
            message
        )

        return {
            "mock": True,
            "recipient": recipient
        }

    url = (
        f"https://graph.facebook.com/"
        f"{GRAPH_VERSION}/{WA_PHONE_ID}/messages"
    )

    headers = {
        "Authorization": f"Bearer {WA_TOKEN}",
        "Content-Type": "application/json"
    }

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "text",
        "text": {
            "preview_url": False,
            "body": message
        }
    }

    async with httpx.AsyncClient(timeout=30.0) as client:

        response = await client.post(
            url,
            headers=headers,
            json=payload
        )

        if response.is_error:

            logger.error(
                "WhatsApp API error. HTTP=%s",
                response.status_code
            )

            raise RuntimeError(
                f"WhatsApp API returned HTTP {response.status_code}."
            )

        return response.json()


async def reply_to_sender(sender_id, message):

    result = await send_whatsapp_text(
        sender_id,
        message
    )

    save_message(
        chat_id=sender_id,
        direction="out",
        kind="text",
        text=message,
        channel="whatsapp",
        sender_id=sender_id
    )

    return result


# ============================================================
# QUOTATION COMPLETION PARSER
# ============================================================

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
            "Included"
            if value in ("included", "incl")
            else "Extra"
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
            result["transport"] = float(
                transport_match.group(1)
            )

    return result


# ============================================================
# QUOTATION FIELD VALIDATION
# ============================================================

def get_core_missing_fields(quote):

    missing = []

    if not quote.get("material"):
        missing.append("Material name")

    if quote.get("quantity_kg") is None:
        missing.append("Quantity in kg")

    if quote.get("price_per_kg") is None:
        missing.append("Price per kg")

    return missing


def get_missing_fields(quote):

    missing = get_core_missing_fields(quote)

    gst = quote.get("gst")

    if not gst or gst == "Unknown":
        missing.append("GST status: Included or Extra")

    elif gst == "Extra" and quote.get("gst_rate") is None:
        missing.append("GST percentage")

    if quote.get("transport") is None:
        missing.append("Transport charges")

    return missing


# ============================================================
# SUPPLIER IDENTIFICATION
# ============================================================

def get_whatsapp_supplier(sender_id):
    """
    Identify a registered supplier using a valid Indian mobile number.

    Synthetic sender IDs and invalid numbers are not treated as
    supplier identities.
    """

    try:
        normalize_phone_number(sender_id)

    except ValueError:
        # Synthetic IDs and invalid numbers skip supplier lookup.
        return None

    try:

        return get_supplier_by_whatsapp_number(sender_id)

    except ValueError:

        # A valid phone number may still match multiple suppliers.
        # Never assign an ambiguous supplier automatically.

        logger.warning(
            "Supplier lookup failed or matched multiple suppliers."
        )

        return None


def get_supplier_name(supplier):

    if supplier:

        return (
            supplier.get("company_name")
            or supplier.get("supplier_name")
            or "Registered supplier"
        )

    return "Unregistered WhatsApp account"


# ============================================================
# PERSISTENT CONVERSATION HELPERS
# ============================================================

def get_conversation_data(sender_id):

    conversation = get_whatsapp_conversation(sender_id)

    if not conversation:

        return "IDLE", {}

    return (
        conversation["state"],
        conversation.get("data") or {}
    )


# ============================================================
# COMPLETE AN EXISTING INCOMPLETE QUOTATION
# ============================================================

async def process_completion(
    sender_id,
    message_text,
    conversation_data
):

    quotation_id = conversation_data.get("quotation_id")

    if not quotation_id:

        reset_whatsapp_conversation(sender_id)

        return (
            "The saved quotation reference was missing. "
            "Please send the quotation details again."
        )

    details = conversation_data.get(
        "completion_details",
        {
            "gst": None,
            "gst_rate": None,
            "transport": None
        }
    )

    parsed = parse_completion_message(message_text)

    for field in ("gst", "gst_rate", "transport"):

        if parsed.get(field) is not None:
            details[field] = parsed[field]

    missing = []

    if details.get("gst") is None:
        missing.append("GST status: Included or Extra")

    elif (
        details["gst"] == "Extra"
        and details.get("gst_rate") is None
    ):
        missing.append("GST percentage, for example 18%")

    if details.get("transport") is None:
        missing.append("Transport amount (enter 0 if free)")

    if missing:

        save_whatsapp_conversation(
            sender_id,
            "COMPLETING_QUOTE",
            {
                "quotation_id": quotation_id,
                "completion_details": details
            }
        )

        return (
            "QUOTATION COMPLETION IN PROGRESS\n\n"
            "Please provide the remaining details:\n- "
            + "\n- ".join(missing)
            + "\n\nExample: GST: Extra 18%, Transport: 1200"
        )

    try:

        updated = complete_whatsapp_quotation(
            quotation_id=quotation_id,
            sender_id=sender_id,
            gst=details["gst"],
            gst_rate=details.get("gst_rate"),
            transport=details["transport"]
        )

    except (ValueError, PermissionError) as error:

        reset_whatsapp_conversation(sender_id)

        return (
            "COULD NOT COMPLETE QUOTATION\n\n"
            + str(error)
        )

    reset_whatsapp_conversation(sender_id)

    return (
        "QUOTATION COMPLETED SUCCESSFULLY\n\n"
        + "Quotation ID: " + str(updated["id"]) + "\n"
        + "Material: " + str(updated["material"]) + "\n"
        + "GST: " + str(updated["gst"]) + "\n"
        + "GST rate: " + str(updated["gst_rate"]) + "\n"
        + "Transport: " + str(updated["transport"]) + "\n"
        + "Status: " + str(updated["status"]) + "\n\n"
        + "The existing quotation was updated. "
        "No duplicate was created."
    )


# ============================================================
# COLLECT AND SAVE A NEW QUOTATION
# ============================================================

async def process_new_quotation(
    sender_id,
    message_text,
    supplier,
    conversation_data
):

    supplier_name = get_supplier_name(supplier)

    new_quote = extract_quote(
        supplier_name,
        message_text
    )

    pending = conversation_data.get("pending_quote")

    has_basic_details = any([
        new_quote.get("material") is not None,
        new_quote.get("quantity_kg") is not None,
        new_quote.get("price_per_kg") is not None
    ])

    if pending is None and not has_basic_details:

        return (
            "Message received and saved.\n\n"
            "Please send a quotation containing:\n"
            "1. Material name\n"
            "2. Quantity in kg\n"
            "3. Price per kg\n\n"
            "You can send GST and transport details too."
        )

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

    if new_quote.get("gst") not in (None, "Unknown"):

        combined_quote["gst"] = new_quote["gst"]

    pending["messages"].append(message_text)

    core_missing = get_core_missing_fields(combined_quote)

    if core_missing:

        save_whatsapp_conversation(
            sender_id,
            "COLLECTING_QUOTE",
            {
                "pending_quote": pending
            }
        )

        missing_text = "\n".join(
            "- " + field
            for field in core_missing
        )

        return (
            "QUOTATION DETAILS RECEIVED\n\n"
            "I have collected:\n"
            + "Material: " + str(combined_quote["material"]) + "\n"
            + "Quantity: " + str(combined_quote["quantity_kg"]) + "\n"
            + "Price per kg: " + str(combined_quote["price_per_kg"]) + "\n\n"
            + "STILL REQUIRED:\n"
            + missing_text
            + "\n\nPlease send the missing essential details."
        )

    missing_fields = get_missing_fields(combined_quote)

    original_message = "\n".join(pending["messages"])

    supplier_id = supplier["id"] if supplier else None

    quotation_id = save_quotation(
        supplier=supplier_name,
        material=combined_quote["material"],
        quantity_kg=combined_quote["quantity_kg"],
        price_per_kg=combined_quote["price_per_kg"],
        gst=combined_quote["gst"],
        gst_rate=combined_quote["gst_rate"],
        transport=combined_quote["transport"],
        original_message=original_message,
        supplier_id=supplier_id,
        transport_status=combined_quote["transport_status"],
        source_channel="whatsapp",
        sender_id=sender_id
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

    if missing_fields:

        status = "INCOMPLETE"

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
            + "Price: " + str(combined_quote["price_per_kg"]) + "/kg\n"
            + "GST: " + str(combined_quote["gst"]) + "\n"
            + "GST rate: " + str(combined_quote["gst_rate"]) + "\n"
            + "Transport: " + str(combined_quote["transport"]) + "\n\n"
            + "STILL REQUIRED:\n"
            + missing_text
            + "\n\nThis quotation will not appear in final supplier "
            "cost rankings until all required details are completed."
        )

        completion_details = {
            "gst": (
                combined_quote["gst"]
                if combined_quote["gst"] != "Unknown"
                else None
            ),
            "gst_rate": combined_quote["gst_rate"],
            "transport": combined_quote["transport"]
        }

        save_whatsapp_conversation(
            sender_id,
            "COMPLETING_QUOTE",
            {
                "quotation_id": quotation_id,
                "completion_details": completion_details
            }
        )

    else:

        status = "COMPLETE"

        reply = (
            "QUOTATION COMPLETED AND SAVED\n\n"
            + identity_message + "\n"
            + "Quotation ID: " + str(quotation_id) + "\n"
            + "Material: " + str(combined_quote["material"]) + "\n"
            + "Quantity: " + str(combined_quote["quantity_kg"]) + " kg\n"
            + "Price: " + str(combined_quote["price_per_kg"]) + "/kg\n"
            + "GST: " + str(combined_quote["gst"]) + "\n"
            + "GST rate: " + str(combined_quote["gst_rate"]) + "\n"
            + "Transport: " + str(combined_quote["transport"]) + "\n"
            + "Status: COMPLETE"
        )

        reset_whatsapp_conversation(sender_id)

    logger.info(
        "WhatsApp quotation saved. ID=%s Status=%s Sender=%s",
        quotation_id,
        status,
        sender_id
    )

    return reply


# ============================================================
# PROCESS INCOMING WHATSAPP TEXT
# ============================================================

async def process_incoming_text(sender_id, message_text):

    state, conversation_data = get_conversation_data(sender_id)

    if message_text.strip().lower() in (
        "cancel",
        "cancelquote",
        "/cancelquote"
    ):

        reset_whatsapp_conversation(sender_id)

        return "Your pending WhatsApp quotation conversation was cancelled."

    if state == "COMPLETING_QUOTE":

        return await process_completion(
            sender_id,
            message_text,
            conversation_data
        )

    supplier = get_whatsapp_supplier(sender_id)

    return await process_new_quotation(
        sender_id,
        message_text,
        supplier,
        conversation_data
    )


# ============================================================
# PROCESS META WEBHOOK PAYLOAD
# ============================================================

async def process_webhook_payload(payload):

    if payload.get("object") != "whatsapp_business_account":

        return {"status": "ignored"}

    for entry in payload.get("entry", []):

        for change in entry.get("changes", []):

            if change.get("field") != "messages":
                continue

            value = change.get("value", {})

            for message in value.get("messages", []):

                sender_id = message.get("from")
                message_id = message.get("id")
                message_type = message.get("type")

                if not sender_id or not message_id:
                    continue

                if message_type != "text":

                    logger.info(
                        "Unsupported WhatsApp message type: %s",
                        message_type
                    )

                    continue

                message_text = (
                    message.get("text", {}).get("body", "").strip()
                )

                if not message_text:
                    continue

                saved_id = save_message(
                    chat_id=sender_id,
                    direction="in",
                    kind="text",
                    text=message_text,
                    channel="whatsapp",
                    sender_id=sender_id,
                    provider_message_id=message_id
                )

                if saved_id is None:

                    logger.info(
                        "Duplicate WhatsApp message ignored: %s",
                        message_id
                    )

                    continue

                try:

                    reply = await process_incoming_text(
                        sender_id,
                        message_text
                    )

                    await reply_to_sender(
                        sender_id,
                        reply
                    )

                except Exception:

                    logger.exception(
                        "WhatsApp message processing failed. "
                        "Sender=%s MessageID=%s",
                        sender_id,
                        message_id
                    )

                    try:

                        await reply_to_sender(
                            sender_id,
                            "FactoryMate received your message, "
                            "but could not process it. "
                            "Please try again later."
                        )

                    except Exception:

                        logger.exception(
                            "Could not send WhatsApp error response."
                        )

            for status in value.get("statuses", []):

                logger.info(
                    "WhatsApp delivery status received: %s",
                    status.get("status")
                )

    return {"status": "received"}


# ============================================================
# META WEBHOOK RECEIVE
# ============================================================

@app.post("/webhook")
async def receive_webhook(request: Request):

    body = await request.body()

    if not verify_signature(request, body):

        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature."
        )

    try:

        payload = json.loads(body.decode("utf-8"))

    except (UnicodeDecodeError, json.JSONDecodeError):

        raise HTTPException(
            status_code=400,
            detail="Invalid JSON payload."
        )

    return await process_webhook_payload(payload)


# ============================================================
# LOCAL SERVER
# ============================================================

if __name__ == "__main__":

    import uvicorn

    uvicorn.run(
        "whatsapp_app:app",
        host="127.0.0.1",
        port=8000,
        reload=True
    )
