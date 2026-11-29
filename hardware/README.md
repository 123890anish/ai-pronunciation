# ESP32-S3 Hardware Integration

Integrates an ESP32-S3 controller over USB Serial (`115200` baud) with the Django pronunciation assessment app:

- **Push Button (`GPIO 4`)**: Wired with `INPUT_PULLUP` (pressed = `LOW`). Pressing sends `TRIGGER_MIC\n` over Serial and automatically starts/stops microphone recording on `/assessments/record/` via Server-Sent Events (SSE).
- **Red LED (`GPIO 5`)**: Turns **ON** for 2.5 seconds when backend recognition fails / audio is empty (`NOT_RECOGNIZED\n`), then resets both LEDs to **OFF**.
- **Green LED (`GPIO 6`)**: Turns **ON** for 2.5 seconds when speech is recognized (`RECOGNIZED\n`), then resets both LEDs to **OFF**.

---

## 1. Wiring (ESP32-S3)

| Component | ESP32-S3 Pin | Notes |
| --- | --- | --- |
| **Push Button** | `GPIO 4` & `GND` | Uses internal `INPUT_PULLUP` (pressed = `LOW`) |
| **Red LED** | `GPIO 5` (+ resistor to `GND`) | Indicates `NOT_RECOGNIZED` |
| **Green LED** | `GPIO 6` (+ resistor to `GND`) | Indicates `RECOGNIZED` |

> **Active-LOW Relay Modules:**  
> At the top of `hardware/esp32_s3_controller/esp32_s3_controller.ino`, `#define LED_ACTIVE_LOW false` is set for standard active-HIGH LEDs. If driving LEDs through an active-LOW relay module, change it to `#define LED_ACTIVE_LOW true`.

---

## 2. Flashing the Firmware

### Option A — PlatformIO CLI (No Arduino IDE required)
`platformio` is configured via `hardware/esp32_s3_controller/platformio.ini`:
```powershell
cd hardware/esp32_s3_controller
..\..\.venv\Scripts\pio.exe run -t upload --upload-port COM3
```
*(Stop `test_hardware.py` or Django first so `COM3` is not in use.)*

### Option B — Arduino IDE
1. Open `hardware/esp32_s3_controller/esp32_s3_controller.ino` in **Arduino IDE** (with the **esp32** board package installed).
2. Select your ESP32-S3 board (e.g., **ESP32S3 Dev Module**).
3. If using the ESP32-S3's native USB port (`USB`), set **Tools -> USB CDC On Boot -> Enabled** (leave disabled if using a CH340/CP210x UART port).
4. Select the ESP32-S3 COM / serial port and click **Upload**.

---

## 3. Environment Setup (`.env`)

Add or verify the following in `.env` at the project root:

```env
# Optional: specify exact port (e.g., COM3 on Windows or /dev/ttyACM0 on Linux/macOS).
# Leave blank or omit for automatic ESP32-S3 USB port detection.
ESP32_SERIAL_PORT=

# Automatically start the in-process serial bridge when running Django (default: true).
ESP32_AUTO_BRIDGE=true
```

---

## 4. Testing & Running

1. **Install dependencies** (if not already installed):
   ```powershell
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```

2. **Test the hardware standalone** (before starting Django, since only one process can open the COM port at a time):
   ```powershell
   .\.venv\Scripts\python.exe hardware/test_hardware.py
   ```
   This sends `RECOGNIZED` (Green LED on GPIO 6 for 2.5s), then `NOT_RECOGNIZED` (Red LED on GPIO 5 for 2.5s), and prints incoming `TRIGGER_MIC` events when you press the button on GPIO 4.

3. **Run the Django server**:
   ```powershell
   .\.venv\Scripts\python.exe manage.py runserver
   ```
   The serial bridge runs in the background inside Django and handles USB disconnects/reconnects gracefully—Django continues running normally even when the ESP32-S3 is unplugged.

4. Open `/assessments/record/` in your browser:
   - Press the physical button (`GPIO 4`) to start/stop microphone recording.
   - Submit the recording: recognized speech flashes the **Green LED (`GPIO 6`)** for 2.5s; empty or failed recognition flashes the **Red LED (`GPIO 5`)** for 2.5s.

> **Optional Browser Web Serial / Standalone Bridge:**  
> To connect via Chrome/Edge **Connect ESP32 (USB)** directly, click the button in the UI (which pauses the backend serial bridge) or set `ESP32_AUTO_BRIDGE=false` in `.env` if you prefer running `python hardware/serial_bridge.py` in a separate terminal.
