/**
 * Audio Recording, Local Live Audio Detection, and Hardware Control Client Engine.
 * Manages MediaRecorder API, live Web Audio API RMS detection (API-key independent),
 * Web Serial bidirectional control for ESP32-S3 (pushbutton + 2 relay modules / 2 LEDs),
 * and multipart blob upload.
 */
document.addEventListener("DOMContentLoaded", () => {
    const recordToggleBtn = document.getElementById("recordToggleBtn");
    const recordIcon = document.getElementById("recordIcon");
    const timerDisplay = document.getElementById("timerDisplay");
    const recordingStatus = document.getElementById("recordingStatus");
    const audioPreviewSection = document.getElementById("audioPreviewSection");
    const audioPlayback = document.getElementById("audioPlayback");
    const discardBtn = document.getElementById("discardBtn");
    const submitRecordingBtn = document.getElementById("submitRecordingBtn");
    const recordedBlobInput = document.getElementById("recordedBlobInput");
    const recordedAudioForm = document.getElementById("recordedAudioForm");
    const uploadAudioForm = document.getElementById("uploadAudioForm");
    const micPermissionDenied = document.getElementById("micPermissionDenied");
    const processingIndicator = document.getElementById("processingIndicator");
    const hardwareStatusBadge = document.getElementById("hardwareStatusBadge");
    const connectSerialBtn = document.getElementById("connectSerialBtn");
    const relayGreenBadge = document.getElementById("relayGreenBadge");
    const relayRedBadge = document.getElementById("relayRedBadge");
    const testGreenBtn = document.getElementById("testGreenBtn");
    const testRedBtn = document.getElementById("testRedBtn");
    const micTabBtn = document.getElementById("mic-tab");

    const AUDIO_RMS_THRESHOLD = 0.015;
    const AUDIO_HOLD_MS = 600;
    const LED_RESEND_MS = 2000; // re-assert level so pulse-style firmware keeps the LED lit

    let mediaRecorder = null;
    let audioChunks = [];
    let recordInterval = null;
    let secondsElapsed = 0;
    let isRecording = false;
    let isStartingRecording = false;
    let audioBlob = null;
    let lastButtonSeq = null;
    let serialConnected = false;
    let serialWriter = null;
    let hardwareEventSource = null;
    const textEncoder = typeof TextEncoder !== "undefined" ? new TextEncoder() : null;

    // Web Audio API live level monitor
    let audioContext = null;
    let levelCheckInterval = null;
    let lastLiveAudioState = null;
    let lastLoudAt = 0;
    let lastLedSentAt = 0;
    let hadAudioDuringRecording = false;
    let currentLedAudioDetected = null;
    let lastLedSeq = null;

    function getCsrfToken() {
        const tokenInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
        return tokenInput ? tokenInput.value : "";
    }

    function updateLedBadges(audioDetected) {
        if (audioDetected === null || audioDetected === undefined) {
            currentLedAudioDetected = null;
            if (relayGreenBadge) {
                relayGreenBadge.className = "badge bg-secondary-subtle text-secondary px-3 py-2 rounded-pill fw-medium";
                relayGreenBadge.innerHTML = '<i class="bi bi-circle me-1"></i> Green LED (GPIO 6): OFF';
            }
            if (relayRedBadge) {
                relayRedBadge.className = "badge bg-secondary-subtle text-secondary px-3 py-2 rounded-pill fw-medium";
                relayRedBadge.innerHTML = '<i class="bi bi-circle me-1"></i> Red LED (GPIO 5): OFF';
            }
            return;
        }

        currentLedAudioDetected = Boolean(audioDetected);
        if (relayGreenBadge) {
            if (currentLedAudioDetected) {
                relayGreenBadge.className = "badge bg-success text-white px-3 py-2 rounded-pill fw-medium";
                relayGreenBadge.innerHTML = '<i class="bi bi-circle-fill me-1"></i> Green LED (GPIO 6): ON (Recognized)';
            } else {
                relayGreenBadge.className = "badge bg-secondary-subtle text-secondary px-3 py-2 rounded-pill fw-medium";
                relayGreenBadge.innerHTML = '<i class="bi bi-circle me-1"></i> Green LED (GPIO 6): OFF';
            }
        }
        if (relayRedBadge) {
            if (!currentLedAudioDetected) {
                relayRedBadge.className = "badge bg-danger text-white px-3 py-2 rounded-pill fw-medium";
                relayRedBadge.innerHTML = '<i class="bi bi-circle-fill me-1"></i> Red LED (GPIO 5): ON (Not Recognized)';
            } else {
                relayRedBadge.className = "badge bg-secondary-subtle text-secondary px-3 py-2 rounded-pill fw-medium";
                relayRedBadge.innerHTML = '<i class="bi bi-circle me-1"></i> Red LED (GPIO 5): OFF';
            }
        }
    }

    async function writeLedToWebSerial(audioDetected) {
        if (!serialConnected || !serialWriter || !textEncoder) {
            return;
        }
        const detected = Boolean(audioDetected);
        const cmd = detected ? "RECOGNIZED\n" : "NOT_RECOGNIZED\n";
        try {
            await serialWriter.write(textEncoder.encode(cmd));
        } catch (err) {
            console.debug("Web Serial LED write failed:", err);
        }
    }

    async function pushLedState(audioDetected, source = "browser") {
        const detected = Boolean(audioDetected);
        updateLedBadges(detected);
        await writeLedToWebSerial(detected);

        try {
            const csrfToken = getCsrfToken();
            const headers = {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            };
            if (csrfToken) {
                headers["X-CSRFToken"] = csrfToken;
            }
            const resp = await fetch("/assessments/api/hardware/led/", {
                method: "POST",
                headers: headers,
                body: JSON.stringify({ audio_detected: detected, source: source }),
            });
            if (resp.ok) {
                const data = await resp.json();
                if (typeof data.seq === "number") {
                    lastLedSeq = data.seq;
                }
            }
        } catch (err) {
            console.debug("Failed to update hardware LED endpoint:", err);
        }
    }

    function stopLiveAudioMonitor() {
        if (levelCheckInterval) {
            clearInterval(levelCheckInterval);
            levelCheckInterval = null;
        }
        if (audioContext) {
            audioContext.close().catch(() => { });
            audioContext = null;
        }
    }

    function startLiveAudioMonitor(stream) {
        stopLiveAudioMonitor();
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) {
            return;
        }
        try {
            audioContext = new AudioCtx();
            // Recording started by the pushbutton has no user gesture -> context may be suspended
            if (audioContext.state === "suspended") {
                audioContext.resume().catch(() => { });
            }
            const source = audioContext.createMediaStreamSource(stream);
            const analyser = audioContext.createAnalyser();
            analyser.fftSize = 1024;
            source.connect(analyser);

            const samples = new Float32Array(analyser.fftSize);
            lastLiveAudioState = false;
            lastLoudAt = 0;
            hadAudioDuringRecording = false;
            updateLedBadges(null);
            // Recording armed, nothing heard yet -> Red LED on the hardware
            lastLedSentAt = Date.now();
            pushLedState(false, "live_mic");

            levelCheckInterval = setInterval(() => {
                if (!isRecording) {
                    return;
                }
                analyser.getFloatTimeDomainData(samples);
                let sumSquares = 0;
                for (let i = 0; i < samples.length; i++) {
                    sumSquares += samples[i] * samples[i];
                }
                const rms = Math.sqrt(sumSquares / samples.length);
                const now = Date.now();

                if (rms >= AUDIO_RMS_THRESHOLD) {
                    lastLoudAt = now;
                    hadAudioDuringRecording = true;
                }

                const detectedNow = lastLoudAt > 0 && (now - lastLoudAt) < AUDIO_HOLD_MS;
                if (detectedNow !== lastLiveAudioState) {
                    lastLiveAudioState = detectedNow;
                    lastLedSentAt = now;
                    pushLedState(detectedNow, "live_mic");
                } else if (now - lastLedSentAt >= LED_RESEND_MS) {
                    lastLedSentAt = now;
                    pushLedState(detectedNow, "live_mic");
                }
            }, 100);
        } catch (err) {
            console.debug("Web Audio live monitor unavailable:", err);
        }
    }

    // Detect browser-supported MIME type
    function getSupportedMimeType() {
        const types = [
            "audio/webm;codecs=opus",
            "audio/webm",
            "audio/mp4",
            "audio/ogg;codecs=opus",
            "audio/wav",
        ];
        for (const t of types) {
            if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t)) {
                return t;
            }
        }
        return "audio/webm";
    }

    function formatTime(totalSeconds) {
        const mins = Math.floor(totalSeconds / 60);
        const secs = totalSeconds % 60;
        return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }

    async function startRecording() {
        if (isRecording || isStartingRecording) {
            return;
        }
        isStartingRecording = true;
        audioChunks = [];
        secondsElapsed = 0;
        timerDisplay.textContent = "00:00";

        try {
            if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
                throw new Error("Microphone API requires http://localhost:8000 or http://127.0.0.1:8000");
            }
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            const mimeType = getSupportedMimeType();
            mediaRecorder = new MediaRecorder(stream, { mimeType: mimeType });

            mediaRecorder.ondataavailable = (event) => {
                if (event.data && event.data.size > 0) {
                    audioChunks.push(event.data);
                }
            };

            mediaRecorder.onstop = () => {
                stopLiveAudioMonitor();
                stream.getTracks().forEach((track) => track.stop());

                const finalType = mediaRecorder.mimeType || "audio/webm";
                audioBlob = new Blob(audioChunks, { type: finalType });
                const audioUrl = URL.createObjectURL(audioBlob);

                audioPlayback.src = audioUrl;
                audioPreviewSection.classList.remove("d-none");
                submitRecordingBtn.classList.remove("d-none");
                recordingStatus.textContent = hadAudioDuringRecording
                    ? "Recording complete (audio detected). Submit below for assessment."
                    : "Recording complete (low/no audio detected). Submit or re-record below.";

                updateLedBadges(null);
            };

            mediaRecorder.start(250); // Slice chunks every 250ms
            isRecording = true;
            startLiveAudioMonitor(stream);

            // UI feedback
            recordToggleBtn.classList.remove("btn-outline-danger");
            recordToggleBtn.classList.add("btn-danger", "record-btn-pulse");
            recordIcon.className = "bi bi-stop-fill display-5";
            recordingStatus.textContent = "Recording in progress... Click again to finish.";
            micPermissionDenied.classList.add("d-none");

            // Timer interval
            recordInterval = setInterval(() => {
                secondsElapsed++;
                timerDisplay.textContent = formatTime(secondsElapsed);
                if (secondsElapsed >= 180) { // Max 3 minutes
                    stopRecording();
                }
            }, 1000);

        } catch (err) {
            console.error("Microphone access error:", err);
            micPermissionDenied.classList.remove("d-none");
            recordingStatus.textContent = `Could not access microphone (${err.message || err.name || "permission blocked"}).`;
            updateLedBadges(false);
        } finally {
            isStartingRecording = false;
        }
    }

    function stopRecording() {
        stopLiveAudioMonitor();
        if (mediaRecorder && mediaRecorder.state !== "inactive") {
            mediaRecorder.stop();
        }
        clearInterval(recordInterval);
        isRecording = false;

        recordToggleBtn.classList.remove("btn-danger", "record-btn-pulse");
        recordToggleBtn.classList.add("btn-outline-danger");
        recordIcon.className = "bi bi-mic-fill display-5";
    }

    function resetRecording() {
        stopRecording();
        audioChunks = [];
        audioBlob = null;
        hadAudioDuringRecording = false;
        secondsElapsed = 0;
        timerDisplay.textContent = "00:00";
        audioPlayback.src = "";
        audioPreviewSection.classList.add("d-none");
        submitRecordingBtn.classList.add("d-none");
        recordingStatus.textContent = "Click the microphone to start speaking";
        updateLedBadges(null);
    }

    function toggleRecording(source = "ui") {
        if (recordToggleBtn && recordToggleBtn.disabled) {
            return;
        }
        if (isStartingRecording) {
            return;
        }
        if (isRecording) {
            stopRecording();
        } else {
            if (micTabBtn && window.bootstrap && window.bootstrap.Tab) {
                window.bootstrap.Tab.getOrCreateInstance(micTabBtn).show();
            }
            audioPreviewSection.classList.add("d-none");
            submitRecordingBtn.classList.add("d-none");
            if (source === "hardware") {
                recordingStatus.textContent = "Pushbutton pressed (GPIO 4) — starting microphone...";
            }
            startRecording();
        }
    }

    if (recordToggleBtn) {
        recordToggleBtn.addEventListener("click", () => toggleRecording("ui"));
    }

    if (testGreenBtn) {
        testGreenBtn.addEventListener("click", () => pushLedState(true, "manual_test"));
    }
    if (testRedBtn) {
        testRedBtn.addEventListener("click", () => pushLedState(false, "manual_test"));
    }

    function updateHardwareBadge(connected, label) {
        if (!hardwareStatusBadge) {
            return;
        }
        if (connected) {
            hardwareStatusBadge.className = "badge bg-success-subtle text-success px-3 py-2 rounded-pill fw-medium";
            hardwareStatusBadge.innerHTML = `<i class="bi bi-cpu-fill me-1"></i> ${label}`;
        } else {
            hardwareStatusBadge.className = "badge bg-secondary-subtle text-secondary px-3 py-2 rounded-pill fw-medium";
            hardwareStatusBadge.innerHTML = `<i class="bi bi-cpu me-1"></i> ${label}`;
        }
    }

    function updateHardwareStatusFromData(data) {
        if (serialConnected) {
            return;
        }
        if (data.connected) {
            const portInfo = data.port ? ` on ${data.port}` : "";
            updateHardwareBadge(true, `ESP32-S3 Ready${portInfo} (GPIO ${data.pin || 4})`);
            if (connectSerialBtn && !connectSerialBtn.disabled) {
                connectSerialBtn.innerHTML = '<i class="bi bi-usb-plug me-1"></i> Switch to Browser USB';
            }
        } else {
            updateHardwareBadge(false, `ESP32-S3 Pushbutton (GPIO ${data.pin || 4}): Waiting for bridge`);
            if (connectSerialBtn && !connectSerialBtn.disabled) {
                connectSerialBtn.innerHTML = '<i class="bi bi-usb-plug me-1"></i> Connect ESP32 (USB)';
            }
        }
    }

    async function setBridgeState(action) {
        try {
            const csrfToken = getCsrfToken();
            const headers = {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            };
            if (csrfToken) {
                headers["X-CSRFToken"] = csrfToken;
            }
            const resp = await fetch("/assessments/api/hardware/bridge/", {
                method: "POST",
                headers: headers,
                body: JSON.stringify({ action: action }),
            });
            return resp.ok;
        } catch (err) {
            console.debug("Bridge control error:", err);
            return false;
        }
    }

    // Real-time SSE listener for ESP32-S3 TRIGGER_MIC events
    function startHardwareEventStream() {
        if (typeof EventSource === "undefined") {
            return;
        }
        if (hardwareEventSource) {
            hardwareEventSource.close();
        }
        hardwareEventSource = new EventSource("/assessments/api/hardware/events/");
        hardwareEventSource.addEventListener("status", (evt) => {
            try {
                const data = JSON.parse(evt.data);
                if (lastButtonSeq === null && typeof data.seq === "number") {
                    lastButtonSeq = data.seq;
                }
                updateHardwareStatusFromData(data);
            } catch (err) {
                console.debug("SSE status parse error:", err);
            }
        });
        hardwareEventSource.addEventListener("trigger_mic", (evt) => {
            try {
                const data = JSON.parse(evt.data);
                if (lastButtonSeq === null) {
                    lastButtonSeq = data.seq;
                } else if (typeof data.seq === "number" && data.seq > lastButtonSeq) {
                    lastButtonSeq = data.seq;
                    toggleRecording("hardware");
                }
                updateHardwareStatusFromData(data);
            } catch (err) {
                console.debug("SSE trigger_mic parse error:", err);
            }
        });
    }

    // Fallback poll for Django hardware button + LED state
    async function pollHardwareButton() {
        try {
            const resp = await fetch("/assessments/api/hardware/button/", {
                headers: { "X-Requested-With": "XMLHttpRequest" },
                cache: "no-store",
            });
            if (!resp.ok) {
                return;
            }
            const data = await resp.json();
            if (lastButtonSeq === null) {
                lastButtonSeq = data.seq;
            } else if (typeof data.seq === "number" && data.seq > lastButtonSeq) {
                lastButtonSeq = data.seq;
                toggleRecording("hardware");
            }

            if (data.led && !isRecording) {
                const serverDetected = Boolean(data.led.audio_detected);
                const serverSeq = data.led.seq;
                if (lastLedSeq === null) {
                    lastLedSeq = serverSeq;
                } else if (serverSeq !== lastLedSeq) {
                    lastLedSeq = serverSeq;
                    updateLedBadges(serverDetected);
                    writeLedToWebSerial(serverDetected);
                }
            }

            updateHardwareStatusFromData(data);
        } catch (err) {
            console.debug("Hardware poll error:", err);
        }
    }

    if (recordToggleBtn) {
        updateLedBadges(null);
        // Arrived here because the pushbutton was pressed on another page -> start recording
        if (new URLSearchParams(window.location.search).get("autostart") === "1") {
            window.history.replaceState(null, "", window.location.pathname);
            toggleRecording("hardware");
        }
        startHardwareEventStream();
        pollHardwareButton();
        setInterval(() => {
            // Only poll aggressively if SSE is unavailable or disconnected
            if (!hardwareEventSource || hardwareEventSource.readyState !== EventSource.OPEN) {
                pollHardwareButton();
            }
        }, 500);
    }

    // Direct bidirectional Web Serial connection in Chrome/Edge (no API key needed)
    if (connectSerialBtn && "serial" in navigator) {
        connectSerialBtn.classList.remove("d-none");
        connectSerialBtn.addEventListener("click", async () => {
            try {
                await setBridgeState("pause");
                const port = await navigator.serial.requestPort();
                await port.open({ baudRate: 115200 });
                serialConnected = true;
                serialWriter = port.writable ? port.writable.getWriter() : null;
                connectSerialBtn.disabled = true;
                connectSerialBtn.textContent = "USB Connected";
                updateHardwareBadge(true, "ESP32-S3 USB Connected (GPIO 4/5/6)");

                const decoder = new TextDecoderStream();
                port.readable.pipeTo(decoder.writable);
                const reader = decoder.readable.getReader();
                let buffer = "";

                while (true) {
                    const { value, done } = await reader.read();
                    if (done) {
                        break;
                    }
                    buffer += value;
                    const lines = buffer.split(/\r?\n/);
                    buffer = lines.pop() || "";
                    for (const line of lines) {
                        const trimmed = line.trim();
                        if (!trimmed) {
                            continue;
                        }
                        const upper = trimmed.toUpperCase();
                        let isPress = upper === "TRIGGER_MIC" || upper === "BUTTON_PRESS";
                        if (!isPress && trimmed.startsWith("{")) {
                            try {
                                const msg = JSON.parse(trimmed);
                                isPress = msg.event === "trigger_mic" || msg.event === "button_press";
                            } catch (_) {
                                isPress = false;
                            }
                        }
                        if (isPress) {
                            toggleRecording("hardware");
                        }
                    }
                }
            } catch (err) {
                console.error("Web Serial error:", err);
                serialConnected = false;
                if (serialWriter) {
                    try {
                        serialWriter.releaseLock();
                    } catch (_) { }
                    serialWriter = null;
                }
                connectSerialBtn.disabled = false;
                connectSerialBtn.innerHTML = '<i class="bi bi-usb-plug me-1"></i> Connect ESP32 (USB)';
                updateHardwareBadge(false, "ESP32-S3 USB connection closed");
                await setBridgeState("resume");
            }
        });
    }

    if (discardBtn) {
        discardBtn.addEventListener("click", resetRecording);
    }

    // Submit recorded audio file
    if (submitRecordingBtn) {
        submitRecordingBtn.addEventListener("click", () => {
            if (!audioBlob) {
                alert("Please record audio before submitting.");
                return;
            }

            const ext = audioBlob.type.includes("wav") ? "wav" : audioBlob.type.includes("ogg") ? "ogg" : "webm";
            const file = new File([audioBlob], `spoken_recording_${Date.now()}.${ext}`, { type: audioBlob.type });

            const dataTransfer = new DataTransfer();
            dataTransfer.items.add(file);
            recordedBlobInput.files = dataTransfer.files;

            submitRecordingBtn.disabled = true;
            recordToggleBtn.disabled = true;
            processingIndicator.classList.remove("d-none");

            recordedAudioForm.submit();
        });
    }

    // Submit uploaded file
    if (uploadAudioForm) {
        uploadAudioForm.addEventListener("submit", () => {
            const submitBtn = document.getElementById("submitUploadBtn");
            if (submitBtn) submitBtn.disabled = true;
            processingIndicator.classList.remove("d-none");
        });
    }
});
