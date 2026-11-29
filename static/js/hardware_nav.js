/**
 * Pushbutton (ESP32-S3 GPIO 4) on any page except the recorder:
 * the server pushes a trigger_mic event over SSE; jump to the recorder and auto-start the mic.
 * (recorder.js owns its own SSE stream on the recorder page, so it is not loaded there.)
 */
(function () {
    if (typeof EventSource === "undefined") {
        return;
    }
    var source = new EventSource("/assessments/api/hardware/events/");
    source.addEventListener("trigger_mic", function () {
        source.close();
        window.location.href = "/assessments/record/?autostart=1";
    });
})();
