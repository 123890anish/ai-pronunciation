#!/usr/bin/env python
"""
Standalone Google Gemini Connectivity and Audio Readiness Verification Script.
Run this script to verify that GOOGLE_API_KEY is valid and gemini-3.5-flash-lite responds.
Usage:
    python test_gemini_connectivity.py
"""

import io
import os
import sys
import time
import wave

try:
    from configure import get_config
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    from configure import get_config

try:
    from google import genai
    from google.genai import types
except ImportError:
    print("[FAILED] 'google-genai' is not installed.")
    print("Run: pip install google-genai")
    sys.exit(1)


def make_silent_wav_bytes(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    """Create a tiny valid in-memory WAV clip to verify audio input support."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # 16-bit PCM
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * int(sample_rate * duration_sec))
    return buf.getvalue()


def mask_key(key: str) -> str:
    if len(key) <= 10:
        return "***"
    return f"{key[:6]}...{key[-4:]}"


def main():
    print("=" * 60)
    print("PronunGrammar AI - Gemini API Connectivity & Verification Test")
    print("=" * 60)

    config = get_config()
    api_key = config.assessment.google_api_key or os.getenv("GOOGLE_API_KEY")
    stt_model = config.assessment.google_stt_model
    llm_model = config.llm.model

    if not api_key or "PASTE_YOUR" in api_key or "your-fresh" in api_key:
        print(
            "[FAILED] GOOGLE_API_KEY is missing or still set to a placeholder in .env."
        )
        sys.exit(1)

    print(f"API Key        : {mask_key(api_key)}")
    print(f"STT Model      : {stt_model}")
    print(f"Grammar Model  : {llm_model}")
    print("-" * 60)

    client = genai.Client(api_key=api_key)

    # Step 1: Text / Grammar LLM check
    print("Step 1: Testing text inference...")
    start_t = time.time()
    try:
        resp = client.models.generate_content(
            model=llm_model,
            contents="Reply with 'Hello from Gemini!' in 5 words or fewer.",
            config=types.GenerateContentConfig(temperature=0.1),
        )
        duration = round(time.time() - start_t, 2)
        print(
            f"[SUCCESS] Text model responded in {duration}s: {(resp.text or '').strip()}"
        )
    except Exception as exc:
        print(f"[FAILED] Text inference failed: {exc}")
        print("\nTroubleshooting tips:")
        print("  1. Check GOOGLE_API_KEY in .env (no quotes or extra spaces).")
        print("  2. Verify free-tier quota at https://aistudio.google.com/rate-limit")
        sys.exit(1)

    # Step 2: Audio input check
    print("-" * 60)
    print("Step 2: Testing inline audio input...")
    start_t = time.time()
    try:
        wav_bytes = make_silent_wav_bytes()
        resp = client.models.generate_content(
            model=stt_model,
            contents=[
                "If this audio is silent, reply with 'SILENT'.",
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
            ],
        )
        duration = round(time.time() - start_t, 2)
        print(
            f"[SUCCESS] Audio model responded in {duration}s: {(resp.text or '').strip()}"
        )
        print("=" * 60)
        print("Gemini API is properly configured and ready!")
        print("=" * 60)
    except Exception as exc:
        print(f"[FAILED] Audio inference failed: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
