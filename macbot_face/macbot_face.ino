#include <Arduino_GFX_Library.h>
#include <ArduinoJson.h>
#include <ESP_I2S.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <math.h>

#include "secrets.h"

// ============================================================================
// 1. PINAGEM FÍSICA (ESP32-S3-LCD-1.47B — VALIDADA NAS FASES 0 A 3)
// ============================================================================
// Display ST7789 (SPI interno da placa)
#define LCD_BL   46  // Luz de fundo (Backlight, PWM para brilho)
#define LCD_RST  39  // Reset do display
#define LCD_SCK  40  // Clock SPI
#define LCD_DC   41  // Data/Command
#define LCD_CS   42  // Chip Select
#define LCD_MOSI 45  // Dados SPI

// Botão físico BOOT soldado na placa (também funciona como Push-to-Talk!)
#define BOOT_BTN_PIN 0

// Microfone digital INMP441 (Barramento I2S 1 - fileira superior)
#define MIC_SCK   4
#define MIC_WS    5
#define MIC_SD    6

// Amplificador digital MAX98357A (Barramento I2S 0 - fileira inferior)
#define AMP_BCLK  7
#define AMP_LRC   8
#define AMP_DIN   9

// Encoder Rotativo EC11 (pinos livres validados)
#define ENC_PIN_A   10
#define ENC_PIN_B   11
#define ENC_PIN_SW   2
#define ENC_STEPS_PER_DETENT 4

// Parâmetros de áudio PCM (16 kHz / 16-bit mono = 32 KB/s)
#define AUDIO_SAMPLE_RATE       16000
#define MIC_SEND_SAMPLES        512               // 32 ms por pacote (1024 bytes)
#define PTT_HOLD_THRESHOLD_MS   200               // Segurar >= 200 ms inicia gravação estilo Siri
#define PTT_MAX_DURATION_MS     18000             // Limite de segurança de 18s por fala
#define MOOD_RETURN_MS          3600              // Tempo exibindo HAPPY/AWAWA antes de voltar a IDLE

// Ring Buffer de reprodução TTS na OPI PSRAM (3 MB = ~96 segundos de folga!)
#define TTS_RING_SIZE           (3 * 1024 * 1024)

// ============================================================================
// 2. DISPLAY, CANVAS NA PSRAM, BARRAMENTOS I2S E WEBSOCKET
// ============================================================================
Arduino_DataBus *bus = new Arduino_ESP32SPI(LCD_DC, LCD_CS, LCD_SCK, LCD_MOSI, GFX_NOT_DEFINED);
Arduino_GFX *output_display = new Arduino_ST7789(
  bus, LCD_RST, 1 /* horizontal */, true /* IPS */, 172, 320, 34, 0, 34, 0
);
Arduino_Canvas *gfx = new Arduino_Canvas(320, 172, output_display);

I2SClass i2sAmp(I2S_NUM_0);
I2SClass i2sMic(I2S_NUM_1);
WebSocketsClient webSocket;

#define EYE_COLOR RGB565_CYAN

// ============================================================================
// 3. ESTADOS DO ROBÔ, TELAS E CONTROLE DE BOTÕES
// ============================================================================
enum RobotState { IDLE, LISTENING, THINKING, SPEAKING, HAPPY, ERROR_STATE, AWAWA_STATE };
enum ScreenMode { SCREEN_FACE, SCREEN_MENU, SCREEN_AUDIO_TEST, SCREEN_ENC_TEST };
enum ButtonEvent { BTN_NONE, BTN_SHORT_CLICK, BTN_HOLD_START, BTN_HOLD_RELEASE };

struct HoldButton {
  bool stablePressed = false;
  bool lastRaw = false;
  unsigned long lastDebounceMs = 0;
  unsigned long pressedAtMs = 0;
  bool holdActive = false;
};

RobotState currentState = IDLE;
RobotState pendingPostSpeakState = IDLE;
ScreenMode currentScreen = SCREEN_FACE;

bool autoDemoMode = false;
bool moodAutoReturn = false;
unsigned long moodEnteredMs = 0;

// Rede e estado do servidor
bool wifiConnected = false;
bool wsConnected = false;
bool feynmanReadyFlag = false;
char feynmanReadyTopic[48] = "";
unsigned long lastWifiRetryMs = 0;
unsigned long lastWsPingMs = 0;

// Modos da IA sincronizados com o servidor
const int AI_MODE_COUNT = 5;
const char* AI_MODE_KEYS[AI_MODE_COUNT]   = { "geral", "tech", "idiomas", "feynman", "socratico" };
const char* AI_MODE_LABELS[AI_MODE_COUNT] = { "Geral", "Tech", "Idiomas", "Feynman", "Socratico" };
int aiModeIdx = 0;

// Brilho da tela
const uint8_t BRIGHTNESS_LEVELS[] = { 255, 170, 90, 35 };
const char* BRIGHTNESS_LABELS[]   = { "100%", "70%", "35%", "15%" };
int brightnessIdx = 0;

// ============================================================================
// 4. VARIÁVEIS DE ANIMAÇÃO DO ROSTINHO
// ============================================================================
float eyeX = 0.0f, targetEyeX = 0.0f;
float eyeY = 0.0f, targetEyeY = 0.0f;
float eyeH = 54.0f, targetEyeH = 54.0f;
float mouthW = 48.0f, targetMouthW = 48.0f;
float mouthH = 8.0f, targetMouthH = 8.0f;
float tongueAmount = 0.0f, targetTongue = 0.0f;

volatile float speakingMouthLevel = 0.0f;  // Atualizado em tempo real pelo áudio PCM tocando!

unsigned long lastFrameMs = 0;
unsigned long lastBlinkMs = 0;
unsigned long nextBlinkDelayMs = 2500;
unsigned long blinkStartMs = 0;
bool isBlinking = false;

unsigned long lastLookMs = 0;
unsigned long nextLookDelayMs = 1800;
unsigned long lastBlepMs = 0;
unsigned long nextBlepDelayMs = 2800;
bool isBlepping = false;

// ============================================================================
// 5. RING BUFFER NA PSRAM PARA STREAMING DE VOZ TTS (CORE 1 -> CORE 0)
// ============================================================================
uint8_t *ttsRingBuf = nullptr;
volatile size_t ttsRingHead = 0;
volatile size_t ttsRingTail = 0;
volatile bool ttsStreamActive = false;
volatile bool ttsStreamEnded = false;
volatile bool speakerTaskMuted = false;
portMUX_TYPE ttsRingMux = portMUX_INITIALIZER_UNLOCKED;

size_t ttsRingAvailable() {
  portENTER_CRITICAL(&ttsRingMux);
  size_t avail = (ttsRingHead >= ttsRingTail)
                   ? (ttsRingHead - ttsRingTail)
                   : (TTS_RING_SIZE - ttsRingTail + ttsRingHead);
  portEXIT_CRITICAL(&ttsRingMux);
  return avail;
}

void ttsRingClear() {
  portENTER_CRITICAL(&ttsRingMux);
  ttsRingHead = 0;
  ttsRingTail = 0;
  portEXIT_CRITICAL(&ttsRingMux);
  speakingMouthLevel = 0.0f;
}

size_t ttsRingPush(const uint8_t *data, size_t len) {
  if (!ttsRingBuf || len == 0) return 0;
  size_t written = 0;
  portENTER_CRITICAL(&ttsRingMux);
  size_t used = (ttsRingHead >= ttsRingTail)
                  ? (ttsRingHead - ttsRingTail)
                  : (TTS_RING_SIZE - ttsRingTail + ttsRingHead);
  size_t freeSpace = (TTS_RING_SIZE - 1) - used;
  if (len > freeSpace) len = freeSpace;

  size_t firstPart = min(len, TTS_RING_SIZE - ttsRingHead);
  memcpy(ttsRingBuf + ttsRingHead, data, firstPart);
  ttsRingHead = (ttsRingHead + firstPart) % TTS_RING_SIZE;

  size_t secondPart = len - firstPart;
  if (secondPart > 0) {
    memcpy(ttsRingBuf + ttsRingHead, data + firstPart, secondPart);
    ttsRingHead = (ttsRingHead + secondPart) % TTS_RING_SIZE;
  }
  written = len;
  portEXIT_CRITICAL(&ttsRingMux);
  return written;
}

size_t ttsRingPop(uint8_t *out, size_t maxLen) {
  if (!ttsRingBuf || maxLen == 0) return 0;
  size_t readLen = 0;
  portENTER_CRITICAL(&ttsRingMux);
  size_t avail = (ttsRingHead >= ttsRingTail)
                   ? (ttsRingHead - ttsRingTail)
                   : (TTS_RING_SIZE - ttsRingTail + ttsRingHead);
  // Mantém alinhamento de amostra PCM 16-bit (múltiplo de 2 bytes)
  avail &= ~((size_t)1);
  if (avail > maxLen) avail = maxLen;

  if (avail > 0) {
    size_t firstPart = min(avail, TTS_RING_SIZE - ttsRingTail);
    memcpy(out, ttsRingBuf + ttsRingTail, firstPart);
    ttsRingTail = (ttsRingTail + firstPart) % TTS_RING_SIZE;

    size_t secondPart = avail - firstPart;
    if (secondPart > 0) {
      memcpy(out + firstPart, ttsRingBuf + ttsRingTail, secondPart);
      ttsRingTail = (ttsRingTail + secondPart) % TTS_RING_SIZE;
    }
    readLen = avail;
  }
  portEXIT_CRITICAL(&ttsRingMux);
  return readLen;
}

// ============================================================================
// 6. DRIVER DO ENCODER E BOTÕES COM DETECÇÃO HOLD-TO-TALK (ESTILO SIRI)
// ============================================================================
const int8_t ENC_QUAD_TABLE[16] = {
   0, -1,  1,  0,
   1,  0,  0, -1,
  -1,  0,  0,  1,
   0,  1, -1,  0
};

volatile uint8_t encPrevAB = 0;
volatile int32_t encSubSteps = 0;

void IRAM_ATTR isrEncoder() {
  uint8_t a = (uint8_t)digitalRead(ENC_PIN_A);
  uint8_t b = (uint8_t)digitalRead(ENC_PIN_B);
  uint8_t currAB = (a << 1) | b;
  uint8_t idx = (encPrevAB << 2) | currAB;
  encSubSteps += ENC_QUAD_TABLE[idx];
  encPrevAB = currAB;
}

int32_t consumeEncoderDetents() {
  noInterrupts();
  int32_t detents = encSubSteps / ENC_STEPS_PER_DETENT;
  encSubSteps -= detents * ENC_STEPS_PER_DETENT;
  interrupts();
  return detents;
}

HoldButton encButton;
HoldButton bootButton;

ButtonEvent pollHoldButton(HoldButton &btn, uint8_t pin, unsigned long now, unsigned long holdMs) {
  bool rawPressed = (digitalRead(pin) == LOW);
  if (rawPressed != btn.lastRaw) {
    btn.lastRaw = rawPressed;
    btn.lastDebounceMs = now;
  }

  ButtonEvent ev = BTN_NONE;
  if ((now - btn.lastDebounceMs) >= 22) {
    if (rawPressed != btn.stablePressed) {
      btn.stablePressed = rawPressed;
      if (btn.stablePressed) {
        btn.pressedAtMs = now;
        btn.holdActive = false;
      } else {
        if (btn.holdActive) {
          btn.holdActive = false;
          ev = BTN_HOLD_RELEASE;
        } else {
          ev = BTN_SHORT_CLICK;
        }
      }
    } else if (btn.stablePressed && !btn.holdActive && (now - btn.pressedAtMs >= holdMs)) {
      btn.holdActive = true;
      ev = BTN_HOLD_START;
    }
  }
  return ev;
}

// ============================================================================
// 7. MENU, PUSH-TO-TALK E VARIÁVEIS DE ÁUDIO
// ============================================================================
const int MENU_COUNT = 7;
const char* MENU_ITEMS[MENU_COUNT] = {
  "Modo da IA",
  "Estudar Feynman Agora",
  "Volume do Speaker",
  "Brilho da Tela",
  "Teste Audio (Mic/Spk)",
  "Teste Encoder (Ao Vivo)",
  "Voltar ao Rosto"
};
int menuCursor = 0;

int32_t testPosition = 0;
int32_t testClickCount = 0;
int8_t  testLastDir = 0;

bool ampReady = false;
bool micReady = false;
bool isPlayingTone = false;
int speakerVolumePct = 55;
uint32_t audioPlaysCount = 0;

// Estado do Push-to-Talk (Hold-to-Talk)
bool isRecordingPtt = false;
unsigned long pttStartedMs = 0;
int32_t micRawBuf[MIC_SEND_SAMPLES];
int16_t micPcm16Buf[MIC_SEND_SAMPLES];
int micLastPeak = 0;
int micLevelPct = 0;
int micPeakHoldPct = 0;
unsigned long micPeakHoldMs = 0;
float micDcFilter = 0.0f;

// ============================================================================
// 8. MOTOR DE ÁUDIO I2S + TASK DE REPRODUÇÃO TTS NO CORE 0
// ============================================================================
void initAudio() {
  i2sAmp.setPins(AMP_BCLK, AMP_LRC, AMP_DIN, -1);
  ampReady = i2sAmp.begin(I2S_MODE_STD, AUDIO_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  Serial.printf("I2S Amp (MAX98357A): %s\n", ampReady ? "OK" : "FALHA");

  i2sMic.setPins(MIC_SCK, MIC_WS, -1, MIC_SD);
  micReady = i2sMic.begin(I2S_MODE_STD, AUDIO_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
  Serial.printf("I2S Mic (INMP441): %s\n", micReady ? "OK" : "FALHA");
}

void writeSilence(int durationMs) {
  if (!ampReady) return;
  int16_t zeros[256] = { 0 };
  int remaining = (AUDIO_SAMPLE_RATE * durationMs) / 1000;
  while (remaining > 0) {
    int n = min(256, remaining);
    i2sAmp.write((const uint8_t *)zeros, n * sizeof(int16_t));
    remaining -= n;
  }
}

void playDualTone(float freq1Hz, float freq2Hz, int durationMs, float volScale = 1.0f) {
  if (!ampReady) return;
  speakerTaskMuted = true;
  vTaskDelay(pdMS_TO_TICKS(15));

  const int totalSamples = (AUDIO_SAMPLE_RATE * durationMs) / 1000;
  const int fadeInSamples = max(1, (AUDIO_SAMPLE_RATE * 10) / 1000);
  const int fadeOutSamples = max(1, (AUDIO_SAMPLE_RATE * 20) / 1000);
  const float maxAmp = 24000.0f * (speakerVolumePct / 100.0f) * volScale;

  int16_t chunk[256];
  int generated = 0;

  while (generated < totalSamples) {
    int n = min(256, totalSamples - generated);
    for (int i = 0; i < n; i++) {
      int idx = generated + i;
      float env = 1.0f;
      if (idx < fadeInSamples) env = (float)idx / (float)fadeInSamples;
      else if (idx > totalSamples - fadeOutSamples) env = (float)(totalSamples - idx) / (float)fadeOutSamples;
      if (env < 0.0f) env = 0.0f;

      float t = (float)idx / (float)AUDIO_SAMPLE_RATE;
      float w = sinf(2.0f * PI * freq1Hz * t);
      if (freq2Hz > 0.0f) w = 0.5f * (w + sinf(2.0f * PI * freq2Hz * t));
      chunk[i] = (int16_t)(w * maxAmp * env);
    }
    i2sAmp.write((const uint8_t *)chunk, n * sizeof(int16_t));
    generated += n;
  }
  speakerTaskMuted = false;
}

void playMacChime() {
  if (!ampReady) return;
  isPlayingTone = true;
  audioPlaysCount++;
  playDualTone(523.25f, 0.0f, 110, 0.9f);
  playDualTone(659.25f, 0.0f, 110, 0.9f);
  playDualTone(783.99f, 1046.50f, 340, 0.9f);
  writeSilence(25);
  isPlayingTone = false;
}

// Bips curtinhos estilo Siri para confirmar início e fim do Hold-to-Talk
void playPttStartCue() {
  playDualTone(587.33f, 0.0f, 45, 0.65f);
  playDualTone(880.00f, 0.0f, 55, 0.65f);
  writeSilence(15);
}

void playPttStopCue() {
  playDualTone(659.25f, 0.0f, 40, 0.55f);
  playDualTone(440.00f, 0.0f, 50, 0.55f);
  writeSilence(15);
}

// Task no Core 0 que toca continuamente o Ring Buffer TTS e calcula a abertura real da boca
void audioPlayerTask(void *param) {
  (void)param;
  int16_t playBuf[256];  // 512 bytes = 16 ms por ciclo

  while (true) {
    if (!ampReady || speakerTaskMuted) {
      speakingMouthLevel = 0.0f;
      vTaskDelay(pdMS_TO_TICKS(10));
      continue;
    }

    size_t got = ttsRingPop((uint8_t *)playBuf, sizeof(playBuf));
    if (got >= 2) {
      int samples = got / 2;
      float vol = speakerVolumePct / 100.0f;
      int64_t absSum = 0;

      for (int i = 0; i < samples; i++) {
        int32_t scaled = (int32_t)(playBuf[i] * vol);
        if (scaled > 32767) scaled = 32767;
        if (scaled < -32768) scaled = -32768;
        playBuf[i] = (int16_t)scaled;
        absSum += abs(playBuf[i]);
      }

      // Envelope de amplitude suavizado (0.0 .. 1.0) para a boca acompanhar as sílabas reais
      float avgAmp = (float)absSum / (float)samples;
      float norm = constrain((avgAmp - 180.0f) / (3800.0f * max(0.2f, vol)), 0.0f, 1.0f);
      speakingMouthLevel = speakingMouthLevel * 0.45f + norm * 0.55f;

      i2sAmp.write((const uint8_t *)playBuf, got);
    } else {
      speakingMouthLevel *= 0.6f;
      if (ttsStreamEnded && ttsStreamActive) {
        // Esvaziou todo o áudio da fala: envia pequeno silêncio para evitar estalo e troca estado
        writeSilence(25);
        ttsStreamActive = false;
        ttsStreamEnded = false;
        speakingMouthLevel = 0.0f;
      }
      vTaskDelay(pdMS_TO_TICKS(6));
    }
  }
}

// Lê um bloco do INMP441, converte 32-bit -> 16-bit PCM limpo e atualiza o VU Meter
int captureMicBlockPcm16(int16_t *outPcm16, int maxSamples) {
  if (!micReady) return 0;
  int toRead = min(maxSamples, MIC_SEND_SAMPLES);
  size_t bytesRead = i2sMic.readBytes((char *)micRawBuf, toRead * sizeof(int32_t));
  int count = bytesRead / sizeof(int32_t);
  if (count <= 0) return 0;

  int peak = 0;
  for (int i = 0; i < count; i++) {
    // INMP441 entrega 24 bits alinhados à esquerda em 32 bits; shift >> 14 dá ganho ótimo para voz
    float raw = (float)(micRawBuf[i] >> 14);
    micDcFilter = micDcFilter * 0.995f + raw * 0.005f;
    float centered = (raw - micDcFilter) * 1.6f;  // Ganho digital suave para o Whisper
    int32_t s16 = (int32_t)centered;
    if (s16 > 32767) s16 = 32767;
    if (s16 < -32768) s16 = -32768;
    if (outPcm16) outPcm16[i] = (int16_t)s16;

    int a = abs((int)s16);
    if (a > peak) peak = a;
  }

  micLastPeak = peak;
  int pct = (peak > 220) ? map(constrain(peak, 220, 18000), 220, 18000, 1, 100) : 0;
  micLevelPct = (pct >= micLevelPct) ? pct : (micLevelPct * 7 + pct * 3) / 10;

  unsigned long now = millis();
  if (micLevelPct >= micPeakHoldPct || (now - micPeakHoldMs >= 900)) {
    micPeakHoldPct = micLevelPct;
    micPeakHoldMs = now;
  }
  return count;
}

// ============================================================================
// 9. TRANSIÇÕES DE ESTADO, WI-FI E WEBSOCKET (/ws)
// ============================================================================
void setRobotState(RobotState nextState, bool autoReturnToIdle = false) {
  currentState = nextState;
  if (nextState != IDLE && nextState != AWAWA_STATE) {
    isBlepping = false;
  }
  if (nextState == AWAWA_STATE) {
    isBlepping = true;
  }
  moodAutoReturn = autoReturnToIdle;
  moodEnteredMs = millis();
}

RobotState parseStateString(const char *s) {
  if (!s) return IDLE;
  if (strcmp(s, "LISTENING") == 0) return LISTENING;
  if (strcmp(s, "THINKING") == 0)  return THINKING;
  if (strcmp(s, "SPEAKING") == 0)  return SPEAKING;
  if (strcmp(s, "HAPPY") == 0)     return HAPPY;
  if (strcmp(s, "AWAWA") == 0)     return AWAWA_STATE;
  if (strcmp(s, "ERROR") == 0)     return ERROR_STATE;
  return IDLE;
}

void sendJsonMessage(const JsonDocument &doc) {
  if (!wsConnected) return;
  String out;
  serializeJson(doc, out);
  webSocket.sendTXT(out);
}

void sendSetModeToServer() {
  JsonDocument doc;
  doc["type"] = "set_mode";
  doc["mode"] = AI_MODE_KEYS[aiModeIdx];
  sendJsonMessage(doc);
}

void startPushToTalk() {
  if (!wsConnected || !micReady) {
    setRobotState(ERROR_STATE, true);
    return;
  }
  // Interrompe qualquer fala TTS anterior se você apertar para falar
  ttsRingClear();
  ttsStreamActive = false;
  ttsStreamEnded = false;

  playPttStartCue();
  isRecordingPtt = true;
  pttStartedMs = millis();
  setRobotState(LISTENING, false);

  JsonDocument doc;
  doc["type"] = "audio_start";
  sendJsonMessage(doc);
  Serial.println("[PTT] Segurando botao -> gravando voz...");
}

void stopPushToTalk() {
  if (!isRecordingPtt) return;
  isRecordingPtt = false;
  playPttStopCue();

  JsonDocument doc;
  doc["type"] = "audio_end";
  sendJsonMessage(doc);
  setRobotState(THINKING, false);
  Serial.println("[PTT] Soltou botao -> enviando para Whisper + Ollama...");
}

void onWebSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED:
      wsConnected = true;
      Serial.printf("[WS] Conectado a ws://%s:%d%s\n", SERVER_HOST, SERVER_PORT, SERVER_PATH);
      setRobotState(HAPPY, true);
      sendSetModeToServer();
      break;

    case WStype_DISCONNECTED:
      wsConnected = false;
      isRecordingPtt = false;
      ttsStreamActive = false;
      ttsStreamEnded = false;
      ttsRingClear();
      Serial.println("[WS] Desconectado do servidor (reconectando automaticamente...)");
      if (currentState != IDLE) setRobotState(IDLE, false);
      break;

    case WStype_BIN:
      if (length > 0 && !isRecordingPtt) {
        ttsRingPush(payload, length);
      }
      break;

    case WStype_TEXT: {
      JsonDocument doc;
      if (deserializeJson(doc, payload, length) != DeserializationError::Ok) break;

      const char *msgType = doc["type"] | "";
      if (strcmp(msgType, "state") == 0) {
        RobotState st = parseStateString(doc["state"] | "IDLE");
        if (ttsStreamActive && st != SPEAKING && st != LISTENING) {
          // Guarda o humor final para aplicar só quando o Ring Buffer terminar de tocar!
          pendingPostSpeakState = st;
        } else {
          bool tempMood = (st == HAPPY || st == AWAWA_STATE || st == ERROR_STATE);
          setRobotState(st, tempMood);
        }
      } else if (strcmp(msgType, "tts_start") == 0) {
        ttsRingClear();
        pendingPostSpeakState = IDLE;
        ttsStreamEnded = false;
        ttsStreamActive = true;
        setRobotState(SPEAKING, false);
      } else if (strcmp(msgType, "tts_end") == 0) {
        ttsStreamEnded = true;
      } else if (strcmp(msgType, "transcript") == 0) {
        Serial.printf("[STT] Voce disse: %s\n", doc["text"] | "");
      } else if (strcmp(msgType, "reply") == 0) {
        const char *replyTxt = doc["reply"] | (doc["text"] | "");
        Serial.printf("[MacBot] %s\n", replyTxt);
        feynmanReadyFlag = false;
      } else if (strcmp(msgType, "feynman_ready") == 0) {
        feynmanReadyFlag = true;
        strlcpy(feynmanReadyTopic, doc["title"] | (doc["topic"] | "Novo estudo"), sizeof(feynmanReadyTopic));
        Serial.printf("[Feynman] Estudo pronto no servidor: %s\n", feynmanReadyTopic);
      }
      break;
    }

    default:
      break;
  }
}

void initWifiAndWebSocket() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // Menor latência para streaming de áudio WebSocket
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[WiFi] Conectando em '%s'...\n", WIFI_SSID);

  webSocket.begin(SERVER_HOST, SERVER_PORT, SERVER_PATH);
  webSocket.onEvent(onWebSocketEvent);
  webSocket.setReconnectInterval(3000);
}

void maintainNetwork(unsigned long now) {
  bool nowConnected = (WiFi.status() == WL_CONNECTED);
  if (nowConnected && !wifiConnected) {
    wifiConnected = true;
    Serial.printf("[WiFi] Conectado! IP local do MacBot: %s\n", WiFi.localIP().toString().c_str());
  } else if (!nowConnected && wifiConnected) {
    wifiConnected = false;
    wsConnected = false;
    Serial.println("[WiFi] Conexao perdida, tentando reconectar...");
  }

  if (!nowConnected && (now - lastWifiRetryMs >= 8000)) {
    lastWifiRetryMs = now;
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASS);
  }

  if (nowConnected) {
    webSocket.loop();
    if (wsConnected && (now - lastWsPingMs >= 20000)) {
      lastWsPingMs = now;
      JsonDocument doc;
      doc["type"] = "ping";
      sendJsonMessage(doc);
    }
  }
}

// ============================================================================
// 10. ANIMAÇÃO E DESENHO DO ROSTINHO (IDLE VIVO + BOCA SINCRONIZADA)
// ============================================================================
const char* stateLabel(RobotState state) {
  switch (state) {
    case IDLE:        return "IDLE";
    case LISTENING:   return "OUVINDO";
    case THINKING:    return "PENSANDO";
    case SPEAKING:    return "FALANDO";
    case HAPPY:       return "FELIZ";
    case AWAWA_STATE: return "AWAWA";
    case ERROR_STATE: return "ERRO";
    default:          return "";
  }
}

void updateAnimation(unsigned long now) {
  // Quando o Ring Buffer terminou de tocar a fala TTS, aplica o humor final (HAPPY/AWAWA/IDLE)
  if (currentState == SPEAKING && !ttsStreamActive && ttsRingAvailable() == 0) {
    bool tempMood = (pendingPostSpeakState == HAPPY || pendingPostSpeakState == AWAWA_STATE);
    setRobotState(pendingPostSpeakState, tempMood);
    pendingPostSpeakState = IDLE;
  }

  // Retorno automático de expressões temporárias (HAPPY / AWAWA / ERROR) para IDLE após ~3,6s
  if (moodAutoReturn && now >= moodEnteredMs && (now - moodEnteredMs >= MOOD_RETURN_MS)) {
    setRobotState(IDLE, false);
  }

  // Linguinha aleatória natural sempre que estiver em IDLE (corrigido: não depende mais do modo demo!)
  if (currentState == AWAWA_STATE) {
    isBlepping = true;
  } else if (currentState == IDLE) {
    if (!isBlepping && (now - lastBlepMs >= nextBlepDelayMs)) {
      isBlepping = true;
      lastBlepMs = now;
    } else if (isBlepping && (now - lastBlepMs >= 2100)) {
      isBlepping = false;
      lastBlepMs = now;
      nextBlepDelayMs = random(4500, 9500);
    }
  } else {
    isBlepping = false;
  }

  // Movimento dos olhos conforme o estado real
  if (currentState == THINKING) {
    targetEyeY = -9.0f;
    if (now - lastLookMs >= 780) {
      lastLookMs = now;
      targetEyeX = (targetEyeX > 0.0f) ? -15.0f : 15.0f;
    }
  } else if (isBlepping) {
    targetEyeX = 0.0f;
    targetEyeY = 2.0f;
  } else if (now - lastLookMs >= nextLookDelayMs) {
    lastLookMs = now;
    nextLookDelayMs = random(1500, 3600);
    if (currentState == IDLE) {
      targetEyeX = (float)random(-17, 18);
      targetEyeY = (float)random(-6, 7);
    } else {
      targetEyeX = 0.0f;
      targetEyeY = 0.0f;
    }
  }

  // Piscada natural
  if (!isBlinking && (now - lastBlinkMs >= nextBlinkDelayMs)) {
    isBlinking = true;
    blinkStartMs = now;
    lastBlinkMs = now;
    nextBlinkDelayMs = random(2200, 5200);
  }
  if (isBlinking && (now - blinkStartMs >= 115)) {
    isBlinking = false;
  }

  float baseEyeH = 54.0f;
  switch (currentState) {
    case IDLE:
      baseEyeH = isBlepping ? 58.0f : 54.0f;
      targetMouthW = isBlepping ? 48.0f : 44.0f;
      targetMouthH = isBlepping ? 8.0f : 6.0f;
      break;
    case LISTENING:
      baseEyeH = 64.0f;
      targetMouthW = 22.0f + (micLevelPct * 0.22f);
      targetMouthH = 12.0f + (micLevelPct * 0.10f);
      break;
    case THINKING:
      baseEyeH = 42.0f;
      targetMouthW = 28.0f;
      targetMouthH = 6.0f;
      break;
    case SPEAKING: {
      baseEyeH = 52.0f;
      float lvl = speakingMouthLevel;
      targetMouthW = 42.0f + (24.0f * lvl);
      targetMouthH = 7.0f + (26.0f * lvl);
      break;
    }
    case HAPPY:
      baseEyeH = 58.0f;
      targetMouthW = 64.0f;
      targetMouthH = 12.0f;
      break;
    case AWAWA_STATE:
      baseEyeH = 58.0f;
      targetMouthW = 50.0f;
      targetMouthH = 9.0f;
      break;
    case ERROR_STATE:
      baseEyeH = 38.0f;
      targetMouthW = 34.0f;
      targetMouthH = 5.0f;
      break;
  }

  targetEyeH = isBlinking ? 4.0f : baseEyeH;
  targetTongue = isBlepping ? 1.0f : 0.0f;

  eyeX         += (targetEyeX - eyeX) * 0.18f;
  eyeY         += (targetEyeY - eyeY) * 0.18f;
  eyeH         += (targetEyeH - eyeH) * (isBlinking ? 0.55f : 0.25f);
  mouthW       += (targetMouthW - mouthW) * 0.28f;
  mouthH       += (targetMouthH - mouthH) * 0.42f;
  tongueAmount += (targetTongue - tongueAmount) * 0.26f;
}

void drawHyraxTongue(int centerX, int centerY) {
  if (tongueAmount <= 0.05f) return;

  int tongueH = max(3, (int)(13.0f * tongueAmount));
  int fangH   = max(2, (int)(8.0f * tongueAmount));

  uint16_t tonguePink = RGB565(255, 110, 148);
  uint16_t creasePink = RGB565(205, 65, 105);
  gfx->fillRoundRect(centerX - 7, centerY - 1, 14, tongueH + 3, 6, tonguePink);
  if (tongueH > 5) {
    gfx->drawFastVLine(centerX, centerY + 1, tongueH - 2, creasePink);
  }

  gfx->fillTriangle(centerX - 13, centerY, centerX - 8, centerY, centerX - 10, centerY + fangH, RGB565_WHITE);
  gfx->fillTriangle(centerX + 8, centerY, centerX + 13, centerY, centerX + 10, centerY + fangH, RGB565_WHITE);
}

void drawFace() {
  gfx->fillScreen(RGB565_BLACK);

  // Pontinho de status discreto no canto superior direito (verde=WS OK, amarelo=WiFi, vermelho=offline)
  uint16_t netColor = wsConnected ? RGB565_LIMEGREEN : (wifiConnected ? RGB565_YELLOW : RGB565_RED);
  gfx->fillCircle(308, 10, 4, netColor);

  uint16_t eyeColor = (currentState == ERROR_STATE) ? RGB565_RED : EYE_COLOR;
  int w = 54;
  int h = max(4, (int)eyeH);
  int r = min(14, h / 2);

  int leftEyeX   = 81  + (int)eyeX;
  int rightEyeX  = 185 + (int)eyeX;
  int eyeCenterY = 64  + (int)eyeY;
  int eyeTopY    = eyeCenterY - (h / 2);

  if (currentState == ERROR_STATE) {
    for (int t = -2; t <= 2; t++) {
      gfx->drawLine(leftEyeX + 6 + t, eyeTopY + 4, leftEyeX + w - 6 + t, eyeTopY + h - 4, eyeColor);
      gfx->drawLine(leftEyeX + w - 6 + t, eyeTopY + 4, leftEyeX + 6 + t, eyeTopY + h - 4, eyeColor);
      gfx->drawLine(rightEyeX + 6 + t, eyeTopY + 4, rightEyeX + w - 6 + t, eyeTopY + h - 4, eyeColor);
      gfx->drawLine(rightEyeX + w - 6 + t, eyeTopY + 4, rightEyeX + 6 + t, eyeTopY + h - 4, eyeColor);
    }
  } else {
    gfx->fillRoundRect(leftEyeX, eyeTopY, w, h, r, eyeColor);
    gfx->fillRoundRect(rightEyeX, eyeTopY, w, h, r, eyeColor);

    if (currentState == HAPPY && !isBlinking && h > 20) {
      gfx->fillCircle(leftEyeX + w / 2, eyeTopY + h + 14, 32, RGB565_BLACK);
      gfx->fillCircle(rightEyeX + w / 2, eyeTopY + h + 14, 32, RGB565_BLACK);
    }
  }

  int mw = max(12, (int)mouthW);
  int mh = max(4, (int)mouthH);
  int mouthCenterX = 160 + (int)(eyeX * 0.35f);
  int mouthCenterY = 122 + (int)(eyeY * 0.25f);
  gfx->fillRoundRect(mouthCenterX - (mw / 2), mouthCenterY - (mh / 2), mw, mh, mh / 2, RGB565_WHITE);

  drawHyraxTongue(mouthCenterX, mouthCenterY);

  // Barra discreta de voz durante Hold-to-Talk
  if (isRecordingPtt) {
    int barW = map(micLevelPct, 0, 100, 8, 220);
    gfx->fillRoundRect(160 - (barW / 2), 146, barW, 5, 2, RGB565_LIMEGREEN);
  }

  // Rodapé informativo limpo
  gfx->setTextSize(1);
  gfx->setCursor(8, 159);
  if (isRecordingPtt) {
    gfx->setTextColor(RGB565_LIMEGREEN);
    gfx->print("OUVINDO... (solte o botao quando terminar)");
  } else if (!wifiConnected) {
    gfx->setTextColor(RGB565_ORANGE);
    gfx->printf("Conectando Wi-Fi (%s)...", WIFI_SSID);
  } else if (!wsConnected) {
    gfx->setTextColor(RGB565_YELLOW);
    gfx->printf("Conectando Servidor %s:%d...", SERVER_HOST, SERVER_PORT);
  } else if (feynmanReadyFlag) {
    gfx->setTextColor(RGB565_CYAN);
    gfx->printf("Estudo pronto: %.26s (clique!)", feynmanReadyTopic);
  } else {
    gfx->setTextColor(RGB565_DARKGRAY);
    gfx->printf("%s | %s | Vol:%d%% | Segure p/ falar", stateLabel(currentState), AI_MODE_LABELS[aiModeIdx], speakerVolumePct);
  }

  gfx->flush();
}

// ============================================================================
// 11. TELAS DE MENU E DIAGNÓSTICO
// ============================================================================
void drawMenu() {
  gfx->fillScreen(RGB565_BLACK);
  gfx->drawRoundRect(4, 4, 312, 164, 8, RGB565_CYAN);

  gfx->fillRect(4, 4, 312, 20, RGB565_DARKCYAN);
  gfx->setTextSize(1);
  gfx->setTextColor(RGB565_WHITE);
  gfx->setCursor(10, 10);
  gfx->print("MACBOT MENU (Clique: ok | Segure: voltar)");

  for (int i = 0; i < MENU_COUNT; i++) {
    int y = 27 + i * 20;
    bool selected = (i == menuCursor);

    if (selected) {
      gfx->fillRoundRect(10, y - 2, 300, 18, 4, RGB565_CYAN);
      gfx->setTextColor(RGB565_BLACK);
    } else {
      gfx->setTextColor(RGB565_WHITE);
    }

    gfx->setCursor(14, y + 3);
    gfx->print(selected ? "> " : "  ");
    gfx->print(MENU_ITEMS[i]);

    gfx->setCursor(218, y + 3);
    if (i == 0) gfx->printf("[%s]", AI_MODE_LABELS[aiModeIdx]);
    else if (i == 2) gfx->printf("[%d%%]", speakerVolumePct);
    else if (i == 3) gfx->printf("[%s]", BRIGHTNESS_LABELS[brightnessIdx]);
  }
  gfx->flush();
}

void drawEncoderTest() {
  gfx->fillScreen(RGB565_BLACK);
  gfx->drawRoundRect(4, 4, 312, 164, 8, RGB565_LIMEGREEN);

  gfx->setTextSize(1);
  gfx->setTextColor(RGB565_LIMEGREEN);
  gfx->setCursor(14, 12);
  gfx->print("TESTE ENCODER EC11 (GPIO A=10 B=11 SW=2)");

  gfx->setTextSize(3);
  gfx->setTextColor(RGB565_WHITE);
  gfx->setCursor(16, 40);
  gfx->printf("POS: %+ld", (long)testPosition);

  gfx->setTextSize(2);
  gfx->setCursor(16, 80);
  if (testLastDir > 0) {
    gfx->setTextColor(RGB565_CYAN);
    gfx->print("Giro: >> HORARIO");
  } else if (testLastDir < 0) {
    gfx->setTextColor(RGB565_YELLOW);
    gfx->print("Giro: << ANTI-HOR");
  } else {
    gfx->setTextColor(RGB565_DARKGRAY);
    gfx->print("Giro: (parado)");
  }

  gfx->setCursor(16, 112);
  gfx->setTextColor(encButton.stablePressed ? RGB565_LIMEGREEN : RGB565_WHITE);
  gfx->printf("Botao: %s (%ld)", encButton.stablePressed ? "APERTADO!" : "Solto", (long)testClickCount);

  gfx->setTextSize(1);
  gfx->setTextColor(RGB565_ORANGE);
  gfx->setCursor(14, 152);
  gfx->print("Segure o botao para voltar ao menu");
  gfx->flush();
}

void drawAudioTest() {
  gfx->fillScreen(RGB565_BLACK);
  gfx->drawRoundRect(4, 4, 312, 164, 8, RGB565_CYAN);

  gfx->fillRect(4, 4, 312, 22, RGB565_DARKCYAN);
  gfx->setTextSize(1);
  gfx->setTextColor(RGB565_WHITE);
  gfx->setCursor(12, 11);
  gfx->print("DIAGNOSTICO SPEAKER & MICROFONE (I2S)");

  gfx->setCursor(14, 34);
  gfx->setTextColor(ampReady ? RGB565_CYAN : RGB565_RED);
  gfx->printf("SPEAKER (7/8/9): %s | Vol:%d%% | Toc:%lu", ampReady ? "OK" : "ERRO", speakerVolumePct, (unsigned long)audioPlaysCount);

  gfx->setTextColor(RGB565_WHITE);
  gfx->setCursor(14, 48);
  gfx->print("-> Clique curto p/ tocar vinheta | Gire p/ volume");

  gfx->drawFastHLine(12, 66, 296, RGB565_DARKGRAY);

  gfx->setCursor(14, 76);
  gfx->setTextColor(micReady ? RGB565_YELLOW : RGB565_RED);
  gfx->printf("MICROFONE (4/5/6): Pico=%d  Nivel=%d%%", micLastPeak, micLevelPct);

  const int barX = 14, barY = 96, barW = 292, barH = 26;
  gfx->drawRoundRect(barX, barY, barW, barH, 4, RGB565_WHITE);
  int fillW = ((barW - 4) * micLevelPct) / 100;
  if (fillW > 0) {
    uint16_t barColor = (micLevelPct > 75) ? RGB565_RED : (micLevelPct > 45 ? RGB565_YELLOW : RGB565_LIMEGREEN);
    gfx->fillRect(barX + 2, barY + 2, fillW, barH - 4, barColor);
  }
  if (micPeakHoldPct > 2) {
    int holdX = barX + 2 + ((barW - 6) * micPeakHoldPct) / 100;
    gfx->fillRect(holdX, barY + 2, 3, barH - 4, RGB565_WHITE);
  }

  gfx->setTextColor(RGB565_ORANGE);
  gfx->setCursor(14, 152);
  gfx->print("Segure o botao para voltar ao rosto");
  gfx->flush();
}

// ============================================================================
// 12. NAVEGAÇÃO E HOLD-TO-TALK POR TELA
// ============================================================================
void triggerFeynmanStudy(bool preferReady) {
  if (!wsConnected) {
    setRobotState(ERROR_STATE, true);
    return;
  }
  ttsRingClear();
  JsonDocument doc;
  doc["type"] = preferReady ? "feynman_play" : "feynman_trigger";
  sendJsonMessage(doc);
  setRobotState(THINKING, false);
  feynmanReadyFlag = false;
}

void handleFaceInput(int32_t steps, ButtonEvent encEv, ButtonEvent bootEv) {
  // Girar o encoder na tela principal ajusta o volume do speaker
  if (steps != 0) {
    speakerVolumePct = constrain(speakerVolumePct + (int)steps * 5, 5, 100);
  }

  // HOLD-TO-TALK (estilo Siri): segurar tanto o botão do Encoder quanto o botão BOOT!
  if (encEv == BTN_HOLD_START || bootEv == BTN_HOLD_START) {
    startPushToTalk();
    return;
  }
  if (encEv == BTN_HOLD_RELEASE || bootEv == BTN_HOLD_RELEASE) {
    stopPushToTalk();
    return;
  }

  // Clique rápido: se tem estudo Feynman pronto no BOOT, toca; senão abre o Menu
  if (bootEv == BTN_SHORT_CLICK && feynmanReadyFlag) {
    triggerFeynmanStudy(true);
  } else if (encEv == BTN_SHORT_CLICK || bootEv == BTN_SHORT_CLICK) {
    currentScreen = SCREEN_MENU;
  }
}

void handleMenuInput(int32_t steps, ButtonEvent encEv, ButtonEvent bootEv) {
  if (steps != 0) {
    menuCursor = (menuCursor + (int)steps) % MENU_COUNT;
    if (menuCursor < 0) menuCursor += MENU_COUNT;
  }
  // Sem encoder, clique rápido no BOOT avança item; segurar BOOT confirma!
  if (encEv == BTN_SHORT_CLICK) {
    switch (menuCursor) {
      case 0:
        aiModeIdx = (aiModeIdx + 1) % AI_MODE_COUNT;
        sendSetModeToServer();
        break;
      case 1:
        currentScreen = SCREEN_FACE;
        triggerFeynmanStudy(feynmanReadyFlag);
        break;
      case 2:
        speakerVolumePct = (speakerVolumePct >= 100) ? 25 : (speakerVolumePct + 15);
        break;
      case 3:
        brightnessIdx = (brightnessIdx + 1) % 4;
        analogWrite(LCD_BL, BRIGHTNESS_LEVELS[brightnessIdx]);
        break;
      case 4:
        currentScreen = SCREEN_AUDIO_TEST;
        break;
      case 5:
        testPosition = 0;
        testClickCount = 0;
        testLastDir = 0;
        currentScreen = SCREEN_ENC_TEST;
        break;
      case 6:
        currentScreen = SCREEN_FACE;
        break;
    }
  } else if (bootEv == BTN_SHORT_CLICK) {
    menuCursor = (menuCursor + 1) % MENU_COUNT;
  } else if (encEv == BTN_HOLD_START || bootEv == BTN_HOLD_START) {
    currentScreen = SCREEN_FACE;
  }
}

void handleEncTestInput(int32_t steps, ButtonEvent encEv, ButtonEvent bootEv) {
  if (steps != 0) {
    testPosition += steps;
    testLastDir = (steps > 0) ? 1 : -1;
  }
  if (encEv == BTN_SHORT_CLICK) testClickCount++;
  else if (encEv == BTN_HOLD_START || bootEv == BTN_HOLD_START) currentScreen = SCREEN_MENU;
}

void handleAudioTestInput(int32_t steps, ButtonEvent encEv, ButtonEvent bootEv) {
  if (steps != 0) {
    speakerVolumePct = constrain(speakerVolumePct + (int)steps * 5, 5, 100);
  }
  if (encEv == BTN_SHORT_CLICK || bootEv == BTN_SHORT_CLICK) playMacChime();
  else if (encEv == BTN_HOLD_START || bootEv == BTN_HOLD_START) currentScreen = SCREEN_FACE;
}

// ============================================================================
// 13. SETUP E LOOP PRINCIPAL
// ============================================================================
void setup() {
  Serial.begin(115200);
  delay(800);
  Serial.println("=== MacBot Fase 5: Wi-Fi + WebSocket + Hold-to-Talk (Siri) ===");

  randomSeed(esp_random());

  pinMode(LCD_BL, OUTPUT);
  analogWrite(LCD_BL, BRIGHTNESS_LEVELS[brightnessIdx]);

  pinMode(BOOT_BTN_PIN, INPUT_PULLUP);
  pinMode(ENC_PIN_A, INPUT_PULLUP);
  pinMode(ENC_PIN_B, INPUT_PULLUP);
  pinMode(ENC_PIN_SW, INPUT_PULLUP);

  encPrevAB = ((uint8_t)digitalRead(ENC_PIN_A) << 1) | (uint8_t)digitalRead(ENC_PIN_B);
  attachInterrupt(digitalPinToInterrupt(ENC_PIN_A), isrEncoder, CHANGE);
  attachInterrupt(digitalPinToInterrupt(ENC_PIN_B), isrEncoder, CHANGE);

  // Aloca Ring Buffer de 3 MB na OPI PSRAM (para falas longas de até ~4 min!)
  ttsRingBuf = (uint8_t *)ps_malloc(TTS_RING_SIZE);
  if (!ttsRingBuf) {
    Serial.println("ERRO: ps_malloc falhou ao alocar Ring Buffer de audio na PSRAM!");
  } else {
    Serial.printf("PSRAM Ring Buffer OK: %u bytes livres restantes\n", (unsigned)ESP.getFreePsram());
  }

  if (!gfx->begin()) {
    Serial.println("ERRO: falha ao iniciar Arduino_Canvas / ST7789!");
    return;
  }

  initAudio();

  // Inicia Task de reprodução TTS no Core 0 (deixando o Core 1 livre para Wi-Fi, Mic e Display)
  xTaskCreatePinnedToCore(audioPlayerTask, "macbot_audio", 4096, nullptr, 2, nullptr, 0);

  drawFace();
  playMacChime();
  initWifiAndWebSocket();
}

void loop() {
  unsigned long now = millis();

  maintainNetwork(now);

  int32_t steps = consumeEncoderDetents();
  unsigned long holdMs = (currentScreen == SCREEN_FACE) ? PTT_HOLD_THRESHOLD_MS : 650;
  ButtonEvent encEv = pollHoldButton(encButton, ENC_PIN_SW, now, holdMs);
  ButtonEvent bootEv = pollHoldButton(bootButton, BOOT_BTN_PIN, now, holdMs);

  if (currentScreen == SCREEN_FACE) {
    handleFaceInput(steps, encEv, bootEv);
  } else if (currentScreen == SCREEN_MENU) {
    handleMenuInput(steps, encEv, bootEv);
  } else if (currentScreen == SCREEN_ENC_TEST) {
    handleEncTestInput(steps, encEv, bootEv);
  } else {
    handleAudioTestInput(steps, encEv, bootEv);
  }

  // Durante Hold-to-Talk: transmite áudio PCM 16 kHz do INMP441 em tempo real pelo WebSocket
  if (isRecordingPtt) {
    unsigned long pttNow = millis();
    if (pttNow >= pttStartedMs && (pttNow - pttStartedMs >= PTT_MAX_DURATION_MS)) {
      stopPushToTalk();
    } else {
      int samples = captureMicBlockPcm16(micPcm16Buf, MIC_SEND_SAMPLES);
      if (samples > 0 && wsConnected) {
        webSocket.sendBIN((uint8_t *)micPcm16Buf, samples * sizeof(int16_t));
      }
    }
  }

  // Atualiza tela a ~30 FPS (usando millis() atualizado para evitar underflow após bips/WS)
  unsigned long frameNow = millis();
  if (frameNow - lastFrameMs >= 33) {
    lastFrameMs = frameNow;
    if (currentScreen == SCREEN_FACE) {
      updateAnimation(frameNow);
      drawFace();
    } else if (currentScreen == SCREEN_MENU) {
      drawMenu();
    } else if (currentScreen == SCREEN_ENC_TEST) {
      drawEncoderTest();
    } else {
      captureMicBlockPcm16(nullptr, 256);
      drawAudioTest();
    }
  }
}
