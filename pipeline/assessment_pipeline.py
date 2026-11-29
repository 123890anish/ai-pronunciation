"""
Stage 3 & Orchestrator: Assessment Pipeline.
Coordinates audio processing, speech-to-text, grammar correction, feedback generation,
scoring, and database persistence.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from audio.detector import detect_audio_presence
from configure import get_config
from hardware.state import led_state
from llm.correction import correct_sentence
from llm.feedback import generate_feedback
from llm.scoring import (
    calculate_overall_score,
    compute_grammar_score,
    evaluate_scores_with_llm,
)
from pipeline.audio_pipeline import process_incoming_audio
from pipeline.transcription_pipeline import run_transcription_pipeline

logger = logging.getLogger("pronunciation_assessment.pipeline.assessment")


@dataclass
class AssessmentOutput:
    success: bool
    status: str  # 'COMPLETED' | 'FAILED' | 'PENDING' | 'PROCESSING'
    assessment_id: int | None = None
    original_transcript: str = ""
    corrected_sentence: str = ""
    feedback: str = ""
    grammar_score: float | None = None
    pronunciation_score: float | None = None
    fluency_score: float | None = None
    overall_score: float | None = None
    audio_url: str | None = None
    error_message: str | None = None
    processing_duration: float = 0.0
    pronunciation_notice: str | None = None
    fluency_notice: str | None = None
    audio_detected: bool | None = None


def run_assessment(
    user: Any,
    uploaded_audio: BinaryIO | Any,
    original_filename: str | None = None,
    content_type: str | None = None,
    stt_provider: str | None = None,
    grammar_provider: str | None = None,
) -> AssessmentOutput:
    """
    Main End-to-End Workflow Execution:
    1. Validate audio and store recording securely.
    2. Initialize database record with PENDING / PROCESSING status.
    3. Transcribe audio via STT.
    4. Correct grammar and extract LLM scores.
    5. Generate pedagogical feedback.
    6. Compute weighted overall score.
    7. Persist final results and return structured output.
    """
    start_time = time.time()
    filename = original_filename or getattr(uploaded_audio, "name", "recording.wav")
    user_id = getattr(user, "id", "anonymous")

    from assessments.models import Assessment

    record = Assessment.objects.create(
        user=user,
        status="PENDING",
    )

    try:
        record.status = "PROCESSING"
        record.save(update_fields=["status"])

        # Stage 1: Audio processing
        audio_res = process_incoming_audio(
            file_obj=uploaded_audio,
            user_id=user_id,
            filename=filename,
            content_type=content_type,
        )

        if not audio_res.is_valid or not audio_res.saved_path:
            led_state.set_audio_detected(False, source="audio_invalid")
            error_msg = audio_res.error_message or "Audio file validation failed."
            record.status = "FAILED"
            record.error_message = error_msg
            record.save()
            return AssessmentOutput(
                success=False,
                status="FAILED",
                assessment_id=record.id,
                error_message=error_msg,
                processing_duration=round(time.time() - start_time, 2),
                audio_detected=False,
            )

        config = get_config()
        media_root = Path(config.audio.media_root).resolve()
        rel_media_path = str(audio_res.saved_path.relative_to(media_root))
        record.audio_file.name = rel_media_path
        record.save(update_fields=["audio_file"])

        # Local API-key-independent audio presence check -> drives Relay/LED state
        transcription_target = audio_res.normalized_path or audio_res.saved_path
        local_detection = detect_audio_presence(transcription_target)
        led_state.set_audio_detected(
            local_detection.audio_detected, source="local_audio"
        )

        # Stage 2: Transcription
        stt_res = run_transcription_pipeline(
            audio_path=transcription_target,
            language=config.app.language,
            provider=stt_provider,
        )

        if not stt_res.success or not stt_res.transcript:
            stt_err_lower = (stt_res.error_message or "").lower()
            is_empty_speech = any(
                token in stt_err_lower
                for token in ("no audible speech", "too quiet", "no speech")
            )
            if is_empty_speech and not local_detection.audio_detected:
                audio_detected = False
                led_state.set_audio_detected(False, source="no_audio")
            else:
                # Preserve local energy detection when STT fails (e.g., invalid/expired API key)
                audio_detected = local_detection.audio_detected
                led_state.set_audio_detected(
                    audio_detected, source="local_audio_fallback"
                )

            base_error = (
                stt_res.error_message
                or "Speech recognition could not detect any audible speech."
            )
            hw_note = (
                "Local audio sensor: audio detected (Green LED / Relay 1 ON)."
                if audio_detected
                else "Local audio sensor: no audio detected (Red LED / Relay 2 ON)."
            )
            error_msg = f"{base_error} {hw_note}"
            record.status = "FAILED"
            record.error_message = error_msg
            record.save(update_fields=["status", "error_message"])
            return AssessmentOutput(
                success=False,
                status="FAILED",
                assessment_id=record.id,
                error_message=error_msg,
                processing_duration=round(time.time() - start_time, 2),
                audio_detected=audio_detected,
            )

        led_state.set_audio_detected(True, source="stt_success")

        original_transcript = stt_res.transcript
        record.original_transcript = original_transcript

        # Stage 3: Grammar Correction & Feedback
        correction_res = correct_sentence(
            text=original_transcript,
            provider=grammar_provider,
        )
        corrected_sentence = correction_res.get("corrected", original_transcript)
        record.corrected_sentence = corrected_sentence

        feedback_text = generate_feedback(
            original=original_transcript,
            corrected=corrected_sentence,
        )
        record.feedback = feedback_text

        # Stage 4: Scoring (reuse LLM scores from correction_res; fallback if missing)
        grammar_score = correction_res.get("grammar_score")
        pronunciation_score = correction_res.get("pronunciation_score")
        fluency_score = correction_res.get("fluency_score")

        if (
            grammar_score is not None
            or pronunciation_score is not None
            or fluency_score is not None
        ):
            if grammar_score is None:
                grammar_score = compute_grammar_score(
                    original_transcript, corrected_sentence
                )
            scoring_res = calculate_overall_score(
                grammar_score=grammar_score,
                pronunciation_score=pronunciation_score,
                fluency_score=fluency_score,
            )
        else:
            scoring_res = evaluate_scores_with_llm(
                original=original_transcript,
                corrected=corrected_sentence,
            )

        record.grammar_score = scoring_res["grammar_score"]
        record.pronunciation_score = scoring_res["pronunciation_score"]
        record.fluency_score = scoring_res["fluency_score"]
        record.overall_score = scoring_res["overall_score"]

        # Finalize status & duration
        total_duration = round(time.time() - start_time, 2)
        record.status = "COMPLETED"
        record.processing_duration = total_duration
        record.error_message = ""
        record.save()

        return AssessmentOutput(
            success=True,
            status="COMPLETED",
            assessment_id=record.id,
            original_transcript=original_transcript,
            corrected_sentence=corrected_sentence,
            feedback=feedback_text,
            grammar_score=scoring_res["grammar_score"],
            pronunciation_score=scoring_res["pronunciation_score"],
            fluency_score=scoring_res["fluency_score"],
            overall_score=scoring_res["overall_score"],
            audio_url=record.audio_file.url if record.audio_file else None,
            processing_duration=total_duration,
            pronunciation_notice=scoring_res["pronunciation_notice"],
            fluency_notice=scoring_res["fluency_notice"],
            audio_detected=True,
        )

    except Exception:
        logger.exception("Unhandled exception during assessment pipeline")
        record.status = "FAILED"
        record.error_message = (
            "Assessment processing failed unexpectedly. Please try again later."
        )
        record.processing_duration = round(time.time() - start_time, 2)
        record.save()

        return AssessmentOutput(
            success=False,
            status="FAILED",
            assessment_id=record.id,
            error_message=record.error_message,
            processing_duration=record.processing_duration,
        )
