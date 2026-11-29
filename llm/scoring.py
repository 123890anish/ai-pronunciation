"""
Assessment Scoring Engine.
Evaluates grammar, pronunciation, and fluency via LLM system prompt,
with deterministic Levenshtein fallback and weighted overall scoring.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from common import calculate_word_similarity, normalize_text, strip_punctuation_lower
from configure import get_config
from llm.model import query_llm
from llm.prompts import PROMPT_STRUCTURED_SCORING, SYSTEM_PROMPT_ENGLISH_TUTOR

logger = logging.getLogger("pronunciation_assessment.llm.scoring")


def _clamp_score(value: Any) -> float | None:
    """Safely convert a score to a float between 0.0 and 100.0."""
    if value is None:
        return None
    try:
        return round(max(0.0, min(100.0, float(value))), 1)
    except (TypeError, ValueError):
        return None


def _parse_json_response(raw_text: str) -> dict[str, Any] | None:
    """Extract and parse JSON from an LLM response."""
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


def compute_grammar_score(original: str, corrected: str) -> float:
    """
    Computes a deterministic grammar accuracy score between 0.0 and 100.0.
    Used as a fallback when LLM scoring is unavailable.
    """
    orig_norm = normalize_text(original)
    corr_norm = normalize_text(corrected)

    if not orig_norm and not corr_norm:
        return 100.0
    if not orig_norm:
        return 0.0

    if strip_punctuation_lower(orig_norm) == strip_punctuation_lower(corr_norm):
        return 100.0

    score = calculate_word_similarity(orig_norm, corr_norm)
    return max(0.0, min(100.0, round(score, 1)))


def calculate_overall_score(
    grammar_score: float | None,
    pronunciation_score: float | None = None,
    fluency_score: float | None = None,
) -> dict[str, Any]:
    """
    Computes weighted overall score ONLY from enabled, available metrics.
    Ensures missing metrics are NOT treated as 0 or 100, but marked as unavailable.
    """
    config = get_config()

    total_weight = 0.0
    accumulated_points = 0.0
    available_metrics: list[str] = []

    if config.assessment.grammar_correction_enabled and grammar_score is not None:
        weight = config.scoring.grammar_weight
        accumulated_points += grammar_score * weight
        total_weight += weight
        available_metrics.append("grammar")

    pronunciation_available = (
        config.assessment.pronunciation_scoring_enabled
        and pronunciation_score is not None
    )
    if pronunciation_available and pronunciation_score is not None:
        weight = config.scoring.pronunciation_weight
        accumulated_points += pronunciation_score * weight
        total_weight += weight
        available_metrics.append("pronunciation")

    fluency_available = (
        config.assessment.fluency_scoring_enabled and fluency_score is not None
    )
    if fluency_available and fluency_score is not None:
        weight = config.scoring.fluency_weight
        accumulated_points += fluency_score * weight
        total_weight += weight
        available_metrics.append("fluency")

    if total_weight > 0:
        overall = round(accumulated_points / total_weight, 1)
    else:
        overall = grammar_score if grammar_score is not None else 0.0

    pronunciation_notice = (
        None
        if pronunciation_available
        else "Pronunciation score unavailable — enable pronunciation_scoring_enabled in configure.yaml."
    )
    fluency_notice = (
        None
        if fluency_available
        else "Fluency score unavailable — enable fluency_scoring_enabled in configure.yaml."
    )

    return {
        "grammar_score": grammar_score,
        "pronunciation_score": pronunciation_score if pronunciation_available else None,
        "fluency_score": fluency_score if fluency_available else None,
        "overall_score": overall,
        "is_grammar_only": available_metrics == ["grammar"],
        "available_metrics": available_metrics,
        "pronunciation_notice": pronunciation_notice,
        "fluency_notice": fluency_notice,
    }


def evaluate_scores_with_llm(original: str, corrected: str) -> dict[str, Any]:
    """
    Evaluates grammar, pronunciation, and fluency scores via the LLM using
    SYSTEM_PROMPT_ENGLISH_TUTOR and PROMPT_STRUCTURED_SCORING, then computes
    the weighted overall score. Falls back to deterministic grammar scoring on failure.
    """
    orig_norm = normalize_text(original)
    corr_norm = normalize_text(corrected)

    grammar_score: float | None = None
    pronunciation_score: float | None = None
    fluency_score: float | None = None
    metadata: dict[str, Any] = {}

    try:
        prompt = PROMPT_STRUCTURED_SCORING.format(
            original=orig_norm,
            corrected=corr_norm,
        )
        raw_response = query_llm(
            prompt=prompt,
            system=SYSTEM_PROMPT_ENGLISH_TUTOR,
            temperature=0.1,
        )
        parsed = _parse_json_response(raw_response)

        if parsed:
            grammar_score = _clamp_score(parsed.get("grammar_score"))
            pronunciation_score = _clamp_score(parsed.get("pronunciation_score"))
            fluency_score = _clamp_score(parsed.get("fluency_score"))
            metadata = {
                "confidence": parsed.get("confidence"),
                "error_count": parsed.get("error_count"),
                "error_types": parsed.get("error_types", []),
                "summary": parsed.get("summary", ""),
            }
    except Exception:
        logger.exception(
            "LLM structured scoring failed; falling back to deterministic grammar score."
        )

    if grammar_score is None:
        grammar_score = compute_grammar_score(orig_norm, corr_norm)

    result = calculate_overall_score(
        grammar_score=grammar_score,
        pronunciation_score=pronunciation_score,
        fluency_score=fluency_score,
    )
    result["metadata"] = metadata
    return result
