# MacBot — AIoT Macintosh Desk Companion (ESP32-S3 + Ollama + Piper + Whisper)

An open-source **AIoT Macintosh-miniature desk companion robot** built on the **Waveshare ESP32-S3-LCD-1.47B** (N16R8: 16 MB Flash, 8 MB OPI PSRAM, 1.47" 172×320 ST7789 IPS display), streaming real-time voice over WebSockets to a local Python AI Hub running **Faster-Whisper (STT)**, **Ollama (LLM + Tool Calling + RAG)**, **Feynman Proactive Curiosity Engine**, **Socratic Mastery Tutor (Levels 0–5)**, and **Piper / Edge TTS** with real-time DSP voice modulation.

---

## Architecture Overview

```mermaid
flowchart LR
    subgraph Robot["MacBot Hardware (ESP32-S3-LCD-1.47B)"]
        Mic["INMP441 I2S Mic<br/>(GPIO 4, 5, 6)"] -->|"16 kHz PCM"| ESP["ESP32-S3R8 + 8MB OPI PSRAM<br/>(Hold-to-Talk & 3MB Ring Buffer)"]
        Enc["EC11 Rotary Encoder<br/>(GPIO 10, 11, 2)"] --> ESP
        ESP --> LCD["1.47&quot; IPS ST7789<br/>(Mouth-Synced Expressions & Menu)"]
        ESP -->|"I2S TX"| Amp["MAX98357A + 3020 8Ω 2W<br/>(GPIO 7, 8, 9 · VBUS/BAT)"]
    end

    subgraph Hub["Local AIoT Hub Server (macbot_server - FastAPI + SQLite)"]
        WS["WebSocket /ws + Web Console"] --> STT["Faster-Whisper (CPU int8)"]
        STT --> Brain["Brain + Native Tool Calling"]
        Brain --> Ollama["Ollama (LLM + nomic-embed-text)"]
        Brain --> DB["SQLite WAL (Studies, RAG Chunks, Skills 0-5)"]
        Brain --> TTS["Piper / Edge TTS + 6-Stage DSP"]
        Feynman["Feynman Curiosity + Contextual Header RAG"] --> DB
    end

    ESP <-->|"Bidirectional Wi-Fi WebSocket<br/>(JSON state + raw 16kHz PCM)"| WS
```

---

## Hardware & Wiring Diagram (Perfboard)

![MacBot Perfboard Wiring Diagram](./docs/macbot_wiring_diagram.jpg)

> **Important notes for builders:**
> - **Amplifier Power (`MAX98357A VIN`):** wired to **`VBUS`** (`5V`) for USB-powered operation without a battery (or **`BAT`** when running with a protected 3.7 V LiPo battery). Never power `VIN` from `3V3`.
> - **Rotary Encoder (`EC11`):** 3-pin rotation side goes to **`GPIO 10`** (`A`), **`GND`** (`C`), **`GPIO 11`** (`B`). 2-pin push-button side goes to **`GND`** and **`GPIO 2`** (`ENC_PIN_SW`, Hold-to-Talk + menu confirm).
> - **Microphone (`INMP441`):** the Fritzing diagram uses the Adafruit `SPH0645` footprint as a visual stand-in; when wiring the circular `INMP441` breakout, follow its printed silkscreen: `SCK → GPIO 4`, `WS → GPIO 5`, `SD → GPIO 6`, `VDD → 3V3` (strictly 3.3 V), and tie both `GND` + `L/R` to **`GND`** (selects Left channel).

### Official Pinout Table (`ESP32-S3-LCD-1.47B`)

| Module | Module Pin | ESP32-S3 Pin | Notes |
|---|---|---|---|
| **INMP441** (I2S Mic) | `SCK` / `WS` / `SD` | **`GPIO 4`** / **`GPIO 5`** / **`GPIO 6`** | Top header row (`I2S_NUM_1`) |
| **INMP441** (Power) | `VDD` / `GND` + `L/R` | **`3V3`** / **`GND`** | Strictly `3.3V`; `L/R` tied to `GND` |
| **MAX98357A** (I2S Amp) | `BCLK` / `LRC` / `DIN` | **`GPIO 7`** / **`GPIO 8`** / **`GPIO 9`** | Bottom header row (`I2S_NUM_0`) |
| **MAX98357A** (Power) | `VIN` / `GND` | **`VBUS`** *(USB)* or **`BAT`** *(LiPo)* / **`GND`** | `GAIN` & `SD` left floating |
| **Speaker 3020 (8Ω 2W)** | `+` / `-` | `MAX98357A` `+` / `-` | Screw terminal output |
| **EC11 Rotary Encoder** | `A` / `C` / `B` | **`GPIO 10`** / **`GND`** / **`GPIO 11`** | Quadrature rotation + volume/menu |
| **EC11 Push Button** | `SW1` / `SW2` | **`GPIO 2`** / **`GND`** | Siri-style Hold-to-Talk (`>= 200 ms`) |

### Custom Fritzing Parts (`Waveshare ESP32-S3-LCD-1.47B`)

Need the exact 18-pin (9+9, `2.54 mm` pitch, `15.24 mm` row spacing) Fritzing parts for this board? Both faces are included in [`macbot_face/fritzing/`](./macbot_face/fritzing/):

| Front View (1.47" IPS LCD) | Back View (Components & Pinout) |
|---|---|
| ![Front](./macbot_face/fritzing/previews/front.png) | ![Back](./macbot_face/fritzing/previews/back.png) |
| [`Waveshare-ESP32-S3-LCD-1.47B-Front-LCD.fzpz`](./macbot_face/fritzing/Waveshare-ESP32-S3-LCD-1.47B-Front-LCD.fzpz) | [`Waveshare-ESP32-S3-LCD-1.47B-Back-Components.fzpz`](./macbot_face/fritzing/Waveshare-ESP32-S3-LCD-1.47B-Back-Components.fzpz) |

Reproducible generator script: [`build_fzpz.py`](./macbot_face/fritzing/build_fzpz.py).

---

## Core Features

- **Expressive Mouth-Synced OLED/IPS Face:** animated cyan eyes, natural blinking, idle curiosity glances, hyrax `awawa` tongue-blep easter eggs, and real-time mouth animation driven by live PCM RMS energy.
- **3 MB OPI PSRAM Ring Buffer:** dual-core FreeRTOS playback task (`Core 0`) buffers streamed `16 kHz` PCM audio smoothly without Wi-Fi jitter.
- **5 AI Interaction Modes** *(switchable via rotary encoder or voice)*:
  - `Geral` — friendly everyday desk assistant
  - `Tech` — concise engineering & hardware sparring partner
  - `Idiomas` — bilingual conversational practice
  - `Feynman` — **Infinite Curiosity Engine** (live Wikipedia category walk + 2-stage Markdown dossier & natural spoken script + `.md` export + Contextual Header RAG)
  - `Socratico` — strict maieutic **Socratic Tutor** backed by a persistent `SQLite` Mastery Map (levels `0–5`, misconception tracking & spaced review)
- **Voice Studio & Hybrid TTS:** offline **Piper PT-BR** voices + optional online **Microsoft Edge TTS** with real-time pitch shift, speed scaling, ring modulation, bandpass filter, bitcrushing, and echo presets saved in SQLite.

---

## Quick Start

### 1. Firmware (`macbot_face`)
1. Copy [`macbot_face/secrets.example.h`](./macbot_face/secrets.example.h) to `macbot_face/secrets.h` and fill in your 2.4 GHz Wi-Fi credentials and server IP.
2. Open [`macbot_face/macbot_face.ino`](./macbot_face/macbot_face.ino) in Arduino IDE / `arduino-cli` with libraries:
   - `GFX Library for Arduino` (`1.7.0+`)
   - `WebSockets` (`2.7.x`)
   - `ArduinoJson` (`7.x`)
3. Target board settings (`Waveshare ESP32-S3-LCD-1.47B`): USB CDC On Boot enabled, 16 MB Flash, OPI PSRAM enabled.

### 2. AI Hub Server (`macbot_server`)
Requires **Python 3.11+** and **Ollama** (`qwen2.5:7b` + `nomic-embed-text`):

```bash
cd macbot_server
python -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

Open the Web Console at `http://localhost:8765` to test Voice Studio, inspect saved Feynman studies, monitor the Socratic Mastery Map, and talk directly with the brain.

For 24/7 Linux deployment via `systemd`, inspect [`macbot_server/deploy/`](./macbot_server/deploy/).

---

## Project Structure

```text
.
├── docs/
│   └── macbot_wiring_diagram.jpg     # Perfboard Fritzing wiring diagram
├── macbot_face/
│   ├── macbot_face.ino               # ESP32-S3 firmware (FreeRTOS audio, ST7789 UI, WS)
│   ├── secrets.example.h             # Wi-Fi & server IP template
│   ├── sketch.yaml
│   └── fritzing/                     # Custom Waveshare ESP32-S3-LCD-1.47B .fzpz parts
├── macbot_server/
│   ├── server.py                     # FastAPI + /ws WebSocket + Web Console
│   ├── brain.py                      # Conversation history, RAG & Socratic state injection
│   ├── modes.py                      # Voice-optimized system prompts (5 modes)
│   ├── tools.py                      # Native Ollama tool calling
│   ├── feynman.py                    # Curiosity engine & 2-stage Wikipedia researcher
│   ├── rag.py                        # Contextual Header Chunking + nomic-embed-text
│   ├── db.py                         # SQLite WAL persistence (studies, chunks, skills 0-5)
│   ├── stt.py                        # Faster-Whisper offline STT
│   ├── tts.py                        # Piper + Edge TTS + 6-stage DSP modulators
│   └── deploy/                       # systemd unit & safe deploy scripts
└── ROADMAP.md                        # Hardware pinout verification & build phases
```

---

## License

MIT
