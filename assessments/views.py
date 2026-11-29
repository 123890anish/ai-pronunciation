"""
Assessments Views.
Enforces user isolation, handles recording uploads, displays scoreboards, and renders history.
"""

import hmac
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from assessments.forms import AudioSubmissionForm
from assessments.models import Assessment
from assessments.services import get_dashboard_context, process_user_audio_assessment
from configure import get_config
from hardware.serial_bridge import (
    bridge,
    send_audio_state,
    send_not_recognized,
    send_recognized,
)
from hardware.state import button_state, led_state
from llm.model import check_ollama_health


@login_required
def dashboard_view(request):
    """Render personalized learning dashboard with statistics and scoreboard."""
    ctx = get_dashboard_context(request.user)
    return render(request, "dashboard/index.html", ctx)


@login_required
def record_view(request):
    """
    Audio recording and file upload page.
    Supports standard HTML multipart POST and AJAX submissions.
    """
    config = get_config()

    if request.method == "POST":
        form = AudioSubmissionForm(request.POST, request.FILES)
        if form.is_valid():
            audio_file = form.cleaned_data["audio_file"]
            result = process_user_audio_assessment(
                user=request.user,
                audio_file=audio_file,
                filename=audio_file.name,
                content_type=audio_file.content_type,
            )

            is_recognized = bool(
                result.success and (result.original_transcript or "").strip()
            )
            if is_recognized:
                send_recognized()
            else:
                send_not_recognized()

            is_ajax = (
                request.headers.get("x-requested-with") == "XMLHttpRequest"
                or request.content_type == "application/json"
            )
            if is_ajax:
                if result.success:
                    return JsonResponse(
                        {
                            "success": True,
                            "redirect_url": f"/assessments/{result.assessment_id}/result/",
                        }
                    )
                return JsonResponse(
                    {
                        "success": False,
                        "error": result.error_message or "Assessment failed.",
                    },
                    status=400,
                )

            if result.success:
                messages.success(request, "Audio processed and assessed successfully!")
            else:
                messages.error(
                    request, result.error_message or "Assessment processing failed."
                )

            if result.assessment_id:
                return redirect("assessment_result", pk=result.assessment_id)
            return redirect("assessment_record")

        send_not_recognized()
        errors = form.errors.as_text()
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": False, "error": errors}, status=400)
        messages.error(request, f"Upload error: {errors}")
    else:
        form = AudioSubmissionForm()

    ollama_health = check_ollama_health()
    return render(
        request,
        "assessments/record.html",
        {
            "form": form,
            "config": config,
            "ollama_health": ollama_health,
        },
    )


@login_required
def result_view(request, pk: int):
    """
    Display comprehensive assessment outcome with transcript, corrected sentence,
    pedagogical feedback, and transparent scoreboard.
    Strictly enforces user isolation: 404 if record belongs to someone else.
    """
    assessment = get_object_or_404(Assessment, pk=pk, user=request.user)
    config = get_config()

    pronunciation_notice = (
        None
        if config.assessment.pronunciation_scoring_enabled
        else "Pronunciation score unavailable — enable pronunciation_scoring_enabled in configure.yaml."
    )
    fluency_notice = (
        None
        if config.assessment.fluency_scoring_enabled
        else "Fluency score unavailable — enable fluency_scoring_enabled in configure.yaml."
    )

    return render(
        request,
        "assessments/result.html",
        {
            "assessment": assessment,
            "config": config,
            "pronunciation_notice": pronunciation_notice,
            "fluency_notice": fluency_notice,
        },
    )


@login_required
def history_view(request):
    """Display paginated chronological assessment history for the authenticated user."""
    user_assessments = Assessment.objects.filter(user=request.user).order_by(
        "-created_at"
    )
    paginator = Paginator(user_assessments, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "assessments/history.html",
        {
            "page_obj": page_obj,
            "total_count": paginator.count,
        },
    )


@login_required
def detail_view(request, pk: int):
    """Detail view for a historical assessment record."""
    assessment = get_object_or_404(Assessment, pk=pk, user=request.user)
    return render(
        request,
        "assessments/detail.html",
        {
            "assessment": assessment,
        },
    )


@login_required
@require_POST
def delete_assessment_view(request, pk: int):
    """Allow user to delete their own assessment and associated audio recording."""
    assessment = get_object_or_404(Assessment, pk=pk, user=request.user)
    assessment.delete()
    messages.success(request, "Assessment record and audio recording deleted.")
    return redirect("assessment_history")


@login_required
def api_system_health(request):
    """JSON API to check Ollama daemon status."""
    return JsonResponse(check_ollama_health())


def _is_valid_esp32_request(request) -> bool:
    configured_key = get_config().esp32_api_key
    supplied_key = request.headers.get("X-ESP32-API-Key", "")
    return bool(configured_key) and hmac.compare_digest(supplied_key, configured_key)


@require_GET
def api_esp32_sentence(request):
    """Return the newest completed corrected sentence for the ESP32 LCD."""
    if not _is_valid_esp32_request(request):
        return JsonResponse({"error": "ESP32 authentication failed."}, status=401)

    assessment = (
        Assessment.objects.filter(status="COMPLETED")
        .exclude(corrected_sentence="")
        .order_by("-updated_at")
        .first()
    )
    if assessment is None:
        return JsonResponse({"sentence": "", "assessment_id": None})

    return JsonResponse(
        {
            "sentence": assessment.corrected_sentence,
            "assessment_id": assessment.id,
            "updated_at": assessment.updated_at.isoformat(),
        }
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def api_hardware_button(request):
    """
    GET (authenticated browser): poll ESP32-S3 GPIO 4 pushbutton trigger state.
    POST (ESP32 serial bridge): record a pushbutton press or heartbeat event.
    """
    if request.method == "GET":
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Authentication required."}, status=401)
        snap = button_state.snapshot()
        return JsonResponse(
            {
                "seq": snap.seq,
                "connected": snap.connected,
                "pin": snap.pin,
                "port": snap.port,
                "last_press_at": snap.last_press_at,
                "led": led_state.to_dict(),
            }
        )

    if not _is_valid_esp32_request(request):
        return JsonResponse({"error": "ESP32 authentication failed."}, status=401)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"error": "JSON object expected."}, status=400)

    event = str(payload.get("event", "button_press")).strip().lower()
    if event not in (
        "trigger_mic",
        "button_press",
        "button_release",
        "ready",
        "heartbeat",
    ):
        return JsonResponse({"error": "Unsupported hardware event."}, status=400)

    try:
        pin = int(payload.get("pin", 4))
    except (TypeError, ValueError):
        pin = 4
    port = str(payload.get("port", "")).strip()

    snap = button_state.record_event(event=event, pin=pin, port=port)
    return JsonResponse(
        {
            "ok": True,
            "seq": snap.seq,
            "connected": snap.connected,
            "pin": snap.pin,
            "led": led_state.to_dict(),
        }
    )


@require_GET
def api_hardware_events(request):
    """
    Server-Sent Events (SSE) stream notifying the frontend immediately when
    ESP32-S3 sends TRIGGER_MIC on GPIO 4. Supports ?once=1 for testing.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    once = request.GET.get("once") == "1"

    def event_stream():
        initial = button_state.snapshot()
        last_seq = initial.seq
        last_connected = initial.connected
        status_payload = {
            "event": "status",
            "seq": initial.seq,
            "connected": initial.connected,
            "pin": initial.pin,
            "port": initial.port,
        }
        yield f"event: status\ndata: {json.dumps(status_payload)}\n\n"
        if once:
            return

        while True:
            snap = button_state.wait_for_change(last_seq, timeout=5.0)
            if snap.seq > last_seq:
                last_seq = snap.seq
                last_connected = snap.connected
                payload = {
                    "event": "TRIGGER_MIC",
                    "seq": snap.seq,
                    "pin": snap.pin,
                    "connected": snap.connected,
                    "port": snap.port,
                }
                yield f"event: trigger_mic\ndata: {json.dumps(payload)}\n\n"
            elif snap.connected != last_connected:
                last_connected = snap.connected
                payload = {
                    "event": "status",
                    "seq": snap.seq,
                    "connected": snap.connected,
                    "pin": snap.pin,
                    "port": snap.port,
                }
                yield f"event: status\ndata: {json.dumps(payload)}\n\n"
            else:
                yield ": keepalive\n\n"

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@require_http_methods(["GET", "POST"])
def api_hardware_led(request):
    """
    GET (authenticated browser or ESP32 bridge): read current LED state.
    POST (authenticated browser): update audio_detected -> Green (True, GPIO 6) or Red (False, GPIO 5).
    """
    is_authenticated_user = request.user.is_authenticated
    if request.method == "GET":
        if not (is_authenticated_user or _is_valid_esp32_request(request)):
            return JsonResponse({"error": "Authentication required."}, status=401)
        return JsonResponse(led_state.to_dict())

    if not is_authenticated_user:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    if not isinstance(payload, dict) or "audio_detected" not in payload:
        return JsonResponse(
            {"error": "JSON object with boolean 'audio_detected' is required."},
            status=400,
        )

    detected = bool(payload["audio_detected"])
    source = str(payload.get("source", "browser")).strip() or "browser"
    if source == "live_mic":
        # Live level while the browser is recording -> drive the physical Green/Red LED now
        send_audio_state(detected, source="live_mic")
    elif source == "manual_test" or payload.get("send_serial"):
        if detected:
            send_recognized()
        else:
            send_not_recognized()
    else:
        led_state.set_audio_detected(detected, source=source)
    return JsonResponse({"ok": True, **led_state.to_dict()})


@require_POST
def api_hardware_bridge(request):
    """Pause or resume the in-process serial bridge (used when switching to Web Serial)."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    action = str((payload or {}).get("action", "")).strip().lower()
    if action == "pause":
        bridge.pause()
    elif action == "resume":
        bridge.resume()
    else:
        return JsonResponse(
            {"error": "Invalid action (expected pause/resume)."}, status=400
        )

    return JsonResponse(
        {"ok": True, "action": action, "connected": bridge.is_connected()}
    )
