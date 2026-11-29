"""
Grammar Correction Engine.
Supports Google Gemini, Ollama LLM, HuggingFace T5-base-grammar-correction, and heuristic fallbacks.
"""

from __future__ import annotations

import json
import logging
import re
from importlib import import_module
from typing import Any

from common import normalize_text, strip_punctuation_lower
from configure import get_config
from llm.exceptions import GrammarCorrectionError
from llm.model import query_llm
from llm.prompts import PROMPT_GRAMMAR_CORRECTION, SYSTEM_PROMPT_ENGLISH_TUTOR

logger = logging.getLogger("pronunciation_assessment.llm.correction")

_T5_PIPELINE = None


def _clamp_score(value: Any) -> float | None:
    """Safely convert a score to a float between 0.0 and 100.0."""
    if value is None:
        return None
    try:
        return round(max(0.0, min(100.0, float(value))), 1)
    except (TypeError, ValueError):
        return None


def _load_t5_pipeline():
    """Lazily load T5 grammar correction pipeline if requested."""
    global _T5_PIPELINE
    if _T5_PIPELINE is not None:
        return _T5_PIPELINE
    try:
        transformers = import_module("transformers")
        logger.info(
            "Initializing HuggingFace T5 grammar correction model (vennify/t5-base-grammar-correction)..."
        )
        _T5_PIPELINE = transformers.pipeline(
            "text2text-generation",
            model="vennify/t5-base-grammar-correction",
            tokenizer="vennify/t5-base-grammar-correction",
        )
        return _T5_PIPELINE
    except Exception as exc:
        logger.warning(
            "Could not load T5 model: %s. Falling back to LLM or rules.", exc
        )
        return None


def _correct_with_t5(text: str) -> tuple[str, str]:
    """Correct sentence using T5 pipeline."""
    pipe = _load_t5_pipeline()
    if pipe is None:
        raise GrammarCorrectionError(
            "T5 pipeline is unavailable or dependencies are not installed."
        )

    prompt_input = f"grammar: {text}"
    results = pipe(prompt_input, max_length=128, clean_up_tokenization_spaces=True)
    if results and isinstance(results, list):
        corrected = results[0].get("generated_text", "").strip() or text
        explanation = "Sentence revised using T5 neural grammar correction model."
        return corrected, explanation
    return text, "Sentence verified as standard."


def _parse_json_from_llm_response(raw_text: str) -> dict[str, Any] | None:
    """Attempt to parse structured JSON from model response."""
    try:
        data = json.loads(raw_text)
        return data if isinstance(data, dict) else None
    except Exception:
        pass

    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            return data if isinstance(data, dict) else None
        except Exception:
            pass

    return None


def _correct_with_llm(text: str) -> dict[str, Any]:
    """Correct sentence and extract scores using the configured LLM."""
    prompt = PROMPT_GRAMMAR_CORRECTION.format(text=text)
    raw_response = query_llm(
        prompt=prompt,
        system=SYSTEM_PROMPT_ENGLISH_TUTOR,
        temperature=0.1,
    )

    parsed = _parse_json_from_llm_response(raw_response)
    if parsed and "corrected" in parsed:
        corrected = normalize_text(parsed.get("corrected", text))
        return {
            "corrected": corrected,
            "explanation": parsed.get("explanation", "Grammar corrected by LLM tutor."),
            "changed": bool(
                parsed.get(
                    "changed",
                    strip_punctuation_lower(text) != strip_punctuation_lower(corrected),
                )
            ),
            "grammar_score": _clamp_score(parsed.get("grammar_score")),
            "pronunciation_score": _clamp_score(parsed.get("pronunciation_score")),
            "fluency_score": _clamp_score(parsed.get("fluency_score")),
            "overall_score": _clamp_score(parsed.get("overall_score")),
        }

    cleaned = normalize_text(raw_response.strip().replace('"', "")) or text
    return {
        "corrected": cleaned,
        "explanation": "Grammar corrected by LLM tutor.",
        "changed": strip_punctuation_lower(text) != strip_punctuation_lower(cleaned),
        "grammar_score": None,
        "pronunciation_score": None,
        "fluency_score": None,
        "overall_score": None,
    }


def _correct_rule_based(text: str) -> tuple[str, str]:
    """Lightweight heuristic fallback when LLM/T5 providers are unavailable."""
    corrected = normalize_text(text)
    if not corrected:
        return "", "Empty input."

    corrected = corrected[0].upper() + corrected[1:]
    if corrected[-1] not in ".!?":
        corrected += "."

    corrected = re.sub(r"\bi\b", "I", corrected)

    if corrected == text:
        return corrected, "Basic punctuation and capitalization look good."
    return corrected, "Applied basic capitalization and punctuation fixes."


def correct_sentence(text: str, provider: str | None = None) -> dict[str, Any]:
    """
    Main entry point for grammar correction.
    Returns a dictionary containing the corrected sentence, explanation, and LLM scores.
    """
    normalized = normalize_text(text)
    active_provider = (provider or get_config().assessment.grammar_provider).lower()

    if not normalized:
        return {
            "original": "",
            "corrected": "",
            "explanation": "No speech detected to correct.",
            "changed": False,
            "grammar_score": None,
            "pronunciation_score": None,
            "fluency_score": None,
            "overall_score": None,
            "provider": active_provider,
        }

    if active_provider == "t5":
        try:
            corrected, explanation = _correct_with_t5(normalized)
        except Exception:
            logger.exception("T5 grammar correction failed; falling back to rules.")
            corrected, explanation = _correct_rule_based(normalized)
    elif active_provider == "rule_based":
        corrected, explanation = _correct_rule_based(normalized)
    else:
        try:
            llm_res = _correct_with_llm(normalized)
            return {
                "original": normalized,
                "provider": active_provider,
                **llm_res,
            }
        except Exception:
            logger.exception(
                "LLM grammar correction (%s) failed; falling back to rules.",
                active_provider,
            )
            corrected, explanation = _correct_rule_based(normalized)

    return {
        "original": normalized,
        "corrected": corrected,
        "explanation": explanation,
        "changed": strip_punctuation_lower(normalized)
        != strip_punctuation_lower(corrected),
        "grammar_score": None,
        "pronunciation_score": None,
        "fluency_score": None,
        "overall_score": None,
        "provider": active_provider,
    }
