"""Strict-JSON Gemini extractor for /newquote job descriptions.

AI reads unstructured job text/transcripts ONLY. It must NEVER compute
prices, costs, margins, or invent missing quantities/hours.
Missing fields MUST be returned as ``null`` (``None``).
"""

from decimal import Decimal, InvalidOperation
import json
import os

from google import genai
from google.genai import types

GEMINI_EXTRACTOR_MODEL = "gemini-3.5-flash-lite"

JOB_EXTRACTION_KEYS = (
    "material",
    "quantity_kg",
    "quantity_pieces",
    "unit_weight_kg",
    "size_or_specs",
    "hours_estimate",
    "deadline",
)

CORE_EXTRACTION_KEYS = (
    "material",
    "quantity_kg",
    "size_or_specs",
    "hours_estimate",
    "deadline",
)

JOB_EXTRACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(CORE_EXTRACTION_KEYS),
    "properties": {
        "material": {"type": ["string", "null"]},
        "quantity_kg": {"type": ["number", "null"]},
        "quantity_pieces": {"type": ["number", "null"]},
        "unit_weight_kg": {"type": ["number", "null"]},
        "size_or_specs": {"type": ["string", "null"]},
        "hours_estimate": {"type": ["number", "null"]},
        "deadline": {"type": ["string", "null"]},
    },
}

FIELD_LABELS = {
    "material": "Material",
    "quantity_kg": "Quantity (kg)",
    "quantity_pieces": "Quantity (pieces)",
    "unit_weight_kg": "Unit Weight (kg/piece)",
    "size_or_specs": "Size / Specifications",
    "hours_estimate": "Estimated Hours",
    "deadline": "Deadline",
}


def _strip_json_fences(raw_text):
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def _parse_optional_str(value, field_name):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Field '{field_name}' must be string or null.")
    cleaned = value.strip()
    return cleaned if cleaned else None


def _parse_optional_decimal(value, field_name, *, allow_zero=False):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Field '{field_name}' cannot be boolean.")
    if isinstance(value, (list, dict)):
        raise ValueError(f"Field '{field_name}' must be numeric or null.")
    if isinstance(value, float):
        raise ValueError(f"Field '{field_name}' must be parsed as Decimal, not float.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Field '{field_name}' must be numeric or null.") from exc
    if not dec.is_finite():
        raise ValueError(f"Field '{field_name}' must be finite.")
    if allow_zero:
        if dec < Decimal("0"):
            raise ValueError(f"Field '{field_name}' cannot be negative.")
    else:
        if dec <= Decimal("0"):
            raise ValueError(f"Field '{field_name}' must be greater than zero.")
    return dec


def validate_job_extraction(payload):
    """Validate extracted job JSON strictly against the extraction schema."""

    if not isinstance(payload, dict):
        raise ValueError("Extracted output must be a JSON object.")

    keys = set(payload.keys())
    required = set(CORE_EXTRACTION_KEYS)
    allowed = set(JOB_EXTRACTION_KEYS)
    missing_keys = required - keys
    extra_keys = keys - allowed
    if missing_keys:
        raise ValueError(
            f"Missing required schema keys: {', '.join(sorted(missing_keys))}"
        )
    if extra_keys:
        raise ValueError(
            f"Unexpected schema keys: {', '.join(sorted(extra_keys))}"
        )

    return {
        "material": _parse_optional_str(payload["material"], "material"),
        "quantity_kg": _parse_optional_decimal(
            payload["quantity_kg"], "quantity_kg", allow_zero=False
        ),
        "quantity_pieces": _parse_optional_decimal(
            payload.get("quantity_pieces"), "quantity_pieces", allow_zero=False
        ),
        "unit_weight_kg": _parse_optional_decimal(
            payload.get("unit_weight_kg"), "unit_weight_kg", allow_zero=False
        ),
        "size_or_specs": _parse_optional_str(
            payload["size_or_specs"], "size_or_specs"
        ),
        "hours_estimate": _parse_optional_decimal(
            payload["hours_estimate"], "hours_estimate", allow_zero=True
        ),
        "deadline": _parse_optional_str(payload["deadline"], "deadline"),
    }


def _default_gemini_call(prompt):
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not configured.")
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=60000),
    )
    response = client.models.generate_content(
        model=GEMINI_EXTRACTOR_MODEL,
        contents=[prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.0,
        ),
    )
    return (response.text or "").strip()


def _build_extraction_prompt(description_text, retry_error=None):
    base = (
        "Extract customer manufacturing job details from the text below.\n"
        "Return ONLY valid JSON with EXACTLY these 7 keys:\n"
        '  "material": string or null,\n'
        '  "quantity_kg": number in kg (only if total kg is explicitly stated) or null,\n'
        '  "quantity_pieces": number of pieces (if stated) or null,\n'
        '  "unit_weight_kg": weight of one piece in kg (if stated) or null,\n'
        '  "size_or_specs": string or null,\n'
        '  "hours_estimate": number of labour/machine hours or null,\n'
        '  "deadline": string or null\n\n'
        "STRICT RULES:\n"
        "- Do NOT calculate prices, costs, margins, or total weight.\n"
        "- Do NOT multiply quantity_pieces by unit_weight_kg; extract only what is explicitly stated.\n"
        "- Do NOT guess, assume, or invent missing quantities, unit weights, hours, or deadlines.\n"
        "- If any field is not explicitly stated, set its value to null.\n\n"
        f"Job description:\n{description_text}"
    )
    if retry_error:
        base += (
            "\n\nYour previous response was malformed ("
            f"{retry_error}). Return strictly a single JSON object containing only "
            "the 7 keys above and nothing else."
        )
    return base


def extract_job_details(description_text, *, gemini_call=None):
    """Extract job fields using Gemini strict JSON, retrying once on malformed output.

    On a second failure (or missing API key / client error), falls back cleanly
    to manual entry without inventing any field values.
    """

    cleaned_input = (description_text or "").strip()
    if not cleaned_input:
        raise ValueError("Job description text cannot be empty.")

    caller = gemini_call or _default_gemini_call
    last_error = None
    attempts = 0

    for attempt in (1, 2):
        attempts = attempt
        prompt = _build_extraction_prompt(
            cleaned_input,
            retry_error=last_error if attempt == 2 else None,
        )
        try:
            raw_output = caller(prompt)
            cleaned_json = _strip_json_fences(raw_output)
            if not cleaned_json:
                raise ValueError("Empty response from Gemini extractor.")
            parsed = json.loads(
                cleaned_json,
                parse_float=Decimal,
                parse_int=Decimal,
            )
            fields = validate_job_extraction(parsed)
            missing_fields = [
                key for key in JOB_EXTRACTION_KEYS if fields.get(key) is None
            ]
            return {
                "success": True,
                "fallback_to_manual": False,
                "attempts": attempts,
                "fields": fields,
                "missing_fields": missing_fields,
                "error": None,
            }
        except Exception as exc:
            last_error = str(exc)

    return {
        "success": False,
        "fallback_to_manual": True,
        "attempts": attempts,
        "fields": {key: None for key in JOB_EXTRACTION_KEYS},
        "missing_fields": list(JOB_EXTRACTION_KEYS),
        "error": last_error,
    }


def format_extracted_job_confirmation(fields):
    """Format extracted job fields clearly for owner confirmation prior to calculation."""

    lines = ["EXTRACTED JOB DETAILS (Verify before calculation)", ""]
    for key in JOB_EXTRACTION_KEYS:
        val = fields.get(key)
        display = str(val) if val is not None else "Missing (null — will ask)"
        lines.append(f"- {FIELD_LABELS[key]}: {display}")

    missing_required = []
    if fields.get("material") is None:
        missing_required.append(FIELD_LABELS["material"])
    if fields.get("quantity_kg") is None:
        if fields.get("quantity_pieces") is not None and fields.get("unit_weight_kg") is None:
            missing_required.append(FIELD_LABELS["unit_weight_kg"])
        elif fields.get("quantity_pieces") is None:
            missing_required.append(FIELD_LABELS["quantity_kg"])
    if fields.get("hours_estimate") is None:
        missing_required.append(FIELD_LABELS["hours_estimate"])

    lines.append("")
    if (
        fields.get("quantity_kg") is None
        and fields.get("quantity_pieces") is not None
        and fields.get("unit_weight_kg") is not None
    ):
        lines.append(
            "Note: Total weight (kg) will be derived deterministically as "
            f"{fields['quantity_pieces']} x {fields['unit_weight_kg']} kg on confirmation."
        )
    if missing_required:
        lines.append(
            "Missing required fields for cost calculation: "
            + ", ".join(missing_required)
        )
        lines.append(
            "Reply with the missing value(s), e.g. 'hours=8' or send step-by-step values, "
            "or /cancelnewquote to cancel."
        )
    else:
        lines.append(
            "Reply CONFIRM to look up landed material cost and calculate, "
            "or edit any field (e.g. 'quantity=120' or 'hours=10'), or /cancelnewquote."
        )
    return "\n".join(lines)
