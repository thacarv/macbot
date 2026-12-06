import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VOICES_DIR = BASE_DIR / "voices"
DATA_DIR = BASE_DIR / "data"
STUDIES_DIR = DATA_DIR / "studies"
DB_PATH = DATA_DIR / "macbot.db"

# Servidor Ollama (thiagoserver na rede local por padrão; no Linux local pode usar 127.0.0.1)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://192.168.0.62:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_STUDY_MODEL = os.getenv("OLLAMA_STUDY_MODEL", OLLAMA_MODEL)
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")

# STT (Whisper na CPU em int8 para não disputar VRAM com o Ollama na RTX 2060)
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")

# TTS Piper offline em Português (Brasil) — voz oficial estilo BMO Extra Fino
PIPER_VOICE_NAME = os.getenv("PIPER_VOICE_NAME", "pt_BR-faber-medium")
PIPER_MODEL_PATH = VOICES_DIR / f"{PIPER_VOICE_NAME}.onnx"
PIPER_CONFIG_PATH = VOICES_DIR / f"{PIPER_VOICE_NAME}.onnx.json"
PIPER_VOICE_BASE_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium"
)

# Configurações de áudio de saída para o ESP32-S3 (MAX98357A)
TARGET_SAMPLE_RATE = 16000
ROBOT_VOICE_PRESET = os.getenv("ROBOT_VOICE_PRESET", "bmo_fino")  # padrao escolhido: "bmo_fino"

# Pílulas Feynman proativas
FEYNMAN_INTERVAL_MINUTES = int(os.getenv("FEYNMAN_INTERVAL_MINUTES", "60"))
FEYNMAN_ACTIVE_START_HOUR = int(os.getenv("FEYNMAN_ACTIVE_START_HOUR", "9"))
FEYNMAN_ACTIVE_END_HOUR = int(os.getenv("FEYNMAN_ACTIVE_END_HOUR", "22"))
FEYNMAN_AUTO_SPEAK = os.getenv("FEYNMAN_AUTO_SPEAK", "false").lower() == "true"

# Rede WebSocket
WS_HOST = os.getenv("WS_HOST", "0.0.0.0")
WS_PORT = int(os.getenv("WS_PORT", "8765"))
