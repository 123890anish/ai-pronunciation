/*
 * ESP32-S3 Hardware Controller for Pronunciation Assessment
 *
 * Pinout (USB Serial @ 115200 baud):
 *   - GPIO 4: Push Button (INPUT_PULLUP, active LOW -> emits "TRIGGER_MIC\n")
 *   - GPIO 5: Red LED     (turns ON for 2.5s on "NOT_RECOGNIZED\n")
 *   - GPIO 6: Green LED   (turns ON for 2.5s on "RECOGNIZED\n")
 *
 * Flip LED_ACTIVE_LOW to true if driving the LEDs via an active-LOW relay module.
 */

#define BUTTON_PIN 4
#define RED_LED_PIN 5
#define GREEN_LED_PIN 6
#define LED_ACTIVE_LOW false

constexpr unsigned long SERIAL_BAUD = 115200;
constexpr unsigned long DEBOUNCE_DELAY_MS = 50;
constexpr unsigned long LED_HOLD_DURATION_MS = 2500;
constexpr size_t RX_BUFFER_SIZE = 128;

// Button debounce state
int lastButtonReading = HIGH;
int stableButtonState = HIGH;
unsigned long lastDebounceTimeMs = 0;

// Non-blocking LED timer state
bool ledTimerActive = false;
unsigned long ledActivatedAtMs = 0;
bool redLedOn = false;
bool greenLedOn = false;

// Non-blocking serial line buffer
char rxBuffer[RX_BUFFER_SIZE];
size_t rxIndex = 0;

void writeLedPin(uint8_t pin, bool on) {
    if (LED_ACTIVE_LOW) {
        digitalWrite(pin, on ? LOW : HIGH);
    } else {
        digitalWrite(pin, on ? HIGH : LOW);
    }
}

void setLeds(bool greenOn, bool redOn) {
    greenLedOn = greenOn;
    redLedOn = redOn;
    writeLedPin(GREEN_LED_PIN, greenOn);
    writeLedPin(RED_LED_PIN, redOn);
}

void triggerRecognized() {
    setLeds(true, false);  // Green ON, Red OFF
    ledActivatedAtMs = millis();
    ledTimerActive = true;
}

void triggerNotRecognized() {
    setLeds(false, true);  // Red ON, Green OFF
    ledActivatedAtMs = millis();
    ledTimerActive = true;
}

void resetLeds() {
    setLeds(false, false);
    ledTimerActive = false;
}

void printStatus() {
    int btn = digitalRead(BUTTON_PIN);
    Serial.printf("STATUS:BTN=%d,RED=%d,GREEN=%d\n", btn, redLedOn ? 1 : 0, greenLedOn ? 1 : 0);
}

void handleSerialCommand(char *cmd) {
    // Trim leading whitespace
    while (*cmd == ' ' || *cmd == '\t') {
        cmd++;
    }
    // Trim trailing whitespace
    size_t len = strlen(cmd);
    while (len > 0 && (cmd[len - 1] == ' ' || cmd[len - 1] == '\t' || cmd[len - 1] == '\r' || cmd[len - 1] == '\n')) {
        cmd[--len] = '\0';
    }
    if (len == 0) {
        return;
    }

    // Normalize to uppercase in-place for case-insensitive matching
    for (size_t i = 0; i < len; i++) {
        if (cmd[i] >= 'a' && cmd[i] <= 'z') {
            cmd[i] = cmd[i] - ('a' - 'A');
        }
    }

    if (strcmp(cmd, "RECOGNIZED") == 0) {
        triggerRecognized();
        Serial.print("ACK:RECOGNIZED\n");
    } else if (strcmp(cmd, "NOT_RECOGNIZED") == 0) {
        triggerNotRecognized();
        Serial.print("ACK:NOT_RECOGNIZED\n");
    } else if (strcmp(cmd, "RESET") == 0) {
        resetLeds();
        Serial.print("ACK:RESET\n");
    } else if (strcmp(cmd, "STATUS") == 0) {
        printStatus();
    }
}

void pollSerialCommands() {
    while (Serial.available() > 0) {
        char ch = static_cast<char>(Serial.read());
        if (ch == '\n' || ch == '\r') {
            if (rxIndex > 0) {
                rxBuffer[rxIndex] = '\0';
                handleSerialCommand(rxBuffer);
                rxIndex = 0;
            }
        } else if (rxIndex < RX_BUFFER_SIZE - 1) {
            rxBuffer[rxIndex++] = ch;
        } else {
            // Buffer overflow guard: reset buffer cleanly
            rxIndex = 0;
        }
    }
}

void pollButton(unsigned long nowMs) {
    int reading = digitalRead(BUTTON_PIN);

    if (reading != lastButtonReading) {
        lastDebounceTimeMs = nowMs;
        lastButtonReading = reading;
    }

    if ((nowMs - lastDebounceTimeMs) >= DEBOUNCE_DELAY_MS && reading != stableButtonState) {
        stableButtonState = reading;
        if (stableButtonState == LOW) {
            Serial.print("TRIGGER_MIC\n");
        }
    }
}

void pollLedTimer(unsigned long nowMs) {
    if (ledTimerActive && (nowMs - ledActivatedAtMs) >= LED_HOLD_DURATION_MS) {
        resetLeds();
    }
}

void setup() {
    pinMode(BUTTON_PIN, INPUT_PULLUP);
    pinMode(RED_LED_PIN, OUTPUT);
    pinMode(GREEN_LED_PIN, OUTPUT);

    resetLeds();

    lastButtonReading = digitalRead(BUTTON_PIN);
    stableButtonState = lastButtonReading;
    lastDebounceTimeMs = millis();

    Serial.begin(SERIAL_BAUD);
    // Short wait for native USB CDC enumeration on ESP32-S3 (non-infinite)
    unsigned long startWait = millis();
    while (!Serial && (millis() - startWait) < 1000) {
        delay(10);
    }
    Serial.print("READY\n");
}

void loop() {
    unsigned long nowMs = millis();
    pollSerialCommands();
    pollButton(nowMs);
    pollLedTimer(nowMs);
}
