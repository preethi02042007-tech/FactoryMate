
import os
import json
from pathlib import Path
from google import genai
from google.genai import types

MODEL = "gemini-3.5-flash-lite"
IMAGE_PATH = Path("media/12.jpg")

def main():
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        print("ERROR: Gemini API key not loaded.")
        return

    if not IMAGE_PATH.exists():
        print(f"ERROR: Image not found: {IMAGE_PATH}")
        return

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=120000)
        )

        image_bytes = IMAGE_PATH.read_bytes()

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

        print("Reading quotation image...")

        response = client.models.generate_content(
            model=MODEL,
            contents=[
                prompt,
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type="image/jpeg"
                )
            ]
        )

        print("\n========== PHOTO QUOTATION RESULT ==========")
        print(response.text)
        print("============================================")

    except Exception as error:
        print("\nPHOTO TEST FAILED:")
        print(type(error).__name__, error)

if __name__ == "__main__":
    main()
