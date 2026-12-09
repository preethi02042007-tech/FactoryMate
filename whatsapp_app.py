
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
    get_whatsapp_processed_event,
    save_whatsapp_processed_event,
)

from message_service import (
    save_message,
    get_message_by_provider_id,
    claim_message_for_processing,
    mark_message_processed,
    mark_message_failed,
)

from supplier_service import (
    get_supplier_by_whatsapp_number,
    normalize_phone_number,
)

from quotation_service import (
    save_quotation,
    complete_whatsapp_quotation,
    update_incomplete_whatsapp_quotation_details,
    get_quotation_by_id,
    get_quotation_by_source_message_id,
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
    version="2.1.0"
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
                "WhatsApp API error. HTTP=%s Response=%s",
                response.status_code,
                response.text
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

    included_patterns = [
        r"\bgst\s*[:=-]?\s*(?:is\s*)?(?:included|incl)\b",
        r"\bgst\s*[:=-]?\s*(?:is\s*)?\d+(?:\.\d+)?\s*%\s*(?:is\s*)?(?:included|incl)\b",
        r"\d+(?:\.\d+)?\s*%\s*gst\s*(?:is\s*)?(?:included|incl)\b",
    ]
    extra_patterns = [
        r"\bgst\s*[:=-]?\s*(?:is\s*)?(?:extra|additional|excluded)\b",
        r"\bgst\s*[:=-]?\s*(?:is\s*)?\d+(?:\.\d+)?\s*%\s*(?:is\s*)?(?:extra|additional|excluded)\b",
        r"\d+(?:\.\d+)?\s*%\s*gst\s*(?:is\s*)?(?:extra|additional|excluded)\b",
    ]

    if any(re.search(p, message_text, re.IGNORECASE) for p in included_patterns):
        result["gst"] = "Included"
    elif any(re.search(p, message_text, re.IGNORECASE) for p in extra_patterns):
        result["gst"] = "Extra"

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

    if not rate_match:
        rate_match = re.search(
            r"(?<!\d)(\d+(?:\.\d+)?)\s*%",
            message_text,
            re.IGNORECASE
        )

    if rate_match:
        result["gst_rate"] = float(rate_match.group(1))

    free_match = re.search(
        r"\btransport(?:\s+charges?)?\s*[:=-]?\s*(?:is\s*)?(?:free|included|no\s*charge|nil)\b",
        message_text,
        re.IGNORECASE
    )

    if free_match:
        result["transport"] = 0.0
    else:
        transport_match = re.search(
            r"\btransport(?:\s+charges?)?\s*[:=-]?\s*(?:is\s*)?(?:₹|rs\.?|rupees?)?\s*(\d+(?:\.\d+)?)\b",
            message_text,
            re.IGNORECASE
        )

        if transport_match:
            result["transport"] = float(transport_match.group(1))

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

    try:
        normalize_phone_number(sender_id)

    except ValueError:
        return None

    try:

        return get_supplier_by_whatsapp_number(sender_id)

    except ValueError:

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


def get_completion_details_from_quotation(quotation):

    return {
        "gst": (
            quotation.get("gst")
            if quotation.get("gst") != "Unknown"
            else None
        ),
        "gst_rate": quotation.get("gst_rate"),
        "transport": quotation.get("transport")
    }


# ============================================================
# BUILD QUOTATION REPLY
# ============================================================

def build_quotation_reply(
    quotation,
    supplier,
    recovered=False
):

    supplier_name = get_supplier_name(supplier)

    if supplier:

        identity_message = (
            "Registered supplier: " + supplier_name
        )

    else:

        identity_message = (
            "Supplier account is not registered yet.\n"
            "Your quotation is saved as unverified."
        )

    prefix = (
        "RECOVERED EXISTING QUOTATION\n\n"
        if recovered
        else ""
    )

    if quotation["status"] == "INCOMPLETE":

        missing_fields = quotation.get("missing_fields") or []

        if isinstance(missing_fields, str):

            try:
                missing_fields = json.loads(missing_fields)
            except json.JSONDecodeError:
                missing_fields = []

        if not missing_fields:
            missing_fields = ["Required quotation details"]

        save_whatsapp_conversation(
            quotation["sender_id"],
            "COMPLETING_QUOTE",
            {
                "quotation_id": quotation["id"],
                "completion_details": (
                    get_completion_details_from_quotation(
                        quotation
                    )
                )
            }
        )

        missing_text = "\n".join(
            "- " + str(field)
            for field in missing_fields
        )

        return (
            prefix
            + "QUOTATION SAVED AS INCOMPLETE\n\n"
            + identity_message + "\n"
            + "Quotation ID: " + str(quotation["id"]) + "\n"
            + "Material: " + str(quotation["material"]) + "\n"
            + "Quantity: " + str(quotation["quantity_kg"]) + " kg\n"
            + "Price: " + str(quotation["price_per_kg"]) + "/kg\n"
            + "GST: " + str(quotation["gst"]) + "\n"
            + "GST rate: " + str(quotation["gst_rate"]) + "\n"
            + "Transport: " + str(quotation["transport"]) + "\n\n"
            + "STILL REQUIRED:\n"
            + missing_text
            + "\n\nThis quotation will not appear in final supplier "
            "cost rankings until all required details are completed."
        )

    reset_whatsapp_conversation(quotation["sender_id"])

    return (
        prefix
        + "QUOTATION COMPLETED AND SAVED\n\n"
        + identity_message + "\n"
        + "Quotation ID: " + str(quotation["id"]) + "\n"
        + "Material: " + str(quotation["material"]) + "\n"
        + "Quantity: " + str(quotation["quantity_kg"]) + " kg\n"
        + "Price: " + str(quotation["price_per_kg"]) + "/kg\n"
        + "GST: " + str(quotation["gst"]) + "\n"
        + "GST rate: " + str(quotation["gst_rate"]) + "\n"
        + "Transport: " + str(quotation["transport"]) + "\n"
        + "Status: COMPLETE"
    )


# ============================================================
# RECOVER QUOTATION SAVED BEFORE A CRASH
# ============================================================

def recover_quotation_from_message(
    sender_id,
    source_message_id
):

    quotation = get_quotation_by_source_message_id(
        source_message_id,
        source_channel="whatsapp"
    )

    if not quotation:
        return None

    if str(quotation.get("sender_id")) != str(sender_id):

        raise PermissionError(
            "This quotation belongs to another WhatsApp sender."
        )

    supplier = get_whatsapp_supplier(sender_id)

    logger.warning(
        "Recovering quotation after retry. "
        "QuotationID=%s MessageID=%s",
        quotation["id"],
        source_message_id
    )

    return build_quotation_reply(
        quotation,
        supplier,
        recovered=True
    )


# ============================================================
# COMPLETE AN EXISTING INCOMPLETE QUOTATION
# ============================================================

async def process_completion(
    sender_id,
    message_text,
    conversation_data
):

    if conversation_data.get("completion_finished"):

        return conversation_data["response_text"]

    quotation_id = conversation_data.get("quotation_id")

    if not quotation_id:

        reset_whatsapp_conversation(sender_id)

        return (
            "The saved quotation reference was missing. "
            "Please send the quotation details again."
        )

    details = conversation_data.get("completion_details")
    if not details:
        saved_quote = get_quotation_by_id(quotation_id)
        if saved_quote:
            details = get_completion_details_from_quotation(saved_quote)
        else:
            details = {
                "gst": None,
                "gst_rate": None,
                "transport": None
            }

    parsed = parse_completion_message(message_text)

    has_parsed_update = any(
        parsed.get(field) is not None
        for field in ("gst", "gst_rate", "transport")
    )

    if has_parsed_update:
        try:
            updated = update_incomplete_whatsapp_quotation_details(
                quotation_id=quotation_id,
                sender_id=sender_id,
                gst=parsed.get("gst"),
                gst_rate=parsed.get("gst_rate"),
                transport=parsed.get("transport"),
            )
        except (ValueError, PermissionError) as error:
            reset_whatsapp_conversation(sender_id)
            return (
                "COULD NOT COMPLETE QUOTATION\n\n"
                + str(error)
            )

        updated_details = get_completion_details_from_quotation(updated)

        if updated["status"] != "COMPLETE":
            save_whatsapp_conversation(
                sender_id,
                "COMPLETING_QUOTE",
                {
                    "quotation_id": quotation_id,
                    "completion_details": updated_details,
                }
            )
            remaining = json.loads(updated.get("missing_fields") or "[]")
            remaining_lines = "\n- ".join(remaining) if remaining else "Remaining required details"
            return (
                "QUOTATION COMPLETION IN PROGRESS\n\n"
                "Please provide the remaining details:\n- "
                + remaining_lines
                + "\n\nExample: GST: Extra 18%, Transport: 1200"
            )

        reply = (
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

        save_whatsapp_conversation(
            sender_id,
            "COMPLETING_QUOTE",
            {
                "quotation_id": quotation_id,
                "completion_details": updated_details,
                "completion_finished": True,
                "response_text": reply
            }
        )

        return reply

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
        + "\n- ".join(missing or ["GST status and transport charges"])
        + "\n\nExample: GST: Extra 18%, Transport: 1200"
    )


# ============================================================
# COLLECT AND SAVE A NEW QUOTATION
# ============================================================

async def process_new_quotation(
    sender_id,
    message_text,
    supplier,
    conversation_data,
    source_message_id=None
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
            "messages": [],
            "message_ids": []
        }

    pending.setdefault("messages", [])
    pending.setdefault("message_ids", [])

    if (
        source_message_id
        and source_message_id in pending["message_ids"]
    ):

        return (
            "This message was already received and saved. "
            "Please send any additional missing quotation details "
            "in a new message."
        )

    combined_quote = pending["quote"]

    for field in [
        "material",
        "quantity_kg",
        "price_per_kg",
        "gst_rate",
        "transport"
    ]:

        if new_quote.get(field) is not None:
            combined_quote[field] = new_quote[field]

    if new_quote.get("transport_status") not in (None, "UNKNOWN"):
        combined_quote["transport_status"] = new_quote["transport_status"]

    if new_quote.get("gst") not in (None, "Unknown"):

        combined_quote["gst"] = new_quote["gst"]

    pending["messages"].append(message_text)

    if source_message_id:
        pending["message_ids"].append(source_message_id)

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
        sender_id=sender_id,
        source_message_id=source_message_id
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

async def process_incoming_text(
    sender_id,
    message_text,
    source_message_id=None
):

    if source_message_id:

        recovered_reply = recover_quotation_from_message(
            sender_id,
            source_message_id
        )

        if recovered_reply is not None:
            return recovered_reply

    state, conversation_data = get_conversation_data(sender_id)

    if conversation_data.get("completion_finished"):

        return conversation_data["response_text"]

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
        conversation_data,
        source_message_id=source_message_id
    )


# ============================================================
# EVENT LEDGER RECOVERY
# ============================================================

async def handle_existing_event(
    sender_id,
    message_id,
    saved_id,
    event
):

    if str(event.get("sender_id")) != str(sender_id):

        logger.error(
            "Event sender mismatch. MessageID=%s",
            message_id
        )

        raise PermissionError(
            "This provider message belongs to another sender."
        )

    mark_message_processed(saved_id)

    state, conversation_data = get_conversation_data(sender_id)

    if conversation_data.get("completion_finished"):
        reset_whatsapp_conversation(sender_id)

    logger.info(
        "Recovered stored WhatsApp event. "
        "MessageID=%s Action=%s",
        message_id,
        event.get("action")
    )

    await reply_to_sender(
        sender_id,
        event["response_text"]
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

                # 1. SAVE INCOMING MESSAGE

                saved_id = save_message(
                    chat_id=sender_id,
                    direction="in",
                    kind="text",
                    text=message_text,
                    channel="whatsapp",
                    sender_id=sender_id,
                    provider_message_id=message_id
                )

                # 2. HANDLE DUPLICATE MESSAGE INSERT

                if saved_id is None:

                    existing_message = get_message_by_provider_id(
                        message_id,
                        channel="whatsapp"
                    )

                    if existing_message is None:

                        logger.error(
                            "Message insert returned no ID and "
                            "existing message was not found. ID=%s",
                            message_id
                        )

                        raise RuntimeError(
                            "Could not retrieve saved WhatsApp message."
                        )

                    saved_id = existing_message["id"]

                    if str(existing_message["sender_id"]) != str(sender_id):

                        logger.error(
                            "WhatsApp sender mismatch for message ID=%s",
                            message_id
                        )

                        continue

                    message_text = existing_message["text"]

                # 3. CLAIM MESSAGE FOR PROCESSING

                claimed = claim_message_for_processing(
                    saved_id,
                    stale_after_seconds=300
                )

                if not claimed:

                    logger.info(
                        "WhatsApp message is already being processed "
                        "or cannot be claimed. ID=%s",
                        message_id
                    )

                    continue

                # 4. CHECK EVENT LEDGER

                try:

                    existing_event = get_whatsapp_processed_event(
                        message_id
                    )

                    if existing_event:

                        await handle_existing_event(
                            sender_id,
                            message_id,
                            saved_id,
                            existing_event
                        )

                        continue

                    # 5. PROCESS BUSINESS OPERATION

                    reply = await process_incoming_text(
                        sender_id,
                        message_text,
                        source_message_id=message_id
                    )

                    # 6. PREPARE EVENT DETAILS

                    state, conversation_data = get_conversation_data(
                        sender_id
                    )

                    quotation_id = conversation_data.get(
                        "quotation_id"
                    )

                    recovered_quotation = (
                        get_quotation_by_source_message_id(
                            message_id,
                            source_channel="whatsapp"
                        )
                    )

                    if recovered_quotation:
                        quotation_id = recovered_quotation["id"]

                    action = "MESSAGE"

                    if message_text.strip().lower() in (
                        "cancel",
                        "cancelquote",
                        "/cancelquote"
                    ):

                        action = "CANCEL"

                    elif (
                        state == "COMPLETING_QUOTE"
                        or "QUOTATION COMPLETED SUCCESSFULLY" in reply
                    ):

                        action = "COMPLETION"

                    elif quotation_id is not None:

                        action = "QUOTATION"

                    # 7. SAVE EVENT BEFORE MARKING PROCESSED

                    event = save_whatsapp_processed_event(
                        provider_message_id=message_id,
                        sender_id=sender_id,
                        action=action,
                        response_text=reply,
                        quotation_id=quotation_id
                    )

                    # 8. MARK MESSAGE PROCESSED

                    marked = mark_message_processed(saved_id)

                    if not marked:

                        raise RuntimeError(
                            "Could not mark WhatsApp message as processed."
                        )

                    # 9. CLEAN UP COMPLETED CONVERSATION

                    state, conversation_data = get_conversation_data(
                        sender_id
                    )

                    if conversation_data.get("completion_finished"):
                        reset_whatsapp_conversation(sender_id)

                except Exception as error:

                    logger.exception(
                        "WhatsApp message processing failed. "
                        "Sender=%s MessageID=%s",
                        sender_id,
                        message_id
                    )

                    try:

                        mark_message_failed(
                            saved_id,
                            str(error)
                        )

                    except Exception:

                        logger.exception(
                            "Could not mark WhatsApp message as failed. "
                            "MessageID=%s",
                            message_id
                        )

                    raise RuntimeError(
                        "WhatsApp message processing failed."
                    ) from error

                # 10. SEND REPLY AFTER BUSINESS RESULT IS DURABLE

                try:

                    await reply_to_sender(
                        sender_id,
                        event["response_text"]
                    )

                except Exception as error:

                    logger.exception(
                        "WhatsApp reply delivery failed. "
                        "Sender=%s MessageID=%s",
                        sender_id,
                        message_id
                    )

                    try:

                        mark_message_failed(
                            saved_id,
                            "Reply delivery failed: " + str(error)
                        )

                    except Exception:

                        logger.exception(
                            "Could not mark failed reply for retry. "
                            "MessageID=%s",
                            message_id
                        )

                    raise RuntimeError(
                        "WhatsApp reply delivery failed."
                    ) from error

            # ====================================================
            # DELIVERY STATUS EVENTS
            # ====================================================

            for status in value.get("statuses", []):

                delivery_status = status.get("status")

                if delivery_status == "failed":

                    logger.error(
                        "WHATSAPP DELIVERY FAILED | "
                        "Message ID: %s | "
                        "Recipient: %s | "
                        "Errors: %s",
                        status.get("id"),
                        status.get("recipient_id"),
                        json.dumps(
                            status.get("errors", []),
                            ensure_ascii=False
                        )
                    )

                else:

                    logger.info(
                        "WhatsApp delivery status received: %s | "
                        "Message ID: %s | Recipient: %s",
                        delivery_status,
                        status.get("id"),
                        status.get("recipient_id")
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

    try:

        return await process_webhook_payload(payload)

    except Exception as error:

        logger.exception("WhatsApp webhook processing failed.")

        raise HTTPException(
            status_code=500,
            detail="Webhook processing failed. Retry may be attempted."
        ) from error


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
