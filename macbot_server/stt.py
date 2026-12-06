from __future__ import annotations

import numpy as np
from faster_whisper import WhisperModel

import config


class MacBotSTT:
    """Transcritor de voz offline usando faster-whisper em int8 na CPU."""

    def __init__(self) -> None:
        print(
            f"[STT] Carregando Whisper '{config.WHISPER_MODEL}' "
            f"({config.WHISPER_DEVICE}/{config.WHISPER_COMPUTE_TYPE})..."
        )
        self.model = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE_TYPE,
        )
        print("[STT] Whisper pronto.")

    def transcribe_pcm16(self, pcm_bytes: bytes, language: str | None = "pt") -> str:
        """Converte audio PCM 16kHz 16-bit mono em texto."""
        if not pcm_bytes:
            return ""

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        # Ignora gravacoes muito curtas (< 0.25s) para evitar alucinacoes do Whisper
        if len(samples) < config.TARGET_SAMPLE_RATE // 4:
            return ""

        segments, _ = self.model.transcribe(
            samples,
            language=language,
            vad_filter=True,
            beam_size=3,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
        return text.strip()
