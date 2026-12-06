from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import io
import json
import re
from typing import Any
import wave

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response

import config
from brain import MacBotBrain
from db import get_db
from feynman import generate_feynman_pill
from modes import VALID_MODES
from stt import MacBotSTT
from tts import MacBotTTS, PRESETS, list_voice_catalog, normalize_voice_params

tts_engine: MacBotTTS | None = None
stt_engine: MacBotSTT | None = None
db = get_db()
brain = MacBotBrain(db=db)

connected_clients: set[WebSocket] = set()
last_feynman_at: float = 0.0
study_lock = asyncio.Lock()

MAX_AUDIO_BYTES = config.TARGET_SAMPLE_RATE * 2 * 20  # Limite de 20s por fala do usuario


def get_stt() -> MacBotSTT:
    global stt_engine
    if stt_engine is None:
        stt_engine = MacBotSTT()
    return stt_engine


def get_active_voice_params() -> dict[str, Any]:
    saved = db.get_voice_config()
    if saved:
        return normalize_voice_params(saved)
    return normalize_voice_params(PRESETS.get(config.ROBOT_VOICE_PRESET, PRESETS["bmo_fino"]))


def pcm16_to_wav_bytes(pcm: bytes, sample_rate: int = config.TARGET_SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def split_speech_blocks(text: str, max_chars: int = 360) -> list[str]:
    """Quebra falas longas (1,5-4 min) por frases para streaming rapido sem travar RAM."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    if not sentences:
        return []
    blocks: list[str] = []
    current = ""
    for sent in sentences:
        if len(current) + len(sent) + 1 <= max_chars:
            current = f"{current} {sent}".strip()
        else:
            if current:
                blocks.append(current)
            current = sent
    if current:
        blocks.append(current)
    return blocks


async def send_tts_stream(ws: WebSocket, text: str, mood: str = "IDLE", preset: str | None = None) -> None:
    """Sintetiza e envia audio PCM bloco por bloco pelo WebSocket (baixa latencia)."""
    if tts_engine is None:
        return
    blocks = split_speech_blocks(text)
    if not blocks:
        return

    await ws.send_json({"type": "state", "state": "SPEAKING"})
    await ws.send_json(
        {
            "type": "tts_start",
            "sample_rate": config.TARGET_SAMPLE_RATE,
            "blocks": len(blocks),
            "streaming": True,
        }
    )

    chunk_size = 1024
    custom_params = None if preset else get_active_voice_params()
    for block in blocks:
        pcm = await asyncio.to_thread(tts_engine.synthesize_pcm16, block, preset, custom_params)
        for offset in range(0, len(pcm), chunk_size):
            await ws.send_bytes(pcm[offset : offset + chunk_size])
            # Pacing ~50 KB/s (1.56x tempo real) para falas longas de 4 min caberem no ring buffer PSRAM do ESP32
            await asyncio.sleep(0.020)

    await ws.send_json({"type": "tts_end"})
    await ws.send_json({"type": "state", "state": mood})


async def broadcast_json(payload: dict[str, Any]) -> None:
    stale: list[WebSocket] = []
    for client in list(connected_clients):
        try:
            await client.send_json(payload)
        except Exception:
            stale.append(client)
    for client in stale:
        connected_clients.discard(client)


async def feynman_scheduler_loop() -> None:
    """Pesquisador de fundo: estuda temas profundamente enquanto o robo esta ocioso."""
    global last_feynman_at
    last_feynman_at = asyncio.get_running_loop().time()

    while True:
        await asyncio.sleep(60)
        now = datetime.now()
        if not (config.FEYNMAN_ACTIVE_START_HOUR <= now.hour < config.FEYNMAN_ACTIVE_END_HOUR):
            continue

        elapsed_min = (asyncio.get_running_loop().time() - last_feynman_at) / 60.0
        if elapsed_min < config.FEYNMAN_INTERVAL_MINUTES:
            continue

        if study_lock.locked():
            continue

        try:
            async with study_lock:
                pill = await generate_feynman_pill(status="ready", db=db)
            last_feynman_at = asyncio.get_running_loop().time()

            if config.FEYNMAN_AUTO_SPEAK and connected_clients:
                for client in list(connected_clients):
                    try:
                        session_id = f"ws_{id(client)}"
                        brain.attach_study_context(session_id, pill)
                        await client.send_json(
                            {
                                "type": "reply",
                                "id": pill["id"],
                                "area": pill["area"],
                                "topic": pill["topic"],
                                "title": pill["title"],
                                "text": pill["spoken_text"],
                            }
                        )
                        await send_tts_stream(client, pill["spoken_text"], mood="HAPPY")
                    except Exception:
                        connected_clients.discard(client)
            else:
                await broadcast_json(
                    {
                        "type": "feynman_ready",
                        "id": pill["id"],
                        "area": pill["area"],
                        "topic": pill["topic"],
                        "title": pill["title"],
                        "word_count": pill["word_count"],
                        "estimated_minutes": pill["estimated_minutes"],
                    }
                )
        except Exception as exc:
            print(f"[Feynman] Erro ao gerar estudo em segundo plano: {exc}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global tts_engine
    db.init_db()
    tts_engine = MacBotTTS()
    asyncio.create_task(asyncio.to_thread(get_stt))
    scheduler_task = asyncio.create_task(feynman_scheduler_loop())
    print(
        f"[MacBot Server] Pronto! Ollama={config.OLLAMA_URL} ({config.OLLAMA_MODEL}) "
        f"| Embed={config.OLLAMA_EMBED_MODEL} | DB={config.DB_PATH}"
    )
    try:
        yield
    finally:
        scheduler_task.cancel()


app = FastAPI(title="MacBot AIoT Hub Server", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    ready_study = db.get_latest_study(status="ready")
    study_cfg = db.get_study_config()
    return {
        "status": "ok",
        "ollama_url": config.OLLAMA_URL,
        "ollama_model": config.OLLAMA_MODEL,
        "ollama_study_model": config.OLLAMA_STUDY_MODEL,
        "ollama_embed_model": config.OLLAMA_EMBED_MODEL,
        "voice_preset": config.ROBOT_VOICE_PRESET,
        "study_scope": study_cfg["scope"],
        "study_areas": study_cfg["areas"],
        "db_path": str(config.DB_PATH),
        "saved_studies": len(db.list_studies(limit=1000)),
        "ready_feynman": ready_study["title"] if ready_study else None,
        "ws_clients": len(connected_clients),
        "whisper_loaded": stt_engine is not None,
    }


@app.get("/api/settings/study")
async def api_get_study_settings() -> dict[str, Any]:
    return db.get_study_config()


@app.post("/api/settings/study")
async def api_set_study_settings(payload: dict[str, Any]) -> dict[str, Any]:
    scope = payload.get("scope")
    areas = payload.get("areas")
    if scope is not None and scope not in ("focus_areas", "any_topic"):
        raise HTTPException(status_code=400, detail="scope deve ser 'focus_areas' ou 'any_topic'")
    return db.set_study_config(scope=scope, areas=areas)


@app.get("/api/voices")
async def api_voices() -> dict[str, Any]:
    """Lista todas as vozes Piper PT-BR disponiveis, presets e a voz ativa salva no SQLite."""
    catalog = list_voice_catalog()
    catalog["active"] = get_active_voice_params()
    return catalog


@app.post("/api/settings/voice")
async def api_set_voice_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """Salva a voz e os ajustes dos moduladores como voz oficial do MacBot no SQLite."""
    clean_cfg = normalize_voice_params(payload)
    db.set_voice_config(clean_cfg)
    return clean_cfg


@app.get("/api/tts_test")
async def api_tts_test(
    text: str = Query("Oi! Eu sou o MacBot, seu companheiro de mesa!"),
    preset: str | None = Query(None),
) -> Response:
    if tts_engine is None:
        return Response(status_code=503, content="TTS ainda carregando")
    custom_params = None if preset else get_active_voice_params()
    pcm = await asyncio.to_thread(tts_engine.synthesize_pcm16, text, preset, custom_params)
    return Response(content=pcm16_to_wav_bytes(pcm), media_type="audio/wav")


@app.post("/api/tts_speak")
async def api_tts_speak(payload: dict[str, Any]) -> Response:
    """Sintetiza textos (inclusive longos de 1,5-4 min) com preset ou moduladores customizados."""
    if tts_engine is None:
        return Response(status_code=503, content="TTS ainda carregando")
    text = str(payload.get("text", "")).strip()
    if not text:
        raise HTTPException(status_code=400, detail="Texto vazio")

    raw_params = payload.get("params")
    preset = payload.get("preset")
    if isinstance(raw_params, dict):
        pcm = await asyncio.to_thread(tts_engine.synthesize_pcm16, text, None, raw_params)
    elif preset:
        pcm = await asyncio.to_thread(tts_engine.synthesize_pcm16, text, str(preset), None)
    else:
        pcm = await asyncio.to_thread(
            tts_engine.synthesize_pcm16, text, None, get_active_voice_params()
        )
    return Response(content=pcm16_to_wav_bytes(pcm), media_type="audio/wav")


@app.post("/api/chat")
async def api_chat(payload: dict[str, Any]) -> dict[str, Any]:
    text = str(payload.get("text", "")).strip()
    mode = str(payload.get("mode", "")).strip()
    language = str(payload.get("language", "")).strip()
    session_id = str(payload.get("session_id", "web")).strip() or "web"
    if mode in VALID_MODES:
        brain.set_mode(session_id, mode, language or None)
    if not text:
        return {"error": "Texto vazio"}
    return await brain.ask(text, session_id=session_id)


@app.post("/api/feynman")
async def api_feynman(
    area: str | None = Query(None),
    topic: str | None = Query(None),
    scope: str | None = Query(None),
    session_id: str = Query("web"),
    use_ready: bool = Query(False),
) -> dict[str, Any]:
    """Gera (ou recupera) um estudo profundo, salva no SQLite + .md e anexa a conversa."""
    study: dict[str, Any] | None = None
    if use_ready and not area and not topic:
        study = db.get_latest_study(status="ready")

    if study is None:
        async with study_lock:
            study = await generate_feynman_pill(
                area=area, topic=topic, scope=scope, status="ready", db=db
            )

    brain.attach_study_context(session_id, study)
    return study


@app.get("/api/studies")
async def api_list_studies(limit: int = Query(25, ge=1, le=200)) -> dict[str, Any]:
    return {"studies": db.list_studies(limit=limit)}


@app.get("/api/studies/{study_id}")
async def api_get_study(study_id: int) -> dict[str, Any]:
    study = db.get_study(study_id)
    if not study:
        raise HTTPException(status_code=404, detail="Estudo nao encontrado")
    return study


@app.post("/api/studies/{study_id}/discuss")
async def api_discuss_study(study_id: int, session_id: str = Query("web")) -> dict[str, Any]:
    """Carrega um estudo salvo na sessao de conversa para voce comentar ou tirar duvidas."""
    study = db.get_study(study_id)
    if not study:
        raise HTTPException(status_code=404, detail="Estudo nao encontrado")
    brain.attach_study_context(session_id, study)
    return study


@app.get("/api/skills")
async def api_get_skills(topic: str | None = Query(None)) -> dict[str, Any]:
    """Retorna o mapa de maestria socratico (niveis 0-5) salvo no SQLite."""
    return {"maps": db.get_skill_maps(topic=topic)}


@app.post("/api/studies/{study_id}/socratic")
async def api_start_socratic_from_study(study_id: int, session_id: str = Query("web")) -> dict[str, Any]:
    """Ativa o Modo Socratico a partir de um estudo salvo, criando o mapa 0-5 e a 1a pergunta."""
    study = db.get_study(study_id)
    if not study:
        raise HTTPException(status_code=404, detail="Estudo nao encontrado")
    brain.attach_study_context(session_id, study)
    session = brain.set_mode(session_id, "socratico")
    session["active_skill_topic"] = study["title"]
    res = await brain.ask(
        f"Quero dominar o assunto '{study['title']}' no modo socratico. "
        "Crie o plano de sub-habilidades com create_skill_plan e me faca apenas a primeira pergunta diagnostica.",
        session_id=session_id,
    )
    return {**res, "skill_maps": db.get_skill_maps(topic=study["title"])}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    connected_clients.add(ws)
    session_id = f"ws_{id(ws)}"
    audio_buffer = bytearray()
    print(f"[WS] Cliente conectado ({len(connected_clients)} ativo(s))")

    try:
        await ws.send_json({"type": "state", "state": "IDLE"})
        while True:
            message = await ws.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if "bytes" in message and message["bytes"] is not None:
                if len(audio_buffer) < MAX_AUDIO_BYTES:
                    audio_buffer.extend(message["bytes"])
                continue

            raw_text = message.get("text")
            if not raw_text:
                continue

            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                continue

            msg_type = data.get("type")

            if msg_type == "ping":
                await ws.send_json({"type": "pong"})

            elif msg_type == "audio_start":
                audio_buffer.clear()
                await ws.send_json({"type": "state", "state": "LISTENING"})

            elif msg_type == "audio_end":
                pcm_in = bytes(audio_buffer)
                audio_buffer.clear()
                await ws.send_json({"type": "state", "state": "THINKING"})

                session = brain.get_session(session_id)
                lang_hint = None if session["mode"] == "idiomas" else "pt"
                transcript = await asyncio.to_thread(
                    get_stt().transcribe_pcm16, pcm_in, lang_hint
                )
                await ws.send_json({"type": "transcript", "text": transcript})

                if not transcript:
                    await ws.send_json({"type": "state", "state": "IDLE"})
                    continue

                result = await brain.ask(transcript, session_id=session_id)
                await ws.send_json({"type": "reply", **result})
                await send_tts_stream(ws, result["reply"], mood=result["mood"])

            elif msg_type == "text_input":
                user_text = str(data.get("text", "")).strip()
                if not user_text:
                    continue
                await ws.send_json({"type": "state", "state": "THINKING"})
                result = await brain.ask(user_text, session_id=session_id)
                await ws.send_json({"type": "reply", **result})
                await send_tts_stream(ws, result["reply"], mood=result["mood"])

            elif msg_type == "set_mode":
                mode = str(data.get("mode", "geral")).lower()
                language = str(data.get("language", "ingles")).strip()
                if mode in VALID_MODES:
                    brain.set_mode(session_id, mode, language)
                    await ws.send_json({"type": "mode_changed", "mode": mode, "language": language})

            elif msg_type == "set_study_scope":
                new_scope = str(data.get("scope", "")).strip().lower()
                new_areas = data.get("areas")
                if new_scope in ("focus_areas", "any_topic"):
                    cfg = db.set_study_config(scope=new_scope, areas=new_areas)
                    await ws.send_json({"type": "study_config_changed", **cfg})

            elif msg_type in ("feynman_trigger", "feynman_play"):
                await ws.send_json({"type": "state", "state": "THINKING"})
                pill = db.get_latest_study(status="ready") if msg_type == "feynman_play" else None
                if pill is None:
                    async with study_lock:
                        pill = await generate_feynman_pill(
                            area=data.get("area"),
                            topic=data.get("topic"),
                            status="ready",
                            db=db,
                        )
                brain.attach_study_context(session_id, pill)
                spoken = pill.get("spoken_text") or pill.get("text", "")
                await ws.send_json(
                    {
                        "type": "reply",
                        "id": pill["id"],
                        "area": pill["area"],
                        "topic": pill["topic"],
                        "title": pill["title"],
                        "text": spoken,
                    }
                )
                await send_tts_stream(ws, spoken, mood="HAPPY")

    except WebSocketDisconnect:
        print("[WS] Cliente desconectado")
    except Exception as exc:
        print(f"[WS] Erro na sessao: {exc}")
    finally:
        connected_clients.discard(ws)


@app.get("/", response_class=HTMLResponse)
async def test_console() -> str:
    return r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <title>MacBot Hub — Estudio de Voz &amp; Console</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 860px; margin: 24px auto; padding: 0 16px; background: #111827; color: #f3f4f6; }
    .card { background: #1f2937; border: 1px solid #374151; border-radius: 10px; padding: 16px; margin-bottom: 14px; }
    button, select, input { padding: 8px 12px; border-radius: 6px; border: 1px solid #4b5563; background: #111827; color: #f9fafb; }
    input[type="range"] { padding: 0; border: none; background: transparent; width: 100%; accent-color: #38bdf8; }
    button { background: #0284c7; border-color: #0284c7; cursor: pointer; font-weight: 600; }
    button:hover { background: #0369a1; }
    button.sec { background: #374151; border-color: #4b5563; font-weight: 500; }
    button.save { background: #16a34a; border-color: #16a34a; }
    button.save:hover { background: #15803d; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; margin-top: 12px; }
    .knob { background: #111827; border: 1px solid #374151; border-radius: 8px; padding: 10px 12px; }
    .knob-head { display: flex; justify-content: space-between; font-size: 0.9em; margin-bottom: 4px; }
    .knob-val { color: #38bdf8; font-family: monospace; font-weight: 600; }
    pre { white-space: pre-wrap; background: #0b1220; padding: 12px; border-radius: 8px; border: 1px solid #374151; max-height: 420px; overflow-y: auto; }
    .study-item { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid #374151; }
    .study-item:last-child { border-bottom: none; }
    .muted { color: #9ca3af; font-size: 0.88em; }
  </style>
</head>
<body>
  <h2>MacBot AIoT Hub — Estudio de Voz + Ollama + Caderno Feynman</h2>

  <div class="card">
    <div class="row" style="justify-content:space-between; margin-bottom:10px;">
      <strong>Estudio de Voz &amp; Moduladores (Piper Offline + Edge-TTS Online + DSP Ao Vivo)</strong>
      <span id="voiceStatus" class="muted"></span>
    </div>
    <div class="row" style="margin-bottom:10px;">
      <label>Voz base (PT-BR):
        <select id="voiceId">
          <option value="pt_BR-faber-medium">Faber (Piper Offline — masc., equilibrada)</option>
          <option value="pt_BR-cadu-medium">Cadu (Piper Offline — masc., tom jovem)</option>
          <option value="pt_BR-jeff-medium">Jeff (Piper Offline — masc., diccao firme)</option>
          <option value="pt_BR-edresson-low">Edresson (Piper Offline — masc., textura retro)</option>
          <option value="pt-BR-ThalitaMultilingualNeural">Thalita Multilingue (Edge Online — fem., fala outros idiomas!)</option>
          <option value="pt-BR-FranciscaNeural">Francisca (Edge Online — fem., expressiva)</option>
          <option value="pt-BR-AntonioNeural">Antonio (Edge Online — masc., natural)</option>
        </select>
      </label>
      <label style="font-size:0.9em; display:flex; align-items:center; gap:6px;">
        <input type="checkbox" id="autoCompensate" checked />
        Compensar velocidade ao mudar Pitch
      </label>
    </div>
    <div class="row" id="presetButtons" style="margin-bottom:8px;"></div>

    <div class="grid">
      <div class="knob">
        <div class="knob-head"><span>Pitch (Afinacao)</span><span class="knob-val" id="v_pitch_shift">1.44x</span></div>
        <input type="range" id="pitch_shift" min="0.65" max="1.85" step="0.02" value="1.44" oninput="onPitchInput()" />
        <div class="muted">Mais alto = mais fina (estilo BMO)</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Cadencia (Length Scale)</span><span class="knob-val" id="v_length_scale">1.38</span></div>
        <input type="range" id="length_scale" min="0.65" max="1.75" step="0.02" value="1.38" oninput="updateKnobLabels()" />
        <div class="muted">Maior = fala mais calma/lenta</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Ring Mod Freq (Hz)</span><span class="knob-val" id="v_ring_hz">64 Hz</span></div>
        <input type="range" id="ring_hz" min="0" max="240" step="2" value="64" oninput="updateKnobLabels()" />
        <div class="muted">55-80 Hz = BMO | 110+ Hz = robo classico</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Ring Mod Mix</span><span class="knob-val" id="v_ring_mix">9%</span></div>
        <input type="range" id="ring_mix" min="0" max="0.65" step="0.01" value="0.09" oninput="updateKnobLabels()" />
        <div class="muted">Intensidade da textura robotica</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Corte de Graves (Low)</span><span class="knob-val" id="v_bandpass_low">340 Hz</span></div>
        <input type="range" id="bandpass_low" min="0" max="900" step="10" value="340" oninput="updateKnobLabels()" />
        <div class="muted">0 = filtro desligado | 300+ = som de caixinha</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Corte de Agudos (High)</span><span class="knob-val" id="v_bandpass_high">4800 Hz</span></div>
        <input type="range" id="bandpass_high" min="1500" max="7600" step="100" value="4800" oninput="updateKnobLabels()" />
        <div class="muted">Menor = mais abafado/retro | Maior = mais brilho</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Bitcrush (Retro 8-bit)</span><span class="knob-val" id="v_bitcrush_bits">16 bits (Off)</span></div>
        <input type="range" id="bitcrush_bits" min="4" max="16" step="1" value="16" oninput="updateKnobLabels()" />
        <div class="muted">8-10 bits = textura crocante de videogame</div>
      </div>
      <div class="knob">
        <div class="knob-head"><span>Micro-Eco de Chassi</span><span class="knob-val" id="v_echo">0% / 24 ms</span></div>
        <input type="range" id="echo_mix" min="0" max="0.40" step="0.02" value="0" oninput="updateKnobLabels()" />
        <input type="range" id="echo_ms" min="10" max="90" step="2" value="24" oninput="updateKnobLabels()" />
        <div class="muted">Topo: mistura (%) | Baixo: atraso (ms)</div>
      </div>
    </div>

    <div class="row" style="margin-top:12px;">
      <input id="voiceSampleText" style="flex:1" value="Oi Thiago! Eu sou o MacBot, seu robozinho de mesa! O que voce achou dessa calibragem de voz?" />
      <button onclick="testVoiceNow()">Testar Voz Agora</button>
      <button class="save" onclick="saveVoiceConfig()">Salvar como Voz Oficial</button>
    </div>
    <p class="muted" style="margin:6px 0 0;">Todas as 4 vozes offline do Piper ja estao baixadas no disco; as 3 vozes neurais do Edge-TTS rodam online gratis (com fallback automatico para Piper se cair a internet).</p>
  </div>

  <audio id="player" controls style="width:100%; margin-bottom:12px;"></audio>

  <div class="card">
    <div class="row" style="margin-bottom:8px;">
      <label>Modo:
        <select id="mode">
          <option value="geral">MacBot (Geral)</option>
          <option value="tech">Tutor Tech</option>
          <option value="idiomas">Prof. de Idiomas</option>
          <option value="feynman">Modo Feynman</option>
          <option value="socratico">Tutor Socratico (0-5)</option>
        </select>
      </label>
      <label>Idioma: <input id="lang" value="ingles" size="10" /></label>
    </div>
    <div class="row">
      <input id="prompt" style="flex:1" placeholder="Converse ou pergunte mais sobre o estudo atual..." />
      <button onclick="sendChat()">Enviar + Ouvir</button>
    </div>
  </div>

  <div class="card">
    <div class="row" style="margin-bottom:8px;">
      <label>Escopo automatico dos estudos:
        <select id="studyScope" onchange="saveStudyScope()">
          <option value="focus_areas">Minhas 6 areas (Bio/Fis/Psi/Neuro/Comp/Astro)</option>
          <option value="any_topic">Qualquer tema interessante (Aberto)</option>
        </select>
      </label>
      <span id="scopeStatus" class="muted"></span>
    </div>
    <div class="row">
      <select id="area">
        <option value="">Area automatica (conforme escopo)</option>
        <option value="biologia">Biologia</option>
        <option value="fisica">Fisica</option>
        <option value="psicologia">Psicologia</option>
        <option value="neurociencia">Neurociencia</option>
        <option value="computacao">Computacao</option>
        <option value="astronomia">Astronomia</option>
      </select>
      <input id="topic" placeholder="Tema especifico (opcional, ex: Sinapse)" style="flex:1" />
      <button onclick="runFeynman()">Estudar a Fundo (Descoberta Infinita + RAG)</button>
    </div>
  </div>

  <pre id="out">Pronto para testar...</pre>

  <div class="card">
    <div class="row" style="justify-content:space-between; margin-bottom:8px;">
      <strong>Caderno de Estudos Salvos (SQLite + Markdown)</strong>
      <button class="sec" onclick="loadStudies()">Atualizar lista</button>
    </div>
    <div id="studies" class="muted">Carregando estudos...</div>
  </div>

  <div class="card">
    <div class="row" style="justify-content:space-between; margin-bottom:8px;">
      <strong>Mapa de Maestria Socratico (SQLite 0-5)</strong>
      <button class="sec" onclick="loadSkills()">Atualizar mapa</button>
    </div>
    <div id="skills" class="muted">Nenhum mapa socratico iniciado ainda. Clique em "Me Testa (Socratico)" em um estudo ou selecione o modo Tutor Socratico.</div>
  </div>

  <script>
    let currentBlobUrl = null;
    let voiceCatalog = { voices: [], presets: {}, active: {} };

    function readVoiceParams() {
      return {
        voice_id: document.getElementById('voiceId').value || 'pt_BR-faber-medium',
        pitch_shift: parseFloat(document.getElementById('pitch_shift').value),
        length_scale: parseFloat(document.getElementById('length_scale').value),
        ring_hz: parseFloat(document.getElementById('ring_hz').value),
        ring_mix: parseFloat(document.getElementById('ring_mix').value),
        bandpass_low: parseFloat(document.getElementById('bandpass_low').value),
        bandpass_high: parseFloat(document.getElementById('bandpass_high').value),
        bitcrush_bits: parseInt(document.getElementById('bitcrush_bits').value, 10),
        echo_mix: parseFloat(document.getElementById('echo_mix').value),
        echo_ms: parseFloat(document.getElementById('echo_ms').value),
        gain: 0.85
      };
    }

    function applyVoiceParams(cfg) {
      if (!cfg) return;
      if (cfg.voice_id) document.getElementById('voiceId').value = cfg.voice_id;
      for (const k of ['pitch_shift','length_scale','ring_hz','ring_mix','bandpass_low','bandpass_high','bitcrush_bits','echo_mix','echo_ms']) {
        if (cfg[k] !== undefined) document.getElementById(k).value = cfg[k];
      }
      updateKnobLabels();
    }

    function onPitchInput() {
      if (document.getElementById('autoCompensate').checked) {
        const p = parseFloat(document.getElementById('pitch_shift').value);
        const comp = Math.max(0.65, Math.min(1.75, +(p * 0.96).toFixed(2)));
        document.getElementById('length_scale').value = comp;
      }
      updateKnobLabels();
    }

    function updateKnobLabels() {
      const p = readVoiceParams();
      document.getElementById('v_pitch_shift').textContent = p.pitch_shift.toFixed(2) + 'x';
      document.getElementById('v_length_scale').textContent = p.length_scale.toFixed(2);
      document.getElementById('v_ring_hz').textContent = p.ring_hz.toFixed(0) + ' Hz';
      document.getElementById('v_ring_mix').textContent = Math.round(p.ring_mix * 100) + '%';
      document.getElementById('v_bandpass_low').textContent = p.bandpass_low <= 20 ? 'Off' : p.bandpass_low.toFixed(0) + ' Hz';
      document.getElementById('v_bandpass_high').textContent = p.bandpass_high.toFixed(0) + ' Hz';
      document.getElementById('v_bitcrush_bits').textContent = p.bitcrush_bits >= 16 ? '16 bits (Off)' : p.bitcrush_bits + ' bits';
      document.getElementById('v_echo').textContent = Math.round(p.echo_mix * 100) + '% / ' + p.echo_ms.toFixed(0) + ' ms';
    }

    async function loadVoiceCatalog(applySaved = true) {
      const currentVoice = document.getElementById('voiceId').value;
      const r = await fetch('/api/voices');
      voiceCatalog = await r.json();
      const sel = document.getElementById('voiceId');
      sel.innerHTML = voiceCatalog.voices.map(v => {
        const tag = v.engine === 'edge' ? '[online]' : (v.downloaded ? '[pronta offline]' : '[baixa ao testar]');
        return `<option value="${v.id}">${v.label} ${tag}</option>`;
      }).join('');

      const btnRow = document.getElementById('presetButtons');
      btnRow.innerHTML = '<span class="muted">Presets rapidos:</span> ' +
        Object.entries(voiceCatalog.presets).map(([key, cfg]) =>
          `<button class="sec" onclick="pickPreset('${key}')">${cfg.label}</button>`
        ).join(' ');

      if (applySaved) {
        applyVoiceParams(voiceCatalog.active);
      } else if (currentVoice) {
        sel.value = currentVoice;
      }
    }

    function pickPreset(key) {
      const preset = voiceCatalog.presets[key];
      if (!preset) return;
      // Mantem a voz base escolhida pelo usuario ao testar presets de modulador
      const currentVoice = document.getElementById('voiceId').value;
      applyVoiceParams({ ...preset, voice_id: currentVoice || preset.voice_id });
      document.getElementById('voiceStatus').textContent = 'Preset carregado: ' + preset.label;
    }

    async function speak(text) {
      const params = readVoiceParams();
      const player = document.getElementById('player');
      document.getElementById('voiceStatus').textContent = 'Sintetizando (' + params.voice_id + ')...';
      const r = await fetch('/api/tts_speak', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({text, params})
      });
      if (!r.ok) {
        document.getElementById('voiceStatus').textContent = 'Erro ao sintetizar voz!';
        return;
      }
      const blob = await r.blob();
      if (currentBlobUrl) URL.revokeObjectURL(currentBlobUrl);
      currentBlobUrl = URL.createObjectURL(blob);
      player.src = currentBlobUrl;
      document.getElementById('voiceStatus').textContent = 'Tocando...';
      await player.play();
    }

    async function testVoiceNow() {
      const text = document.getElementById('voiceSampleText').value.trim();
      if (!text) return;
      await speak(text);
      await loadVoiceCatalog(false);
    }

    async function saveVoiceConfig() {
      const params = readVoiceParams();
      const r = await fetch('/api/settings/voice', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(params)
      });
      const saved = await r.json();
      document.getElementById('voiceStatus').textContent = 'Voz oficial salva no SQLite!';
      document.getElementById('out').textContent = 'Configuracao de voz salva:\n' + JSON.stringify(saved, null, 2);
    }

    async function sendChat() {
      const text = document.getElementById('prompt').value;
      const mode = document.getElementById('mode').value;
      const language = document.getElementById('lang').value;
      document.getElementById('out').textContent = 'Pensando no Qwen (com memoria + RAG)...';
      const r = await fetch('/api/chat', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({text, mode, language})
      });
      const data = await r.json();
      document.getElementById('out').textContent = JSON.stringify(data, null, 2);
      if (data.mode) document.getElementById('mode').value = data.mode;
      loadSkills();
      if (data.reply) await speak(data.reply);
    }

    async function runFeynman() {
      const area = document.getElementById('area').value;
      const topic = document.getElementById('topic').value.trim();
      const params = new URLSearchParams();
      if (area) params.set('area', area);
      if (topic) params.set('topic', topic);
      document.getElementById('out').textContent = 'Estudando a fundo na Wikipedia + gerando dossie e fala Feynman... aguarde ~30-60s...';
      const r = await fetch('/api/feynman?' + params.toString(), { method: 'POST' });
      const data = await r.json();
      document.getElementById('out').textContent = JSON.stringify(data, null, 2);
      loadStudies();
      if (data.spoken_text || data.text) await speak(data.spoken_text || data.text);
    }

    async function discussStudy(id) {
      document.getElementById('out').textContent = 'Carregando estudo #' + id + ' na memoria da conversa...';
      const r = await fetch('/api/studies/' + id + '/discuss', { method: 'POST' });
      const data = await r.json();
      document.getElementById('out').textContent = JSON.stringify(data, null, 2);
      if (data.spoken_text) await speak(data.spoken_text);
    }

    async function startSocraticStudy(id) {
      document.getElementById('mode').value = 'socratico';
      document.getElementById('out').textContent = 'Montando plano socratico (0-5) para o estudo #' + id + '...';
      const r = await fetch('/api/studies/' + id + '/socratic', { method: 'POST' });
      const data = await r.json();
      document.getElementById('out').textContent = JSON.stringify(data, null, 2);
      loadSkills();
      if (data.reply) await speak(data.reply);
    }

    async function loadStudies() {
      const r = await fetch('/api/studies');
      const data = await r.json();
      const box = document.getElementById('studies');
      if (!data.studies || !data.studies.length) {
        box.innerHTML = '<span class="muted">Nenhum estudo salvo ainda.</span>';
        return;
      }
      box.innerHTML = data.studies.map(s =>
        `<div class="study-item">
          <div><strong>#${s.id} ${s.title}</strong> <span class="muted">(${s.area} • ${s.created_at.slice(0,16)})</span></div>
          <div class="row">
            <button class="sec" onclick="discussStudy(${s.id})">Ouvir + Conversar</button>
            <button onclick="startSocraticStudy(${s.id})">Me Testa (Socratico)</button>
          </div>
        </div>`
      ).join('');
    }

    async function loadSkills() {
      const r = await fetch('/api/skills');
      const data = await r.json();
      const box = document.getElementById('skills');
      if (!data.maps || !data.maps.length) {
        box.innerHTML = '<span class="muted">Nenhum mapa socratico iniciado ainda.</span>';
        return;
      }
      box.innerHTML = data.maps.map(m => {
        const rows = m.subskills.map(s => {
          const filled = '\u2588'.repeat(s.level * 2) + '\u2591'.repeat((5 - s.level) * 2);
          const tag = s.subskill === m.current_focus ? ' &larr; foco' : (s.level >= 4 ? ' * dominado' : '');
          return `<div style="font-family:monospace; font-size:0.9em; margin:2px 0;">[${filled}] ${s.level}/5 &nbsp; ${s.subskill}<span style="color:#38bdf8">${tag}</span></div>`;
        }).join('');
        return `<div style="padding:8px 0; border-bottom:1px solid #374151;">
          <div><strong>${m.topic}</strong> <span class="muted">(Progresso geral: ${m.overall_pct}%)</span></div>
          ${rows}
        </div>`;
      }).join('');
    }

    async function loadStudyScope() {
      const r = await fetch('/api/settings/study');
      const cfg = await r.json();
      document.getElementById('studyScope').value = cfg.scope || 'focus_areas';
    }

    async function saveStudyScope() {
      const scope = document.getElementById('studyScope').value;
      const r = await fetch('/api/settings/study', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({scope})
      });
      const cfg = await r.json();
      document.getElementById('scopeStatus').textContent =
        cfg.scope === 'any_topic' ? 'Salvo: modo aberto!' : 'Salvo: 6 areas de foco!';
    }

    loadVoiceCatalog();
    loadStudyScope();
    loadStudies();
    loadSkills();
  </script>
</body>
</html>"""


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host=config.WS_HOST, port=config.WS_PORT, reload=False)
