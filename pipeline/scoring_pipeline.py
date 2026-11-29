"""
Stage 4: Scoring Pipeline.
Calculates transparent scores and enforces scoring integrity.
"""

from __future__ import annotations

from dataclasses import dataclass

from configure import get_config
from llm.scoring import (
    calculate_overall_score,
    compute_grammar_score,
    evaluate_scores_with_llm,
)


@dataclass
class ScoreResult:
    grammar_score: float | None
    pronunciation_score: float | None
    fluency_score: float | None
    overall_score: float | None
    is_grammar_only: bool
    available_metrics: list[str]
    pronunciation_notice: str | None
    fluency_notice: str | None


def _clamp(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


def run_scoring_pipeline(
    original_transcript: str,
    corrected_sentence: str,
    raw_grammar_score: float | None = None,
    raw_pronunciation_score: float | None = None,
    raw_fluency_score: float | None = None,
) -> ScoreResult:
    """
    Stage 4 Execution:
    - Reuses LLM scores passed from correction_res when available.
    - Otherwise evaluates grammar, pronunciation, and fluency via LLM (with deterministic fallback).
    - Produces a transparent, weighted overall score using configure.yaml weights.
    """
    config = get_config()

    has_precomputed_scores = any(
        score is not None
        for score in (raw_grammar_score, raw_pronunciation_score, raw_fluency_score)
    )

    if has_precomputed_scores:
        grammar_score: float | None = None
        if config.assessment.grammar_correction_enabled:
            grammar_score = (
                _clamp(raw_grammar_score)
                if raw_grammar_score is not None
                else compute_grammar_score(original_transcript, corrected_sentence)
            )

        pronunciation_score = (
            _clamp(raw_pronunciation_score)
            if config.assessment.pronunciation_scoring_enabled
            and raw_pronunciation_score is not None
            else None
        )

        fluency_score = (
            _clamp(raw_fluency_score)
            if config.assessment.fluency_scoring_enabled
            and raw_fluency_score is not None
            else None
        )

        score_data = calculate_overall_score(
            grammar_score=grammar_score,
            pronunciation_score=pronunciation_score,
            fluency_score=fluency_score,
        )
    else:
        score_data = evaluate_scores_with_llm(
            original=original_transcript,
            corrected=corrected_sentence,
        )

    return ScoreResult(
        grammar_score=score_data["grammar_score"],
        pronunciation_score=score_data["pronunciation_score"],
        fluency_score=score_data["fluency_score"],
        overall_score=score_data["overall_score"],
        is_grammar_only=score_data["is_grammar_only"],
        available_metrics=score_data["available_metrics"],
        pronunciation_notice=score_data["pronunciation_notice"],
        fluency_notice=score_data["fluency_notice"],
    )
