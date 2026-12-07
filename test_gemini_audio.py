
import os
from pathlib import Path
from google import genai
from google.genai import types

MODEL = "gemini-3.5-flash-lite"
AUDIO_PATH = Path("media/11.ogg")

def main():
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        print("ERROR: Gemini API key not loaded.")
        return

    if not AUDIO_PATH.exists():
        print(f"ERROR: Audio file not found: {AUDIO_PATH}")
        return

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=120000)
        )

        print("Uploading voice recording...")
        audio_file = client.files.upload(file=str(AUDIO_PATH))

        prompt = """
        Transcribe this recording exactly as spoken.

        This is an Indian manufacturing supplier quotation.
        Pay careful attention to material names, supplier names,
        quantities, units, and prices.

        Possible domain terms include:
        Mild Steel Sheet, MS Sheet, ABC Steel, kilograms,
        rupees per kilogram, GST and transport.

        Do not invent missing words or details.
        If a word is unclear, mark it as [unclear].
        Return only the transcript.
        """

        print("Transcribing with Gemini...")
        response = client.models.generate_content(
            model=MODEL,
            contents=[audio_file, prompt]
        )

        print("\n========== GEMINI TRANSCRIPT ==========")
        print(response.text)
        print("========================================")

    except Exception as error:
        print("\nGEMINI TEST FAILED:")
        print(type(error).__name__, error)


if __name__ == "__main__":
    main()
