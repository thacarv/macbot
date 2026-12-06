from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path
from typing import Any
import av
import edge_tts
import httpx
import numpy as np
from piper import PiperVoice, SynthesisConfig
from scipy.signal import butter, sosfilt

import config

PIPER_HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

# Catalogo oficial de vozes offline Piper (pt_BR)
PIPER_VOICES: dict[str, dict[str, str]] = {
    "pt_BR-faber-medium": {
        "label": "Faber (Piper Offline — masc., equilibrada)",
        "rel_path": "pt/pt_BR/faber/medium",
        "quality": "medium",
        "engine": "piper",
    },
    "pt_BR-cadu-medium": {
        "label": "Cadu (Piper Offline — masc., tom jovem)",
        "rel_path": "pt/pt_BR/cadu/medium",
        "quality": "medium",
        "engine": "piper",
    },
    "pt_BR-jeff-medium": {
        "label": "Jeff (Piper Offline — masc., diccao firme)",
        "rel_path": "pt/pt_BR/jeff/medium",
        "quality": "medium",
        "engine": "piper",
    },
    "pt_BR-edresson-low": {
        "label": "Edresson (Piper Offline — masc., textura retro)",
        "rel_path": "pt/pt_BR/edresson/low",
        "quality": "low",
        "engine": "piper",
    },
}

# Vozes neurais PT-BR ativas no servico Microsoft Edge (online gratis, 0 MB VRAM)
EDGE_VOICES: dict[str, dict[str, str]] = {
    "pt-BR-ThalitaMultilingualNeural": {
        "label": "Thalita Multilingue (Edge Online — fem., fala outros idiomas!)",
        "quality": "neural",
        "engine": "edge",
    },
    "pt-BR-FranciscaNeural": {
        "label": "Francisca (Edge Online — fem., expressiva)",
        "quality": "neural",
        "engine": "edge",
    },
    "pt-BR-AntonioNeural": {
        "label": "Antonio (Edge Online — masc., natural)",
        "quality": "neural",
        "engine": "edge",
    },
}

ALL_VOICES: dict[str, dict[str, str]] = {**PIPER_VOICES, **EDGE_VOICES}

DEFAULT_VOICE_PARAMS: dict[str, Any] = {
    "voice_id": "pt_BR-faber-medium",
    "length_scale": 1.38,
    "pitch_shift": 1.44,
    "ring_hz": 64.0,
    "ring_mix": 0.09,
    "bandpass_low": 340.0,
    "bandpass_high": 4800.0,
    "bitcrush_bits": 16,
    "echo_ms": 24.0,
    "echo_mix": 0.0,
    "gain": 0.85,
}

PRESETS: dict[str, dict[str, Any]] = {
    "bmo_fino": {
        **DEFAULT_VOICE_PARAMS,
        "label": "BMO Extra Fino (Oficial)",
    },
    "bmo": {
        **DEFAULT_VOICE_PARAMS,
        "label": "BMO Suave",
        "length_scale": 1.28,
        "pitch_shift": 1.32,
        "ring_hz": 62.0,
        "ring_mix": 0.10,
        "bandpass_low": 310.0,
        "bandpass_high": 4600.0,
    },
    "bmo_8bit": {
        **DEFAULT_VOICE_PARAMS,
        "label": "BMO 8-bit Gameboy",
        "length_scale": 1.40,
        "pitch_shift": 1.46,
        "ring_hz": 68.0,
        "ring_mix": 0.12,
        "bandpass_low": 360.0,
        "bandpass_high": 4400.0,
        "bitcrush_bits": 9,
        "echo_ms": 18.0,
        "echo_mix": 0.06,
    },
    "retro_mac": {
        **DEFAULT_VOICE_PARAMS,
        "label": "Macintosh Classico",
        "length_scale": 1.18,
        "pitch_shift": 1.20,
        "ring_hz": 78.0,
        "ring_mix": 0.16,
        "bandpass_low": 300.0,
        "bandpass_high": 3800.0,
        "echo_ms": 24.0,
        "echo_mix": 0.14,
    },
    "robot_metal": {
        **DEFAULT_VOICE_PARAMS,
        "label": "Robo Metalico",
        "length_scale": 1.12,
        "pitch_shift": 1.14,
        "ring_hz": 122.0,
        "ring_mix": 0.28,
        "bandpass_low": 280.0,
        "bandpass_high": 4200.0,
        "bitcrush_bits": 11,
        "echo_ms": 22.0,
        "echo_mix": 0.18,
    },
    "clean": {
        **DEFAULT_VOICE_PARAMS,
        "label": "Limpa (Sem Moduladores)",
        "length_scale": 1.0,
        "pitch_shift": 1.0,
        "ring_hz": 0.0,
        "ring_mix": 0.0,
        "bandpass_low": 0.0,
        "bandpass_high": 7500.0,
        "bitcrush_bits": 16,
        "echo_ms": 20.0,
        "echo_mix": 0.0,
    },
}


def _clamp(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, v))


def normalize_voice_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Valida e limita todos os parametros de voz e moduladores para faixas seguras."""
    src = dict(DEFAULT_VOICE_PARAMS)
    if isinstance(raw, dict):
        src.update(raw)

    voice_id = str(src.get("voice_id", DEFAULT_VOICE_PARAMS["voice_id"]))
    if voice_id not in ALL_VOICES:
        voice_id = DEFAULT_VOICE_PARAMS["voice_id"]

    bp_low = _clamp(src.get("bandpass_low"), 0.0, 900.0, 340.0)
    bp_high = _clamp(src.get("bandpass_high"), 1500.0, 7600.0, 4800.0)
    if bp_low > 0.0 and bp_low >= bp_high - 300.0:
        bp_low = max(0.0, bp_high - 400.0)

    return {
        "voice_id": voice_id,
        "length_scale": round(_clamp(src.get("length_scale"), 0.65, 1.75, 1.38), 2),
        "pitch_shift": round(_clamp(src.get("pitch_shift"), 0.65, 1.85, 1.44), 2),
        "ring_hz": round(_clamp(src.get("ring_hz"), 0.0, 240.0, 64.0), 1),
        "ring_mix": round(_clamp(src.get("ring_mix"), 0.0, 0.65, 0.09), 2),
        "bandpass_low": round(bp_low, 0),
        "bandpass_high": round(bp_high, 0),
        "bitcrush_bits": int(round(_clamp(src.get("bitcrush_bits"), 4.0, 16.0, 16.0))),
        "echo_ms": round(_clamp(src.get("echo_ms"), 10.0, 90.0, 24.0), 1),
        "echo_mix": round(_clamp(src.get("echo_mix"), 0.0, 0.40, 0.0), 2),
        "gain": round(_clamp(src.get("gain"), 0.30, 1.00, 0.85), 2),
    }


def list_voice_catalog() -> dict[str, Any]:
    """Retorna todas as vozes (Piper offline + Edge-TTS online) e presets prontos."""
    voices = []
    for vid, meta in PIPER_VOICES.items():
        model_path = config.VOICES_DIR / f"{vid}.onnx"
        voices.append(
            {
                "id": vid,
                "label": meta["label"],
                "engine": "piper",
                "quality": meta["quality"],
                "downloaded": model_path.exists() and model_path.stat().st_size > 0,
            }
        )
    for vid, meta in EDGE_VOICES.items():
        voices.append(
            {
                "id": vid,
                "label": meta["label"],
                "engine": "edge",
                "quality": meta["quality"],
                "downloaded": True,
            }
        )
    presets = {
        name: {"label": cfg.get("label", name), **normalize_voice_params(cfg)}
        for name, cfg in PRESETS.items()
    }
    return {"voices": voices, "presets": presets}


def ensure_piper_voice(voice_id: str) -> Path:
    """Baixa a voz Piper PT-BR selecionada sob demanda caso ainda nao esteja em ./voices."""
    if voice_id not in PIPER_VOICES:
        voice_id = DEFAULT_VOICE_PARAMS["voice_id"]
    rel_path = PIPER_VOICES[voice_id]["rel_path"]
    base_url = f"{PIPER_HF_BASE}/{rel_path}"

    config.VOICES_DIR.mkdir(parents=True, exist_ok=True)
    model_path = config.VOICES_DIR / f"{voice_id}.onnx"
    cfg_path = config.VOICES_DIR / f"{voice_id}.onnx.json"

    for dest, url in (
        (model_path, f"{base_url}/{voice_id}.onnx"),
        (cfg_path, f"{base_url}/{voice_id}.onnx.json"),
    ):
        if dest.exists() and dest.stat().st_size > 0:
            continue
        print(f"[TTS] Baixando voz Piper '{dest.name}'...")
        with httpx.Client(timeout=180.0, follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        f.write(chunk)
                tmp.replace(dest)
        print(f"[TTS] Salvo: {dest}")

    return model_path


def _decode_mp3_to_float32(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decodifica MP3 do Edge-TTS para PCM float32 mono usando PyAV (sem ffmpeg externo)."""
    frames: list[np.ndarray] = []
    sample_rate = 24000
    with av.open(io.BytesIO(mp3_bytes), format="mp3") as container:
        resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono")
        for frame in container.decode(audio=0):
            sample_rate = frame.sample_rate
            for out_frame in resampler.resample(frame):
                frames.append(out_frame.to_ndarray().reshape(-1).astype(np.float32))
    if not frames:
        return np.zeros(0, dtype=np.float32), sample_rate
    return np.concatenate(frames), sample_rate


async def _fetch_edge_mp3(text: str, voice_id: str, rate_str: str) -> bytes:
    comm = edge_tts.Communicate(text=text, voice=voice_id, rate=rate_str)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


class MacBotTTS:
    """Sintetizador hibrido (Piper offline + Edge-TTS online) com moduladores DSP completos."""

    def __init__(self, initial_voice_id: str | None = None) -> None:
        self._voices: dict[str, PiperVoice] = {}
        vid = initial_voice_id or config.PIPER_VOICE_NAME
        if vid not in PIPER_VOICES:
            vid = DEFAULT_VOICE_PARAMS["voice_id"]
        self._get_piper_voice(vid)

    def _get_piper_voice(self, voice_id: str) -> PiperVoice:
        if voice_id not in self._voices:
            model_path = ensure_piper_voice(voice_id)
            self._voices[voice_id] = PiperVoice.load(str(model_path))
        return self._voices[voice_id]

    def _synthesize_piper(self, text: str, cfg: dict[str, Any]) -> tuple[np.ndarray, int]:
        voice = self._get_piper_voice(cfg["voice_id"])
        syn_cfg = SynthesisConfig(length_scale=cfg["length_scale"], normalize_audio=True)
        chunks: list[np.ndarray] = []
        src_rate = 22050
        for chunk in voice.synthesize(text, syn_config=syn_cfg):
            src_rate = chunk.sample_rate
            pcm = np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            chunks.append(pcm)
        if not chunks:
            return np.zeros(0, dtype=np.float32), src_rate
        return np.concatenate(chunks), src_rate

    def _synthesize_edge(self, text: str, cfg: dict[str, Any]) -> tuple[np.ndarray, int]:
        # Converte length_scale (maior = mais lento) em rate percentual do Edge-TTS
        rate_pct = int(round(((1.0 / max(0.5, float(cfg["length_scale"]))) - 1.0) * 100.0))
        rate_pct = max(-45, min(60, rate_pct))
        rate_str = f"{rate_pct:+d}%"
        try:
            mp3_bytes = asyncio.run(_fetch_edge_mp3(text, cfg["voice_id"], rate_str))
            if not mp3_bytes:
                raise RuntimeError("Resposta vazia do Edge-TTS")
            return _decode_mp3_to_float32(mp3_bytes)
        except Exception as exc:
            print(f"[TTS] Edge-TTS indisponivel ({exc}); usando fallback offline Piper.")
            fallback_cfg = {**cfg, "voice_id": DEFAULT_VOICE_PARAMS["voice_id"]}
            return self._synthesize_piper(text, fallback_cfg)

    def synthesize_pcm16(
        self,
        text: str,
        preset: str | None = None,
        custom_params: dict[str, Any] | None = None,
    ) -> bytes:
        """Gera audio PCM 16-bit mono 16kHz usando um preset nomeado ou parametros customizados."""
        if not text.strip():
            return b""

        if custom_params is not None:
            cfg = normalize_voice_params(custom_params)
        else:
            preset_cfg = PRESETS.get(preset or config.ROBOT_VOICE_PRESET, PRESETS["bmo_fino"])
            cfg = normalize_voice_params(preset_cfg)

        if cfg["voice_id"] in EDGE_VOICES:
            audio, src_rate = self._synthesize_edge(text, cfg)
        else:
            audio, src_rate = self._synthesize_piper(text, cfg)

        if len(audio) == 0:
            return b""

        audio = self._apply_robot_dsp(audio, src_rate, cfg)
        pcm_int16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
        return pcm_int16.tobytes()

    def _apply_robot_dsp(self, audio: np.ndarray, src_rate: int, cfg: dict[str, Any]) -> np.ndarray:
        sr = float(config.TARGET_SAMPLE_RATE)

        # 1. Reamostragem combinando conversao para 16 kHz + ajuste de pitch
        effective_src_rate = src_rate * cfg["pitch_shift"]
        out_len = max(1, int(round(len(audio) * sr / effective_src_rate)))
        x_old = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        sig = np.interp(x_new, x_old, audio).astype(np.float32)

        # 2. Ring modulation (textura robotica / metalica)
        if cfg["ring_mix"] > 0.0 and cfg["ring_hz"] > 0.0:
            t = np.arange(len(sig), dtype=np.float32) / sr
            carrier = np.sin(2.0 * np.pi * cfg["ring_hz"] * t)
            modulated = sig * carrier
            sig = (1.0 - cfg["ring_mix"]) * sig + cfg["ring_mix"] * modulated

        # 3. Bitcrusher (reducao de bits para textura retro 8-bit / Gameboy)
        bits = int(cfg.get("bitcrush_bits", 16))
        if 4 <= bits < 16:
            levels = float(2 ** (bits - 1))
            sig = np.round(sig * levels) / levels

        # 4. Micro-eco metalico (comb/slapback delay curto de chassi de robo)
        echo_mix = float(cfg.get("echo_mix", 0.0))
        if echo_mix > 0.0:
            delay_samples = max(1, int(round((float(cfg.get("echo_ms", 24.0)) / 1000.0) * sr)))
            if delay_samples < len(sig):
                delayed = np.zeros_like(sig)
                delayed[delay_samples:] = sig[:-delay_samples]
                sig = (1.0 - echo_mix) * sig + echo_mix * delayed

        # 5. Filtro passa-banda (simula alto-falante pequeno de Macintosh/BMO)
        low_hz = float(cfg.get("bandpass_low", 0.0))
        high_hz = min(float(cfg.get("bandpass_high", 7500.0)), (sr * 0.5) - 250.0)
        if low_hz > 20.0 and high_hz > low_hz + 200.0:
            sos = butter(
                N=3,
                Wn=[low_hz, high_hz],
                btype="bandpass",
                fs=config.TARGET_SAMPLE_RATE,
                output="sos",
            )
            sig = sosfilt(sos, sig).astype(np.float32)

        # 6. Normalizacao suave de pico com ganho configuravel
        peak = float(np.max(np.abs(sig))) if len(sig) else 0.0
        if peak > 1e-4:
            sig = sig * (float(cfg.get("gain", 0.85)) / peak)
        return sig


def save_pcm16_as_wav(pcm_bytes: bytes, out_path: Path, sample_rate: int = config.TARGET_SAMPLE_RATE) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
